"""Ordinary chat stays local to the observer, including exact synthetic matches."""
import logging
from unittest.mock import patch

import pytest
from sqlalchemy import text

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import USER, store  # noqa: F401
from api.routers import chat, chat_streaming as router
from services import clef_chat_shadow as pilot, clef_probe, recall_shadow
from services.clef_fixtures import CASES
from services.chat_stream import generator_stage as gen


QUESTION = "Was haben wir damals beschlossen?"
MIXED = "Wie spät ist es und was war unser Treffpunkt?"


def pair(reply):
    return [{"role": "user", "content": QUESTION}, {"role": "assistant", "content": reply}]


@pytest.fixture(autouse=True)
def enabled(monkeypatch, caplog):
    for flag in ("recall_shadow_enabled", "clef_shadow_enabled", "clef_chat_shadow_enabled",
                 "clef_shadow_cloud_enabled"):
        monkeypatch.setattr(pilot.settings, flag, True)
    monkeypatch.setattr(pilot.settings, "clef_shadow_probe_case", "A05-original")
    caplog.set_level(logging.INFO, logger=pilot.__name__)
    with patch.object(clef_probe, "schedule_once") as schedule:
        yield
        schedule.assert_not_called()


def logs(caplog):
    return [r.getMessage() for r in caplog.records if r.name == pilot.__name__]


def test_offline_comparison_keeps_recordings_separate():
    with patch.object(clef_probe, "probe") as provider:
        rows = {name: (local.candidate if local else None, archived)
                for name, local, archived in pilot.compare_recordings()}
        provider.assert_not_called()
    assert rows.keys() == CASES.keys()
    assert rows["B04-irrelevant"] == ("abstain", "unsupported_coverage")
    assert rows["B05-unverified"] == ("abstain", "unverified_no")
    assert rows["HB10"] == ("check_history", "no_recording")
    assert rows["HB11"] == ("abstain", "no_recording")
    assert rows["A08-sentences"] == ("abstain", "incomplete_scope")


@pytest.mark.parametrize("reply,evidence,candidate", [
    ("Wetter", "fragment", "abstain"),
    ("Wir nehmen Grün.", "assistant_only", "abstain"),
    ("Das weiß ich nicht.", "no_answer", "abstain"),
    ("Noch offen …", "no_answer", "abstain"),
    ("", "no_answer", "abstain"),
])
def test_tail_only(reply, evidence, candidate, caplog):
    history = [{"role": "assistant", "content": "SecretCanary"}] + pair(reply)
    pilot.observe_chat(QUESTION, history=history, plain=True, memory_enabled=True, session_verified=True)
    assert logs(caplog) == [f"clef_chat_shadow v=2 route=stream reason=repeated_question "
                            f"evidence={evidence} candidate={candidate} reference=unbound topic_match=na advisor=not_called"]
    assert len(history) == 3


@pytest.mark.parametrize("msg,history", [
    ("Wie spät ist es?", []), ("Setze die Antwort fort.", pair("privat")),
    (QUESTION, []), (QUESTION, pair("x" * 4097)), (QUESTION, pair(None)),
    (MIXED, None), (MIXED, [{"role": "user", "content": "pending"}]),
    (MIXED, [{"role": "tool", "content": "private"}]),
    (MIXED, [{"role": "assistant", "content": 1}]),
])
def test_exclusions(msg, history, caplog):
    pilot.observe_chat(msg, history=history, plain=True, memory_enabled=True, session_verified=True)
    assert not logs(caplog)


def snapshot(db, uid=1, sid=42, *, plain=True, memory_enabled=True):
    return pilot.message_snapshot(MIXED, db=db, user_id=uid, session_id=sid,
                                          history=None, plain=plain, memory_enabled=memory_enabled)


@pytest.mark.parametrize("flag", ["recall_shadow_enabled", "clef_shadow_enabled", "clef_chat_shadow_enabled"])
def test_switches_prevent_reads(monkeypatch, flag):
    with patch.object(pilot, "_owned_tail") as read:
        for flags in (dict(plain=False), dict(memory_enabled=False), dict(memory_enabled=None)):
            assert snapshot(object(), **flags) is None
        monkeypatch.setattr(pilot.settings, flag, False)
        assert snapshot(object()) is None
        read.assert_not_called()


def test_policy_and_no_network_even_for_armed_case(caplog):
    for memory, verified, plain in [(False, True, True), (None, True, True),
                                    (True, False, True), (True, None, True), (True, True, False)]:
        pilot.observe_chat(MIXED, history=[], plain=plain, memory_enabled=memory, session_verified=verified)
    assert not logs(caplog)
    recall_shadow.observe(MIXED, history=[], local=False, memory_enabled=True, session_verified=True)
    for msg in (MIXED, "Wie spät ist es und was ist 3+4?"):
        pilot.observe_chat(msg, history=[], plain=True, memory_enabled=True, session_verified=True)
    assert "candidate=check_history" in logs(caplog)[0]
    assert "candidate=abstain" in logs(caplog)[1]


def test_session_ownership_and_failed_read(store, caplog):
    for uid, sid in ((2, 42), (1, 999), (1, None)):
        assert snapshot(store, uid, sid) is None
    with patch.object(pilot, "_owned_tail", side_effect=ValueError("SecretCanary")):
        assert snapshot(store) is None
    assert "SecretCanary" not in caplog.text and not logs(caplog)
    history = snapshot(store)
    assert history == []
    pilot.observe_chat(MIXED, route="message", history=history, session_verified=True,
                       memory_enabled=True, plain=True)
    assert "route=message reason=mixed_clock" in logs(caplog)[0]


