"""Offline comparisons of the same authenticated turn with the local pilot off/on."""
from contextlib import contextmanager
from copy import deepcopy
import logging
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat, chat_streaming as sse
from services import clef_chat_shadow as pilot, clef_probe, recall_shadow
from services.chat_stream import generator_stage as gen, prompt_stage
from services.clef_fixtures import CASES


USER = SimpleNamespace(id=1, username="qa", full_name="QA")
# Expectations for the current observer only. No classification authorizes a read.
MATRIX = [
    ("A05-original", "mixed_clock", "unverified", "check_history", "past_cue", "na"),
    ("A06-present-not-proof", "mixed_clock", "unverified", "check_history", "past_cue", "na"),
    ("A07-reverse", "mixed_clock", "unverified", "check_history", "past_cue", "na"),
    ("A08-sentences", "mixed_clock", "unclear", "abstain", "unbound", "na"),
    ("A09-no-conjunction", "mixed_clock", "unclear", "abstain", "unbound", "na"),
    ("B04-irrelevant", "repeated_question", "fragment", "abstain", "unbound", "na"),
    ("B05-unverified", "repeated_question", "assistant_only", "abstain", "unbound", "na"),
    ("HB10", "repeated_question", "assistant_only", "check_history", "named_topic", "yes"),
    ("HB11", "repeated_question", "no_answer", "abstain", "named_topic", "no"),
]


def seed(db, history):
    db.execute(text("DELETE FROM user_mood_state WHERE user_id=1"))
    db.execute(text("DELETE FROM mood_history WHERE user_id=1"))
    db.execute(text("DELETE FROM chat_messages WHERE session_id=42"))
    for role, value in history:
        db.execute(text("INSERT INTO chat_messages(session_id,role,content,timestamp) "
                        "VALUES(42,:role,:value,CURRENT_TIMESTAMP)"), dict(role=role, value=value))
    db.commit()


@pytest.fixture
def offline(monkeypatch, caplog, store):
    store.execute(text("ALTER TABLE chat_sessions ADD COLUMN structured_state TEXT"))
    caplog.set_level(logging.INFO, logger=pilot.__name__)
    caplog.set_level(logging.INFO, logger=recall_shadow.__name__)
    for name in ("recall_shadow_enabled", "clef_shadow_enabled", "clef_chat_shadow_enabled"):
        monkeypatch.setattr(pilot.settings, name, True)
    monkeypatch.setattr(pilot.settings, "clef_shadow_cloud_enabled", False)

    def history(_db, *args, **kwargs):
        with sessionmaker(store.get_bind())() as reader:
            return prompt_stage.load_canonical_history(reader, *args, **kwargs)

    monkeypatch.setattr(gen, "load_canonical_history", history)
    # Keep wall clock changes out of exact model input comparisons.
    for module in (chat, prompt_stage):
        monkeypatch.setattr(module, "temporal_prompt", lambda *_: "QA clock")
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(
            personality=None, custom_instructions=None, memory_enabled=True)),
        patch.object(chat, "get_config_service") as config,
        patch.object(sse, "get_config_service") as stream_config,
        patch.object(sse, "get_neo4j_service") as graph,
        patch.object(sse, "get_location_context", return_value=None),
        patch.object(clef_probe, "schedule_once") as schedule,
        patch.object(clef_probe, "probe") as probe,
        patch.object(gen, "get_tool_executor") as stream_tools,
        patch.object(chat, "get_tool_executor") as tools,
    ):
        stream_config.return_value.get_max_tokens.return_value = 2048
        graph.return_value.get_last_assistant_message_id.return_value = None
        config.return_value.get_system_prompt.return_value = ""
        yield
        schedule.assert_not_called()
        probe.assert_not_called()
        tools.assert_not_called()
        stream_tools.return_value.execute.assert_not_called()


async def run_turn(db, route, message, *, memory=True):
    calls = []

    async def stream(*args, **kwargs):
        calls.append(deepcopy((args, kwargs)))
        yield "content", "QA "
        yield "content", "Antwort"

    params = dict(message=message, session_id=42, turn_id=uuid4())
    with (
        patch.object(sse, "get_relevant_context", return_value=[]) as search,
        patch.object(gen, "get_linep_provider") as provider,
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value="QA Antwort") as normal,
    ):
        provider.return_value.chat_stream = stream
        if route == "message":
            req = chat.ChatRequest(**params)
            result = await chat.chat_with_liara(req, USER, db)
            answer = result.response
            calls.extend(normal.call_args_list)
            with pytest.raises(sse.HTTPException) as retry:
                await chat.chat_with_liara(req, USER, db)
        else:
            req = sse.StreamChatRequest(**params)
            reserve = contextmanager(sse.reserve_stream_turn)
            with reserve(req, USER, db):
                response = await sse.stream_chat(req, USER, db)
                events = decode([line async for line in response.body_iterator])
            assert not [e for e in events if e["type"] == "error"]
            kinds = [e["type"] for e in events]
            assert kinds.count("done") == kinds.count("persisted") == 1
            assert "error" not in kinds and events[-1]["success"]
            answer = "".join(e["text"] for e in events if e["type"] == "content")
            with pytest.raises(sse.HTTPException) as retry:
                with reserve(req, USER, db):
                    pytest.fail("duplicate SSE request accepted")
            normal.assert_not_called()
        assert retry.value.status_code == 409
        assert search.call_count == int(route == "stream" and memory)
        assert len(calls) == 1 and answer == "QA Antwort"
        if route == "stream":
            assert calls[0][0][2] == 2048
            assert any(m["role"] == "user" and message in m["content"] for m in calls[0][0][1])
        else:
            assert normal.call_args.kwargs["message"] == message
        return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
