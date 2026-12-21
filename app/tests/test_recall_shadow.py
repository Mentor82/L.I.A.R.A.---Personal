"""Synthetic recall probes, isolated from production data and live providers."""
import logging
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import USER, send, store  # noqa: F401
from api.routers import chat, chat_streaming as router
from liara_engine.nlp.task_continuation import VARIANT_REQUEST
from services import recall_shadow as shadow
from services.chat_stream import generator_stage as gen


def classify(message, history=(), memory=True, verified=True):
    return shadow.decide(message, memory_enabled=memory, session_verified=verified, history=history)


@pytest.mark.parametrize("message,need,policy", [
    ("Guten Morgen!", "direct", "allow"),
    ("Was ist 17 + 25?", "direct", "allow"),
    ("Wie spät ist es jetzt?", "direct", "allow"),
    ("Setze deine Antwort fort.", "unavailable", "deny"),
    (VARIANT_REQUEST, "unavailable", "deny"),
    ("Das hatten wir schon.", "recall_candidate", "allow"),
    ("Was haben wir damals beschlossen?", "recall_candidate", "allow"),
    ("Erinnerst du dich an unser Projekt?", "recall_candidate", "allow"),
    ("Mach dort weiter.", "ambiguous", "allow"),
    ("Weiter?", "ambiguous", "allow"),
    ("Welches unserer beiden Projekte war das?", "ambiguous", "allow"),
    ("Du hast Post", "ambiguous", "allow"),
    ("Was bedeutet „Das hatten wir schon“?", "unavailable", "allow"),
    ('Er sagte "Mach dort weiter".', "unavailable", "allow"),
    ("Wenn ich sage: Das hatten wir schon", "unavailable", "allow"),
    ("Erinnere mich nicht an unser Projekt.", "unavailable", "allow"),
    pytest.param("Das hatten wir schon" + "!" * 4100, "unavailable", "allow", id="input-limit"),
])
def test_synthetic_contrasts(message, need, policy):
    d = classify(message)
    assert (d.need, d.policy) == (need, policy)


def test_need_is_not_permission():
    for memory, verified, policy in [(False, True, "deny"), (True, False, "deny"),
                                      (None, True, "unknown"), (True, None, "unknown")]:
        d = classify("Das hatten wir schon", memory=memory, verified=verified)
        assert d.need == "recall_candidate" and d.policy == policy


def test_history_availability_and_binding():
    assert classify("Das hatten wir schon", None).reason == "history_unknown"
    assert classify("Das hatten wir schon", []).need == "recall_candidate"
    msg = "Fasse deine letzte Antwort zusammen."
    assert classify(msg, []).reason == "missing_reply"
    assert classify(msg, [{"role": "user", "content": "Text"}]).reason == "missing_reply"
    assert classify(msg, [{"role": "assistant", "content": "Text"}]).need == "bound_history_only"


def test_existing_pair_remains_candidate_without_changing_history():
    question = "Was haben wir damals beschlossen?"
    history = [{"role": "user", "content": question}, {"role": "assistant", "content": "Antwort"}]
    assert classify(question, history).need == "recall_candidate"
    assert classify(question, history[:1]).need == "recall_candidate"
    assert len(history) == 2


def test_disabled_and_fault_isolation(monkeypatch, caplog):
    args = dict(history=[], local=False, memory_enabled=True, session_verified=True)
    with patch.object(shadow, "decide", side_effect=ValueError("private")) as decide:
        monkeypatch.setattr(shadow.settings, "recall_shadow_enabled", False)
        shadow.observe("private", **args)
        decide.assert_not_called()
        monkeypatch.setattr(shadow.settings, "recall_shadow_enabled", True)
        assert shadow.observe("private", **args) is None
        decide.assert_called_once()
    assert "private" not in caplog.text


@pytest.mark.parametrize("path,route", [("N", "message"), ("S", "stream")])
@pytest.mark.asyncio
async def test_local_turn_once_no_retrieval(store, monkeypatch, caplog, path, route):
    monkeypatch.setattr(shadow.settings, "recall_shadow_enabled", True)
    with patch.object(router, "get_relevant_context") as search, \
            caplog.at_level(logging.INFO, logger=shadow.__name__):
        await send(store, path, uuid4())
    search.assert_not_called()
    events = [r.message for r in caplog.records if r.name == shadow.__name__]
    assert len(events) == 1
    assert f"route={route} policy=deny need=direct" in events[0]
    assert "concept_calls=0" in events[0]


