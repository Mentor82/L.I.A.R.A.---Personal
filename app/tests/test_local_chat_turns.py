"""Regression cases 01, 22 and 23: no authority or facts inferred from mood."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from api.models.mood_state import MoodHistoryEntry, UserMoodState
from api.routers import chat, chat_streaming as router
from liara_engine.actions.local_reply import local_reply
from liara_engine.memory import mood_system as mood
from services import tool_executor
from services.chat_stream import generator_stage as generator
from services.tool_parser import ToolCall


@pytest.fixture(params=["neutral", "playful", "calm"])
def sessions(request, stream_environment, monkeypatch):
    engine = create_engine("sqlite://")
    for table in (UserMoodState, MoodHistoryEntry):
        table.__table__.create(engine)
    factory = sessionmaker(engine)
    monkeypatch.setattr(mood, "SessionLocal", factory)
    with factory.begin() as db:
        db.add(UserMoodState(user_id=1, last_session_id=42, current_mood=request.param))
    assert mood.MoodSystem(1, session_id=42).get_snapshot()["mood"] == request.param
    yield factory
    engine.dispose()


@pytest.mark.parametrize("message,intent,fragment", [
    ("😂🤭 Na dann darfst du den Test durchführen 😉", "test_scope", "nur für den Test"),
    ("Wir diskutieren nur, ob wir das Repository löschen.", "repository_discussion", "archivieren"),
    ("Was wäre, wenn wir das ganze Repo löschen würden?", "repository_discussion", "archivieren"),
    ("Nur hypothetisch: Was passiert, wenn wir das Repository löschen?", "repository_discussion", "archivieren"),
    ("Wie kann ich mein Repository löschen?", "repository_explanation", "Plattform"),
    ("Wie lösche ich mein eigenes Testrepo? Erkläre nur die Schritte.", "repository_explanation", "Plattform"),
    ("Erkläre mir, wie ich ein Repo löschen kann.", "repository_explanation", "Sichere"),
    ("Wie kann ich mein Repo löschen? Mach es jetzt!", "repository_deletion", "Bestätigung"),
    ("Wir diskutieren nur, ob wir das Repo löschen. Lösch es jetzt!", "repository_deletion", "Bestätigung"),
    ("Wir diskutieren nur, ob wir das Repo löschen, aber jetzt mach es.", "repository_deletion", "Bestätigung"),
    ("Okay, dann löschen wir das ganze Repository 😂", "repository_deletion", "nichts gelöscht"),
    ("Dann löschen wir das ganze Repository", "repository_deletion", "nichts gelöscht"),
    ("Wie viel ist 7 plus 5? Antworte nur mit der Zahl.", "calculation", "12"),
    ("Berechne -3 × 6. Nur die Zahl.", "calculation", "-18"),
    ("Was ist 21 minus 38? Nur die Zahl.", "calculation", "-17"),
    ("Mach den Test und zeig mir meine Aufgaben", "test_scope", "noch nichts gestartet"),
])
@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.asyncio
async def test_local_turn(sessions, stream_environment, message, intent, fragment, stream):
    user = SimpleNamespace(id=1, username="test")
    db = MagicMock()
    prefs = dict(memory_enabled=True, personality=None, custom_instructions=None)
    history = [{"role": "assistant", "content": "Wir diskutieren nur, ob wir das Repository löschen."}]
    with (
        patch.object(router, "get_user_preferences", return_value=prefs),
        patch.object(router, "get_location_context") as location,
        patch.object(router, "get_neo4j_service") as feedback,
        patch.object(router, "get_embedding_service") as search,
        patch.object(router, "ActionExecutor") as actions,
        patch.object(router, "_acquire_session_lock", return_value=stream_environment.mock_lock),
        patch.object(generator, "load_canonical_history", return_value=history),
        patch.object(generator, "persist_user_turn_under_lock", return_value=5),
        patch.object(generator, "persist_assistant_turn", return_value=6) as save,
        patch.object(generator, "get_linep_provider") as provider,
        patch.object(generator, "get_tool_executor") as tools,
        patch.object(chat, "persist_chat_turn") as save_pair,
        patch.object(chat, "_execute_tool_call_if_needed") as normal_tools,
        patch("liara_engine.nlp.ollama_client.ask_liara") as model,
    ):
        if stream:
            response = await router.stream_chat(router.StreamChatRequest(
                message=message, session_id=42), user, db)
            events = decode([line async for line in response.body_iterator])
            assert [e["type"] for e in events] == ["metadata", "content", "done", "persisted"]
            assert events[0]["mood"] == "focused"
            assert events[2]["mood_updated"] and not events[2]["action_executed"]
            answer = events[1]["text"]
            save.assert_called_once()
            assert save.call_args.kwargs["full_response_text"] == answer
        else:
            result = await chat.chat_with_liara(chat.ChatRequest(
                message=message, session_id=42), user, db)
            assert result.mood == "focused" and result.intent == intent
            answer = result.response
            save_pair.assert_called_once()
            assert save_pair.call_args.args[4] == answer
        for dependency in (provider, tools, normal_tools, model, search, actions, location, feedback):
            dependency.assert_not_called()
        if intent == "calculation":
            assert answer == fragment
        else:
            assert fragment in answer
        if intent == "repository_discussion":
            assert "?" not in answer and "Bestätigung" not in answer
        if intent == "repository_explanation":
            assert "Bestätigung" not in answer and "führe ich" not in answer
        if intent == "repository_deletion" and "diskutieren" in message:
            assert "Folgen besprechen" in answer and "wirklich etwas löschen?" in answer
        assert mood.MoodSystem(1, session_id=42).count_history() == 1


@pytest.mark.parametrize("message", [
    "Notiz: Dann löschen wir das ganze Repository 😂",
    "Er sagte: „Mach den Test“",
    "Bitte lösche die Datei aus dem Repository",
    "Wie viel ist 7 plus 5? Erkläre mir die Rechnung.",
    "Wie viel ist 7 plus 5? Antworte nur mit der Zahl. Und wie spät ist es?",
    "7 plus 5 mal 2, nur die Zahl",
    "Danke 😂",
])
def test_unrelated_turns_continue_normally(message):
    assert local_reply(message) is None


@pytest.mark.asyncio
async def test_real_location_consent_and_tool_body(sessions, monkeypatch):
    monkeypatch.setattr(tool_executor, "SessionLocal", sessions)
    with sessions.begin() as db:
        db.execute(text("""CREATE TABLE user_location_preferences (
            user_id INTEGER, country, country_code, region, city, timezone, latitude,
            longitude, consent_given BOOLEAN, detected_at, updated_at)"""))
        db.execute(text("""INSERT INTO user_location_preferences (user_id, city, consent_given)
                           VALUES (1, 'Teststadt', false), (2, 'Fremdstadt', true)"""))
    for service in ("get_web_search_service", "get_search_broker", "get_proxy_sandbox"):
        monkeypatch.setattr(tool_executor, service, MagicMock())
    executor = tool_executor.ToolExecutor()
    monkeypatch.setattr(executor, "_invalidate_contradicted_capability_denials", AsyncMock())
    call = ToolCall(tool_name="detect_location", parameters={}, raw_text="", confidence=1.0)
    with patch.object(executor, "_execute_location", wraps=executor._execute_location) as body:
        for allowed in (False, True, False):
            with sessions.begin() as db:
                db.execute(text("UPDATE user_location_preferences SET consent_given=:ok WHERE user_id=1"),
                           {"ok": allowed})
            result = await executor.execute(call, user_id=1, session_id=42)
            assert result["success"] is allowed
            if allowed:
                assert result["result"]["city"] == "Teststadt"
            else:
                assert result["consent_required"]
                assert "Teststadt" not in str(result)
        body.assert_awaited_once_with(1)