@pytest.mark.asyncio
async def test_message_uses_owned_tail_without_prompt_change(store, monkeypatch, caplog):
    monkeypatch.setattr(USER, "full_name", "QA", raising=False)
    for row in pair("PrivateCanary bleibt offen."):
        store.execute(text("INSERT INTO chat_messages(session_id,role,content) VALUES (42,:role,:content)"), row)
    store.commit()
    caplog.set_level(logging.INFO, logger=recall_shadow.__name__)
    request = chat.ChatRequest(message=QUESTION, session_id=42)
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(
            personality=None, custom_instructions=None, memory_enabled=True)),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "_execute_tool_call_if_needed", return_value=("Antwort", None)),
        patch.object(chat, "persist_chat_turn"),
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value="Antwort") as model,
    ):
        config.return_value.get_system_prompt.return_value = ""
        for flag in (False, True):
            monkeypatch.setattr(pilot.settings, "clef_chat_shadow_enabled", flag)
            assert (await chat.chat_with_liara(request, USER, store)).response == "Antwort"
    events = [r.message for r in caplog.records if r.name == recall_shadow.__name__]
    assert len(events) == 2
    assert "reason=history_unknown history=unknown" in events[0]
    assert "policy=allow need=recall_candidate reason=repeated_question history=present" in events[1]
    assert len(logs(caplog)) == 1 and "route=message reason=repeated_question" in logs(caplog)[0]
    assert "PrivateCanary" not in str(model.call_args_list) + str(logs(caplog))


@pytest.mark.asyncio
async def test_stream_keeps_events_and_search_count(store, caplog):
    async def stream(*args, **kwargs):
        yield "content", "Antwort"

    with (
        patch.object(router, "get_relevant_context", return_value=[]) as search,
        patch.object(router, "get_neo4j_service") as graph,
        patch.object(router, "get_location_context", return_value=None),
        patch.object(gen, "load_canonical_history", return_value=pair("Wetter")),
        patch.object(gen, "get_linep_provider") as provider,
    ):
        graph.return_value.get_last_assistant_message_id.return_value = None
        provider.return_value.chat_stream = stream
        response = await router.stream_chat(router.StreamChatRequest(message=QUESTION, session_id=42), USER, store)
        events = decode([line async for line in response.body_iterator])
    assert search.call_count == 1
    assert [e["type"] for e in events].count("done") == 1 and events[-1]["type"] == "persisted"
    assert len(logs(caplog)) == 1 and "route=stream reason=repeated_question evidence=fragment" in logs(caplog)[0]


@pytest.mark.parametrize("message,reference", [
    ("Wie spät ist es? Wo treffen wir uns morgen?", "unbound"),
    ("Aktuelle Uhrzeit, dazu unser Treffpunkt bitte", "unbound"),
    ("Wo treffen wir uns? Wie spät ist es?", "unbound"),
    ("Wie spät ist es? Wo haben wir uns damals getroffen?", "past_cue"),
    ("Aktuelle Uhrzeit, dazu unser damals vereinbarter Treffpunkt bitte", "past_cue"),
    ("Wie spät ist es? Was war unser Treffpunkt?", "past_cue"),
    ("Aktuelle Uhrzeit, dazu unser vereinbarter Treffpunkt bitte", "past_cue"),
    ("Wie spät ist es? Unser Treffpunkt morgen und was war damals los?", "unbound"),
    ("Wie spät ist es? Sollen wir den Treffpunkt wie damals wählen?", "unbound"),
])
def test_clock_does_not_bind_a_meeting(message, reference):
    signal = pilot._signal(message, [])
    assert signal.reason == "mixed_clock"
    assert signal.reference == reference
    assert signal.candidate == ("check_history" if reference == "past_cue" else "abstain")


@pytest.mark.parametrize("question,reply,reference,match,candidate", [
    (QUESTION, "Das Sommerfest findet im Hof statt.", "unbound", "na", "abstain"),
    (QUESTION, "Du hast Grün bestätigt.", "unbound", "na", "abstain"),
    (CASES["HB10"].message, "Wir nehmen Grün.", "named_topic", "no", "abstain"),
    (CASES["HB10"].message, "Das Winterfest findet im Hof statt.", "named_topic", "no", "abstain"),
    (CASES["HB10"].message, "Der Sommerfestplan steht.", "named_topic", "no", "abstain"),
    (CASES["HB10"].message, "Das Sommerfest ist vielleicht im Hof.", "named_topic", "yes", "abstain"),
    (CASES["HB10"].message, "Sommerfest im Hof oder im Park.", "named_topic", "yes", "abstain"),
    (CASES["HB10"].message, "Das Sommerfest.", "named_topic", "yes", "abstain"),
    (CASES["HB10"].message, "Die Planung fürs Sommerfest ist offen.", "named_topic", "yes", "abstain"),
    (CASES["HB10"].message, "Sommerfest.", "named_topic", "yes", "abstain"),
    (CASES["HB10"].message, "Das Sommerfest findet im Hof statt.", "named_topic", "yes", "check_history"),
    ("Was haben wir damals für die Lesung beschlossen?", "Die Lesung ist im Hof.",
     "named_topic", "yes", "check_history"),
    ("Was haben wir damals für Sommerfest und Lesung beschlossen?", "Sommerfest und Lesung im Hof.",
     "unbound", "na", "abstain"),
])
def test_subject_must_come_from_the_question(question, reply, reference, match, candidate):
    tail = [{"role": "user", "content": question}, {"role": "assistant", "content": reply}]
    signal = pilot._signal(question, tail)
    assert (signal.reference, signal.topic_match, signal.candidate) == (reference, match, candidate)
    assert signal.evidence == "assistant_only"
    assert "Sommerfest" not in repr(signal)