@pytest.mark.parametrize("name,reason,evidence,candidate,reference,match", MATRIX)
async def test_paired_turn(offline, store, monkeypatch, caplog, route,
                           name, reason, evidence, candidate, reference, match):
    fixture = CASES[name]
    inputs = []
    for enabled in (False, True):
        seed(store, fixture.history)
        caplog.clear()
        monkeypatch.setattr(pilot.settings, "recall_shadow_enabled", enabled)
        with patch.object(pilot, "_owned_tail", wraps=pilot._owned_tail) as read:
            inputs.append(await run_turn(store, route, fixture.message))
        assert read.call_count == int(enabled and route == "message")
        assert store.execute(text("SELECT role,content FROM chat_messages ORDER BY id")).all() == [
            *fixture.history, ("user", fixture.message), ("assistant", "QA Antwort")]
        local = [r.message for r in caplog.records if r.name == pilot.__name__]
        gate = [r.message for r in caplog.records if r.name == recall_shadow.__name__]
        if not enabled:
            assert not local and not gate
            continue
        assert local == [f"clef_chat_shadow v=2 route={route} reason={reason} evidence={evidence} "
                         f"candidate={candidate} reference={reference} topic_match={match} advisor=not_called"]
        status = "present" if fixture.history else "empty"
        assert len(gate) == 1 and f"reason={reason} history={status}" in gate[0]
    assert inputs[0] == inputs[1]


QUESTION = CASES["B05-unverified"].message
PAIR = CASES["B05-unverified"].history


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
@pytest.mark.parametrize("history", [
    (), (("user", QUESTION),), (*PAIR, ("user", "Noch offen")),
    (*PAIR, ("user", "Andere Frage"), ("assistant", "Andere Antwort")),
    (("user", QUESTION), ("assistant", "x" * 4097)),
], ids=["empty", "pending", "interrupted", "outside_window", "too_long"])
async def test_no_repetition_signal_for_incomplete_or_old_pair(offline, store, caplog, route, history):
    seed(store, history)
    await run_turn(store, route, QUESTION)
    assert not [r for r in caplog.records if r.name == pilot.__name__]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
@pytest.mark.parametrize("older", [
    (("user", "Beschluss QA: Grün."),),
    (("assistant", "Beschluss QA: Grün."),),
    (("user", "Beschluss QA: Grün."), ("user", "Beschluss QA: Blau.")),
], ids=["user", "assistant", "conflict"])
async def test_older_statements_cannot_upgrade_assistant_evidence(offline, store, caplog, route, older):
    # Older turns may be in the ordinary SSE prompt but lie outside the pilot's scope.
    seed(store, (*older, *PAIR))
    await run_turn(store, route, QUESTION)
    local = [r.message for r in caplog.records if r.name == pilot.__name__]
    assert local == [f"clef_chat_shadow v=2 route={route} reason=repeated_question "
                     "evidence=assistant_only candidate=abstain reference=unbound topic_match=na advisor=not_called"]
    assert all("Beschluss QA" not in r.message for r in caplog.records
               if r.name in (pilot.__name__, recall_shadow.__name__))


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
async def test_parallel_retry_stops_before_read_or_model(offline, store, route):
    seed(store, PAIR)
    params = dict(message=QUESTION, session_id=42, turn_id=uuid4())
    # Simulate another worker holding this exact turn, independently of generation.
    lock = sse.get_redis_service().client.lock.return_value
    lock.acquire.return_value = False
    with (
        patch.object(pilot, "_owned_tail") as read,
        patch.object(gen, "get_linep_provider") as provider,
        patch("liara_engine.nlp.ollama_client.ask_liara") as normal,
        pytest.raises(sse.HTTPException) as retry,
    ):
        if route == "message":
            await chat.chat_with_liara(chat.ChatRequest(**params), USER, store)
        else:
            with contextmanager(sse.reserve_stream_turn)(sse.StreamChatRequest(**params), USER, store):
                pytest.fail("parallel request accepted")
    assert retry.value.status_code == 409
    read.assert_not_called()
    provider.assert_not_called()
    normal.assert_not_called()
    assert store.execute(text("SELECT count(*) FROM chat_messages")).scalar() == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
async def test_memory_off_blocks_pilot_even_for_exact_pair(offline, store, route, caplog):
    seed(store, PAIR)
    prefs = dict(personality=None, custom_instructions=None, memory_enabled=False)
    with (
        patch.object(sse, "get_user_preferences", return_value=prefs),
        patch.object(chat, "get_user_preferences", return_value=prefs),
        patch.object(pilot, "_owned_tail") as read,
    ):
        await run_turn(store, route, QUESTION, memory=False)
    read.assert_not_called()
    assert not [r for r in caplog.records if r.name == pilot.__name__]
    gate = [r.message for r in caplog.records if r.name == recall_shadow.__name__]
    assert len(gate) == 1 and "policy=deny" in gate[0] and "memory=off concept_calls=0" in gate[0]
