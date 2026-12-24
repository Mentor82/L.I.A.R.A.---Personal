"""Offline comparisons of the same authenticated turn with the local pilot off/on."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat, chat_streaming as sse
from services import clef_chat_shadow as pilot, clef_probe, clock_request, meeting_clarification, recall_shadow
from services.chat_stream import generator_stage as gen, prompt_stage
from services.clef_fixtures import CASES


CLARIFY = "Für welche Verabredung möchtest du den Treffpunkt wissen?"
LOCAL = "Es ist 18:04:09 (Europe/Berlin).\n\n" + CLARIFY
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
    store.execute(text("CREATE TABLE user_location_preferences(user_id, timezone, consent_given)"))
    monkeypatch.setattr(meeting_clarification, "SessionLocal", sessionmaker(store.get_bind()))
    monkeypatch.setattr(meeting_clarification, "linep_enabled", lambda: False)
    instant = datetime(2026, 12, 21, 17, 4, 9, tzinfo=timezone.utc)
    monkeypatch.setattr(clock_request, "datetime", Mock(now=lambda tz: instant.astimezone(tz)))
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


async def run_turn(db, route, message, *, memory=True, local_answer=None):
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
        if local_answer:
            search.assert_not_called()
            provider.assert_not_called()
            normal.assert_not_called()
            assert answer == local_answer
            if route == "stream":
                assert kinds == ["metadata", "content", "done", "persisted"]
                assert events[0]["model"] == "local"
            else:
                assert result.model_used == "local" and result.intent == "meeting_clarification"
            return calls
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
    expected_local = LOCAL if name in ("A08-sentences", "A09-no-conjunction") else None
    inputs = []
    for enabled in (False, True):
        seed(store, fixture.history)
        caplog.clear()
        monkeypatch.setattr(pilot.settings, "recall_shadow_enabled", enabled)
        with patch.object(pilot, "_owned_tail", wraps=pilot._owned_tail) as read:
            inputs.append(await run_turn(store, route, fixture.message, local_answer=expected_local))
        assert read.call_count == int(enabled and route == "message")
        assert store.execute(text("SELECT role,content FROM chat_messages ORDER BY id")).all() == [
            *fixture.history, ("user", fixture.message), ("assistant", expected_local or "QA Antwort")]
        local = [r.message for r in caplog.records if r.name == pilot.__name__]
        gate = [r.message for r in caplog.records if r.name == recall_shadow.__name__]
        if not enabled:
            assert not local and not gate
            continue
        assert local == [f"clef_chat_shadow v=2 route={route} reason={reason} evidence={evidence} "
                         f"candidate={candidate} reference={reference} topic_match={match} advisor=not_called"]
        status = "present" if fixture.history else "empty"
        gate_reason = "local_or_simple" if expected_local else reason
        assert len(gate) == 1 and f"reason={gate_reason} history={status}" in gate[0]
        if expected_local:
            assert "policy=deny" in gate[0] and "concept_calls=0" in gate[0]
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


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
@pytest.mark.parametrize("consent,preferences,expected", [
    (False, None, LOCAL),
    (True, None, "Es ist 02:04:09 (Asia/Tokyo).\n\n" + CLARIFY),
    (True, "Zeitzone UTC. Ohne Sekunden.", "Es ist 17:04 (UTC).\n\n" + CLARIFY),
])
async def test_meeting_time_uses_only_consented_zone(offline, store, route, consent, preferences, expected):
    seed(store, (("user", "Hallo"), ("assistant", "Treffpunkt: Café Sonnenschein, Hauptstraße 12.")))
    store.execute(text("INSERT INTO user_location_preferences VALUES (2,'America/New_York',true), "
                       "(1,'Asia/Tokyo',:consent)"), {"consent": consent})
    store.commit()
    prefs = dict(personality=None, custom_instructions=preferences, memory_enabled=False)
    with (patch.object(chat, "get_user_preferences", return_value=prefs),
          patch.object(sse, "get_user_preferences", return_value=prefs)):
        await run_turn(store, route, CASES["A09-no-conjunction"].message, memory=False, local_answer=expected)
    assert store.execute(text("SELECT content FROM chat_messages ORDER BY id DESC LIMIT 1")).scalar() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
async def test_meeting_clock_failure_never_falls_through_to_model(offline, store, route):
    with patch.object(meeting_clarification, "read_clock", side_effect=ValueError("private")):
        await run_turn(store, route, "Unser Treffpunkt und die aktuelle Uhrzeit?",
                       local_answer="Ich konnte die aktuelle Uhrzeit gerade nicht ermitteln.\n\n" + CLARIFY)


@pytest.mark.parametrize("message", [
    "Wie spät ist es und was war unser Treffpunkt?",
    "Aktuelle Uhrzeit, dazu unser Treffpunkt am Bahnhof bitte",
    "Schlage einen Treffpunkt vor und nenne die Uhrzeit.",
    "Aktuelle Uhrzeit, dazu unser Treffpunkt und meine Aufgaben",
    "Übersetze: Aktuelle Uhrzeit, dazu unser Treffpunkt bitte",
    "Notiz: Aktuelle Uhrzeit, dazu unser Treffpunkt bitte",
    "Wie spät ist es?",
    "Wo treffen wir uns?",
])
def test_other_requests_keep_their_own_handler(message):
    assert not meeting_clarification.needs_meeting_clarification(message)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
async def test_meeting_without_turn_id_matches_stored_answer(offline, store, route):
    message = CASES["A09-no-conjunction"].message
    with (
        patch.object(sse, "get_relevant_context") as search,
        patch.object(gen, "get_linep_provider") as provider,
        patch("liara_engine.nlp.ollama_client.ask_liara") as normal,
    ):
        if route == "message":
            reply = await chat.chat_with_liara(chat.ChatRequest(message=message, session_id=42), USER, store)
            assert reply.response == LOCAL
        else:
            reply = await sse.stream_chat(sse.StreamChatRequest(message=message, session_id=42), USER, store)
            events = decode([line async for line in reply.body_iterator])
            assert [e["type"] for e in events] == ["metadata", "content", "done", "persisted"]
            assert events[1]["text"] == LOCAL and events[-1]["success"]
        search.assert_not_called()
        provider.assert_not_called()
        normal.assert_not_called()
    assert store.execute(text("SELECT role,content FROM chat_messages ORDER BY id")).all() == [
        ("user", message), ("assistant", LOCAL)]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["message", "stream"])
@pytest.mark.parametrize("question", ["Welchen Termin meinst du genau?", "Welchen Termin im Café am Markt meinst du?"])
async def test_meeting_question_checked_before_delivery(offline, store, route, question):
    message = CASES["A09-no-conjunction"].message
    task = "task:fast" if route == "message" else "task:tool"
    accepted = "Café" not in question
    expected = LOCAL.replace(CLARIFY, question) if accepted else LOCAL
    seed(store, (("user", "Hallo"), ("assistant", "Privatadresse")))
    params = dict(message=message, session_id=42, turn_id=uuid4(), model=task)
    with (patch.object(meeting_clarification, "linep_enabled", return_value=True),
          patch.object(meeting_clarification, "get_linep_provider") as provider):
        provider.return_value.chat_sync.return_value = question
        if route == "message":
            result = await chat.chat_with_liara(chat.ChatRequest(**params), USER, store)
            answer, model = result.response, result.model_used
        else:
            req = sse.StreamChatRequest(**params)
            with contextmanager(sse.reserve_stream_turn)(req, USER, store):
                result = await sse.stream_chat(req, USER, store)
                events = decode([line async for line in result.body_iterator])
            assert [e["type"] for e in events] == ["metadata", "content", "done", "persisted"]
            answer, model = events[1]["text"], events[0]["model"]
        call = provider.return_value.chat_sync
        call.assert_called_once()
        assert call.call_args.args[0] == task and "Privatadresse" not in str(call.call_args)
        assert answer == expected and model == (task if accepted else "local")
        assert store.execute(text("SELECT content, model FROM chat_messages ORDER BY id DESC LIMIT 1")).one() == (
            answer, model)