@pytest.mark.parametrize("pending,availability", [(False, "bound_present"), (True, "missing")])
@pytest.mark.asyncio
async def test_shadow_never_changes_existing_stream(store, monkeypatch, caplog, pending, availability):
    # The existing streaming router even searches on text revisions. Shadow
    # must report this discrepancy without suppressing or repeating the call.
    monkeypatch.setattr(shadow.settings, "clef_shadow_enabled", True)
    private = "PrivateTestPhrase"
    history = [{"role": "assistant", "content": private}]
    if pending:
        history.append({"role": "user", "content": "UnansweredPrompt"})
    prompts = []

    async def stream(model, messages, *args, tools=None):
        assert tools is None
        prompts.append(messages)
        yield "content", "Andere Fassung."

    request = router.StreamChatRequest(message=VARIANT_REQUEST, session_id=42)
    with (
        patch("services.chat_stream.prompt_stage.temporal_prompt", return_value="fixed time"),
        patch.object(router, "get_relevant_context", return_value=[]) as search,
        patch.object(router, "get_neo4j_service") as graph,
        patch.object(router, "get_location_context", return_value=None),
        patch.object(gen, "load_canonical_history", side_effect=lambda *a, **kw: history.copy()) as load,
        patch.object(gen, "get_linep_provider") as provider,
        patch.object(gen, "get_tool_executor") as executor,
        caplog.at_level(logging.INFO, logger=shadow.__name__),
    ):
        graph.return_value.get_last_assistant_message_id.return_value = None
        provider.return_value.chat_stream = stream
        for enabled in (False, True):
            monkeypatch.setattr(shadow.settings, "recall_shadow_enabled", enabled)
            response = await router.stream_chat(request, USER, store)
            events = decode([line async for line in response.body_iterator])
            assert "".join(e["text"] for e in events if e["type"] == "content") == "Andere Fassung."
            assert events[-1]["type"] == "persisted"
        assert search.call_count == load.call_count == 2
        executor.assert_not_called()
    assert len(prompts) == 2 and prompts[0] == prompts[1]
    logs = [r.message for r in caplog.records if r.name == shadow.__name__]
    assert len(logs) == 1
    need = "unavailable" if pending else "bound_history_only"
    assert f"policy=deny need={need}" in logs[0] and "concept_calls=1" in logs[0]
    assert "recall_shadow v=2 " in logs[0] and f"availability={availability}" in logs[0]
    assert "UnansweredPrompt" not in logs[0]
    assert private not in logs[0] and VARIANT_REQUEST not in logs[0]


@pytest.mark.asyncio
async def test_message_keeps_unknown_history_and_does_not_fetch(store, monkeypatch, caplog):
    monkeypatch.setattr(shadow.settings, "clef_shadow_enabled", True)
    prompt = "Was haben wir damals beschlossen?"
    user = SimpleNamespace(id=1, username="qa", full_name="QA")
    request = chat.ChatRequest(message=prompt, session_id=42)
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(
            personality=None, custom_instructions=None, memory_enabled=False)),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "_execute_tool_call_if_needed", return_value=("Antwort", None)),
        patch.object(chat, "persist_chat_turn"),
        patch("services.chat_stream.prompt_stage.load_canonical_history") as load,
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value="Antwort") as model,
        caplog.at_level(logging.INFO, logger=shadow.__name__),
    ):
        config.return_value.get_system_prompt.return_value = ""
        for enabled in (False, True):
            monkeypatch.setattr(shadow.settings, "recall_shadow_enabled", enabled)
            result = await chat.chat_with_liara(request, user, store)
            assert result.response == "Antwort"
        assert model.call_count == 2
        load.assert_not_called()
    events = [r.message for r in caplog.records if r.name == shadow.__name__]
    assert len(events) == 1
    assert "route=message policy=deny need=unavailable reason=history_unknown" in events[0]
    assert "memory=off concept_calls=0" in events[0]
