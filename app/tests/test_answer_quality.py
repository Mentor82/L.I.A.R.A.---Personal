"""Regression cases for visible answers, independent of provider chunk sizes."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat
from liara_engine.nlp.task_continuation import VARIANT_REQUEST, continuation, is_text_resume
from services.answer_quality import AnswerQuality
from services.chat_stream import generator_stage as gen
from services.chat_stream.round_text import RoundText

CLOCK = {"success": True, "result": {"formatted": "05:10:19"}}
RESUME = "Setze deine Antwort fort."
PARTIAL = "Die erste Maßnahme ist"


def streamed(q, raw, size, previous=""):
    turn = RoundText(previous, q)
    return "".join(turn.feed(raw[i:i + size], None) for i in range(0, len(raw), size)) + turn.finish(None)


@pytest.mark.parametrize("message,raw,expected", [
    ("Kurz", "Zeitvergleich.Zeitvergleich.", "Zeitvergleich."),
    ("Kurz", "Zeitvergleich.  \n\nZeitvergleich. Zeitvergleich.", "Zeitvergleich."),
    ("Kurz", "Zeitvergleich. Zeitvergleich läuft.", None),
    ("Kurz", "Zeitvergleich. Zeitvergleich. Zusatz.", None),
    ("Kurz", "Ja. Ja.", None),
    ("Schreib ein Gedicht", "Noch einmal! Noch einmal!", None),
    ("Sage zweimal Hallo", "Hallo! Hallo!", None),
    ("Nur JSON", '\x60\x60\x60json\n{"wert":2}\n\x60\x60\x60', '{"wert":2}'),
    ("Nur JSON", '\x60\x60\x60json\n{kaputt}\n\x60\x60\x60', None),
    ("Nur als JSON", ' \n\x60\x60\x60json\n[42]\n\x60\x60\x60', '[42]'),
    ("Nur die Zahl", "**-3,14**", "-3,14"),
    ("Nur die Zahl", "2 oder 3", None),
    ("Wie spät ist es?", "Es ist **05:10**.", "Es ist **05:10:19**."),
    ("Nur die Uhrzeit", "Es ist 05:10.", "05:10:19"),
    ("Wie spät ist es?", "05:10 und 06:10", None),
    ("Wie spät ist es?", "Der Termin beginnt um 06:10.", None),
    ("Wie spät ist es in 30 Minuten?", "05:40", None),
    ("Wie spät ist es?", "Es ist 05:10. " + "x" * 1100, None),
])
def test_visible_text(message, raw, expected):
    q = AnswerQuality(message)
    q.observe("get_current_time", CLOCK)
    assert q.finish(raw) == (expected or raw)
    for size in (1, 5, len(raw)):
        assert streamed(q, raw, size) == (expected or raw)


def test_overlapping_tool_rounds():
    q = AnswerQuality("Nutze get_current_time und sage Zeitvergleich.")
    q.observe("get_current_time", CLOCK)
    assert streamed(q, "Zeitvergleich.Zeitvergleich.", 1, "Zeitvergleich.") == ""
    assert streamed(q, "Zeitvergleich. Es ist 05:10.", 1, "Zeitvergleich.") == "\n\nEs ist 05:10:19."


def test_no_guessing_on_failed_or_multiple_results():
    q = AnswerQuality("Nur die Uhrzeit")
    q.observe("get_current_time", dict(CLOCK, success=False))
    assert q.finish("Fehler") == "Fehler"
    q = AnswerQuality("Nur die Uhrzeit")
    q.observe("get_current_time", CLOCK)
    q.observe("get_current_time", CLOCK)
    assert q.finish("Beide Zeiten") == "Beide Zeiten"


def test_resume_requires_explicit_request():
    assert not is_text_resume("Setze deine Antwort fort und lösche den Termin.")
    assert not is_text_resume("Mach weiter")
    assert "letzten sichtbaren Satz" in continuation(RESUME, []).instruction


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt,expected", [
    (RESUME, "letzten sichtbaren Stelle"), (VARIANT_REQUEST, "alternative Fassung")
])
async def test_resume_stream(stream_environment, prompt, expected):
    history = [{"role": "assistant", "content": PARTIAL}]

    async def stream(model, messages, *args, tools=None):
        assert tools is None
        assert messages[-2] == history[0]
        assert expected in messages[0]["content"]
        yield "content", "ein Backup."

    with patch.object(gen, "get_linep_provider") as provider, patch.object(gen, "get_tool_executor") as executor:
        provider.return_value.chat_stream = stream
        events = decode([line async for line in gen.stream_ollama_response(
            prompt, user_id=1, conversation_history=history, session_lock=stream_environment.mock_lock)])
    executor.assert_not_called()
    assert "".join(e["text"] for e in events if e["type"] == "content") == "ein Backup."


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt,expected", [
    (RESUME, "letzten sichtbaren Stelle"), (VARIANT_REQUEST, "alternative Fassung")
])
async def test_resume_normal_chat(store, prompt, expected):
    store.execute(text("""INSERT INTO chat_messages(session_id, user_id, role, content, timestamp)
                          VALUES (42, 1, 'assistant', :partial, CURRENT_TIMESTAMP)"""), {"partial": PARTIAL})
    store.commit()
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(personality=None, custom_instructions=None)),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "_execute_tool_call_if_needed") as tools,
        patch.object(chat, "persist_chat_turn"),
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value="ein Backup.") as model,
    ):
        config.return_value.get_system_prompt.return_value = ""
        result = await chat.chat_with_liara(chat.ChatRequest(message=prompt, session_id=42),
                                           SimpleNamespace(id=1, username="qa", full_name="QA"), store)
    assert result.response == "ein Backup."
    tools.assert_not_called()
    assert PARTIAL in model.call_args.kwargs["context"]
    assert expected in model.call_args.kwargs["custom_system_prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("partial,visible", [
    ("\x60\x60\x60json\n[42,", "\x60\x60\x60json\n[42,"),
    ("<tool_call>private", ""),
    ("<think>private", ""),
    ("Teilantwort<tasks>private", "Teilantwort"),
])
async def test_limit_releases_buffered_partial_text(stream_environment, partial, visible):

    async def stream(*args, **kwargs):
        yield "content", partial
        raise gen.LinepOutputLimitError("limit")

    with patch.object(gen, "get_linep_provider") as provider:
        provider.return_value.chat_stream = stream
        events = decode([line async for line in gen.stream_ollama_response(
            "Nur JSON", user_id=1, session_lock=stream_environment.mock_lock)])
    assert "".join(e["text"] for e in events if e["type"] == "content") == visible
    assert events[-1]["error"]["error_type"] == "length"
    assert "Setze deine Antwort fort" in events[-1]["error"]["message"]


@pytest.mark.asyncio
async def test_stale_variant_stops_before_turn(store, stream_environment):
    from sqlalchemy.orm import sessionmaker
    from services.chat_stream.prompt_stage import matches_latest_reply

    store.execute(text("""INSERT INTO chat_messages(id, session_id, user_id, role, content, timestamp)
                          VALUES (77, 42, 1, 'user', 'Frage', CURRENT_TIMESTAMP),
                                 (78, 42, 1, 'assistant', 'Neu', CURRENT_TIMESTAMP)"""))
    store.commit()
    assert matches_latest_reply(store, 42, 1, 78, None)
    assert matches_latest_reply(store, 42, 1, None, "Neu", 77)
    assert not matches_latest_reply(store, 42, 1, None, "Neu", 76)
    assert not matches_latest_reply(store, 42, 1, None, "Neu")
    assert not matches_latest_reply(store, 42, 2, 78, None)
    assert not matches_latest_reply(store, 42, 1, None, "Ne", 77)
    store.execute(text("UPDATE chat_messages SET model='task:tool (interrupted)' WHERE id=78"))
    assert matches_latest_reply(store, 42, 1, None, "Ne", 77).content == "Neu"
    assert not matches_latest_reply(store, 42, 1, None, "Ne", 76)
    store.commit()
    assert not matches_latest_reply(store, 42, 1, None, "Alt", 77)
    with patch.object(gen, "SessionLocal", sessionmaker(store.get_bind())), \
            patch.object(gen, "persist_user_turn_under_lock") as persist:
        events = decode([line async for line in gen.stream_ollama_response(
            VARIANT_REQUEST, session_id=42, user_id=1, reply_to_id=77,
            session_lock=stream_environment.mock_lock)])
    assert events[0]["type"] == "error"
    persist.assert_not_called()
    stream_environment.mock_lock.release.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [VARIANT_REQUEST, RESUME])
async def test_text_followup_rejects_unsolicited_native_call(stream_environment, prompt):
    async def stream(model, messages, *args, tools=None):
        assert tools is None
        yield "tool_call", '{"function":{"name":"create_task","arguments":{"title":"Test"}}}'

    with patch.object(gen, "get_linep_provider") as provider, patch.object(gen, "get_tool_executor") as executor:
        provider.return_value.chat_stream = stream
        events = decode([line async for line in gen.stream_ollama_response(
            prompt, user_id=1, conversation_history=[{"role": "assistant", "content": "Erstelle den Termin."}],
            session_lock=stream_environment.mock_lock)])
    executor.assert_not_called()
    assert events[-1]["type"] == "error"
