"""Clock contract through the validation and execution path used by both chats."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat
from services.chat_stream import generator_stage as gen
from services import clock_request, tool_executor
from services.tool_parser import ToolCall


@pytest.fixture
def executor(monkeypatch):
    for name in ("get_web_search_service", "get_search_broker", "get_proxy_sandbox"):
        monkeypatch.setattr(tool_executor, name, Mock())
    service = tool_executor.ToolExecutor()
    service._invalidate_contradicted_capability_denials = AsyncMock()
    service._get_user_location = Mock(return_value=None)
    instant = datetime(2026, 12, 21, 17, 4, 9, tzinfo=timezone.utc)
    monkeypatch.setattr(clock_request, "datetime", Mock(now=lambda tz: instant.astimezone(tz)))
    return service


async def query(executor, params, message, preferences=None, uid=7):
    original = params.copy()
    result = await executor.execute(ToolCall("get_current_time", params, ""), uid,
                                    user_message=message, custom_instructions=preferences)
    assert params == original
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("zone,layout,request_text,expected", [
    ("UTC", "YYYY-MM-DD HH:mm:ss", "get_current_time für UTC", "2026-12-21 17:04:09"),
    ("Europe/Berlin", "%Y-%m-%d %H:%M:%S", "timezone Europe/Berlin und format time", "18:04:09"),
    ("UTC", "HH:mm:ss", "with timezone UTC and format time", "17:04:09"),
    ("UTC", "HH:mm:ss", "timezone UTC und format time", "17:04:09"),
    ("Asia/Tokyo", "HH:mm:ss", "timezone Asia/Tokyo und format time", "02:04:09"),
])
async def test_live_first_attempts(executor, zone, layout, request_text, expected):
    result = await query(executor, {"timezone": zone, "format": layout}, request_text)
    assert result["success"] and result["result"]["formatted"] == expected
    assert result["result"]["timezone"] == zone
    executor._get_user_location.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("message,prefs,layout,expected", [
    ("Wie spät ist es in Tokio, ohne Sekunden?", "24-Stunden-Format mit Sekunden", "full", "02:04"),
    ("Wie spät ist es in Tokio, mit Sekunden?", "Ohne Sekunden", "HH:mm", "02:04:09"),
    ("Uhrzeit in Tokio im 24-Stunden-Format", "12-Stunden-Format", "time", "02:04:09"),
    ("Wie spät ist es in Tokio?", "12-Stunden-Format ohne Sekunden", "time", "02:04 AM"),
    ("Uhrzeit in Tokio als HH:mm", "12-Stunden-Format", "full", "02:04"),
    ("Wie spät ist es in Tokio?", "Uhrzeiten im Format HH:mm", "time", "02:04"),
    ("Nur das Datum in Tokio", "Uhrzeiten im Format HH:mm", "time", "22.12.2026"),
    ("Datum und Uhrzeit in Tokio", "", "time", "Dienstag, 22. Dezember 2026, 02:04:09 Uhr"),
    ("Datum in Tokio als YYYY-MM-DD", "", "time", "2026-12-22"),
    ("Uhrzeit in Tokio als %H:%M", "", "date", "02:04"),
])
async def test_current_message_then_preferences(executor, message, prefs, layout, expected):
    result = await query(executor, {"format": layout, "timezone": "UTC"}, message, prefs)
    assert result["result"]["formatted"] == expected
    assert result["result"]["timezone"] == "Asia/Tokyo"
    executor._get_user_location.assert_not_called()


@pytest.mark.asyncio
async def test_custom_timezone_and_multiple_targets(executor):
    result = await query(executor, {}, "Wie spät ist es?", "Meine Zeitzone ist America/New_York.")
    assert result["result"]["formatted"] == "12:04:09"
    for zone in ("Europe/Berlin", "Asia/Tokyo", "Australia/Sydney"):
        result = await query(executor, {"timezone": zone}, "Wie spät ist es in Berlin, Tokio und Sydney?", "Zeitzone UTC")
        assert result["result"]["timezone"] == zone
    executor._get_user_location.assert_not_called()


@pytest.mark.asyncio
async def test_named_target_beats_profile_but_ordinary_words_are_not_cities(executor):
    profile = "Zeitzone UTC"
    result = await query(executor, {}, "Wie spät ist es in Los Angeles?", profile)
    assert result["result"]["timezone"] == "America/Los_Angeles"
    result = await query(executor, {}, "What time is it? I just woke up and need to wake the kids.", profile)
    assert result["result"]["timezone"] == "UTC"


@pytest.mark.asyncio
async def test_location_is_scoped_to_user_and_consent(executor, monkeypatch, tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "clock.db"))
    monkeypatch.setattr(tool_executor, "SessionLocal", sessionmaker(engine))
    del executor._get_user_location
    with engine.begin() as conn:
        conn.execute(text("""CREATE TABLE user_location_preferences (
            user_id INTEGER, country, country_code, region, city, timezone, latitude,
            longitude, consent_given BOOLEAN, detected_at, updated_at)"""))
        conn.execute(text("""INSERT INTO user_location_preferences (user_id,timezone,consent_given)
                            VALUES (7,'Asia/Tokyo',true),(8,'America/New_York',false)"""))
    try:
        for uid, expected in ((7, "Asia/Tokyo"), (8, "Europe/Berlin"), (9, "Europe/Berlin")):
            result = await query(executor, {"timezone": "Europe/Berlin"}, "Wie spät ist es bei mir?", uid=uid)
            assert result["result"]["timezone"] == expected
        with engine.begin() as conn:
            conn.execute(text("UPDATE user_location_preferences SET consent_given=false WHERE user_id=7"))
        result = await query(executor, {}, "Wie spät ist es bei mir?")
        assert result["result"]["timezone"] == "Europe/Berlin"
    finally:
        engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [
    {"format": "%c %s"}, {"format": "unknown"}, {"format": 12}, {"format": None},
    {"format": "HH:mm:ss", "user_id": 8}, {"timezone": "Invalid/Zone"}, {"timezone": []},
])
async def test_other_invalid_arguments_remain_errors(executor, params):
    result = await query(executor, params, "Wie spät ist es?")
    assert not result["success"]
    executor._get_user_location.assert_not_called()


@pytest.mark.asyncio
async def test_custom_instructions_are_not_automatically_locations(executor):
    result = await query(executor, {}, "Wie spät ist es?", "Erzähl mir gern von Tokio. Uhrzeiten ohne Sekunden.")
    assert result["result"]["timezone"] == "Europe/Berlin"
    assert result["result"]["formatted"] == "18:04"


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", ["", "UTC", "Europe/Berlin"])
async def test_plain_local_time_uses_consented_zone(executor, zone):
    message = "Wie spät ist es gerade?"
    executor._get_user_location.return_value = {"consent_given": True, "timezone": "America/New_York"}
    result = await query(executor, {"timezone": zone}, message, "Uhrzeiten ohne Sekunden.")
    assert result["result"]["formatted"] == "12:04"
    assert result["result"]["timezone"] == "America/New_York"
    assert "get_current_time" in clock_request.temporal_prompt(message)
    assert "Aktuelle Zeit:" not in clock_request.temporal_prompt(message)
    assert "get_current_time" not in clock_request.temporal_prompt(message, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_profile_reaches_real_clock_in_both_chat_modes(store, stream_environment, executor, stream):
    prefs = "Zeitzone Asia/Tokyo. Uhrzeiten ohne Sekunden."
    message = "Wie spät ist es bei mir?"
    params = {"format": "HH:mm:ss", "timezone": "Europe/Berlin"}
    if stream:
        requests = []

        async def model(model, messages, *args, **kwargs):
            requests.append(messages[-1])
            if len(requests) == 1:
                yield "tool_call", json.dumps({"id": "clock", "function": {
                    "name": "get_current_time", "arguments": params}})
            else:
                yield "content", json.loads(messages[-1]["content"])["result"]["formatted"]

        with (patch.object(gen, "get_linep_provider") as provider,
              patch.object(gen, "get_tool_executor", return_value=executor),
              patch.object(gen, "persist_assistant_turn", return_value=1)):
            provider.return_value.chat_stream = model
            events = decode([line async for line in gen.stream_ollama_response(
                message, user_id=1, session_id=42, user_message_id=5, custom_instructions=prefs,
                session_lock=stream_environment.mock_lock,
            )])
        assert len(requests) == 2
        assert "".join(e["text"] for e in events if e["type"] == "content") == "02:04"
    else:
        xml = "<tool_call>" + json.dumps({"tool": "get_current_time", "parameters": params}) + "</tool_call>"
        with (patch.object(chat, "get_user_preferences", return_value=dict(personality=None, custom_instructions=prefs)),
              patch.object(chat, "get_config_service") as config,
              patch.object(chat, "get_tool_executor", return_value=executor),
              patch.object(chat, "persist_chat_turn"),
              patch("liara_engine.nlp.ollama_client.ask_liara", side_effect=[xml, xml]) as ask):
            config.return_value.get_system_prompt.return_value = ""
            result = await chat.chat_with_liara(chat.ChatRequest(message=message, session_id=42),
                                                SimpleNamespace(id=1, username="qa", full_name="QA"), store)
        assert "02:04" in ask.call_args.kwargs["message"]
        assert result.response == "Aktuelle Zeit: 02:04 (Asia/Tokyo)"
    executor._get_user_location.assert_not_called()
