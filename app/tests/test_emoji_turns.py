"""Cases 21 and S26: one tool-free response per logical turn."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from api.models.mood_state import MoodHistoryEntry, UserMoodState
from api.routers import chat, chat_streaming as router
from liara_engine.memory import mood_system as mood
from services import tool_executor
from services.chat_stream import generator_stage as gen, persistence_stage as storage
from services.tool_parser import ToolCall


QUESTION = "Worauf beziehst du dich damit?"
USER = SimpleNamespace(id=1, username="qa")


@pytest.fixture
def store(tmp_path, stream_environment, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "chat.db"))
    factory = sessionmaker(engine)
    for model in (UserMoodState, MoodHistoryEntry):
        model.__table__.create(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE chat_sessions(id INTEGER PRIMARY KEY, user_id, updated_at)")
        conn.exec_driver_sql("INSERT INTO chat_sessions VALUES (42, 1, NULL)")
        conn.exec_driver_sql("""CREATE TABLE chat_messages(id INTEGER PRIMARY KEY,
            session_id, user_id, role, content, model, mood, thinking, tokens, tasks, timestamp)""")
    monkeypatch.setattr(mood, "SessionLocal", factory)
    monkeypatch.setattr(storage, "SessionLocal", factory)
    monkeypatch.setattr(router, "get_redis_service", MagicMock())
    monkeypatch.setattr(router, "_acquire_session_lock", lambda sid: stream_environment.mock_lock)
    monkeypatch.setattr(router, "get_user_preferences", lambda *_: dict(
        memory_enabled=True, personality=None, custom_instructions=None))
    monkeypatch.setattr(gen, "load_canonical_history", lambda *a, **k: [])
    monkeypatch.setattr(storage, "_remember_user", MagicMock())
    monkeypatch.setattr(storage, "_remember_assistant", MagicMock())
    with factory() as db:
        yield db
    engine.dispose()


async def send(db, path, turn, message="😡"):
    kwargs = dict(message=message, session_id=42, turn_id=turn)
    if path == "N":
        result = await chat.chat_with_liara(chat.ChatRequest(**kwargs), USER, db)
        assert result.mood == "neutral" and result.response == QUESTION
        assert result.intent == "unclear_emoji"
    else:
        request = router.StreamChatRequest(**kwargs)
        with contextmanager(router.reserve_stream_turn)(request, USER, db):
            response = await router.stream_chat(request, USER, db)
            events = decode([line async for line in response.body_iterator])
        assert [e["type"] for e in events] == ["metadata", "content", "done", "persisted"]
        assert events[0]["mood"] == "neutral" and events[1]["text"] == QUESTION
        assert events[2]["mood_updated"] and not events[2]["action_executed"]
        assert events[3]["success"] and events[3]["message_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["SS", "SN", "NS", "NN"])
@pytest.mark.parametrize("emoji", ["😡", "😠", "🤬", "😡 😠!!"])
async def test_same_id_across_transports(store, order, emoji):
    turn = uuid4()
    with (
        patch.object(gen, "get_linep_provider") as model,
        patch.object(gen, "chat_tools") as offered,
        patch.object(gen, "get_tool_executor") as executor,
        patch.object(chat, "_execute_tool_call_if_needed") as normal_tools,
        patch.object(router, "get_neo4j_service") as feedback,
    ):
        await send(store, order[0], turn, emoji)
        for retry in (emoji, "Notiz: anderer Inhalt"):
            with pytest.raises(router.HTTPException) as exc:
                await send(store, order[1], turn, retry)
            assert exc.value.status_code == 409
        for mock in (model, offered, executor, normal_tools, feedback):
            mock.assert_not_called()
    assert store.execute(text("SELECT role,content FROM chat_messages ORDER BY id")).all() == [
        ("user", emoji), ("assistant", QUESTION)]
    entry = store.query(MoodHistoryEntry).one()
    assert (entry.intensity, entry.interaction_type) == (0.35, "unclear_emoji")
    for effect in (storage._remember_user, storage._remember_assistant):
        assert effect.call_count == int(order[0] == "S")
    await send(store, order[1], uuid4(), emoji)
    assert store.query(MoodHistoryEntry).count() == 2
    assert store.execute(text("SELECT COUNT(*) FROM chat_messages")).scalar() == 4


@pytest.mark.asyncio
async def test_rollback_allows_retry_and_committed_turn_survives_memory_error(store):
    turn = uuid4()
    store.execute(text("""CREATE TRIGGER fail_message BEFORE INSERT ON chat_messages
        WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'write failure'); END"""))
    store.commit()
    with pytest.raises(chat.HTTPException) as exc:
        await send(store, "N", turn)
    assert exc.value.status_code == 500
    assert store.query(MoodHistoryEntry).count() == 0
    assert store.execute(text("SELECT COUNT(*) FROM chat_messages")).scalar() == 0
    store.execute(text("DROP TRIGGER fail_message"))
    store.commit()
    storage._remember_user.side_effect = RuntimeError("offline")
    await send(store, "S", turn)
    with pytest.raises(storage.DuplicateTurn):
        storage.persist_local_turn(mood.MoodSystem(1, session_id=42), mood.InteractionType.UNCLEAR_EMOJI,
                                   0.35, f"turn:{turn}", "😡", QUESTION)
    assert store.query(MoodHistoryEntry).count() == 1
    assert store.execute(text("SELECT COUNT(*) FROM chat_messages")).scalar() == 2


@pytest.mark.asyncio
async def test_existing_user_message_id_blocks_replay_without_client_uuid(store, stream_environment):
    store.execute(text("INSERT INTO chat_messages(id, session_id, user_id, role, content) "
                       "VALUES (7, 42, 1, 'user', '😡')"))
    store.commit()
    for retry in (False, True):
        events = decode([line async for line in gen.stream_ollama_response(
            "😡", user_id=1, session_id=42, user_message_id=7, conversation_history=[],
            session_lock=stream_environment.mock_lock, memory_enabled=True)])
        if retry:
            assert [e["type"] for e in events] == ["metadata", "error"]
            assert events[-1]["error"]["error_type"] == "duplicate_turn"
        else:
            assert events[1]["text"] == QUESTION and events[-1]["success"]
    assert store.execute(text("SELECT COUNT(*) FROM chat_messages")).scalar() == 2
    assert store.query(MoodHistoryEntry).count() == 1
    storage._remember_user.assert_not_called()
    storage._remember_assistant.assert_called_once()


@pytest.mark.asyncio
async def test_normal_request_conflicts_with_stream_lock(store):
    turn = uuid4()
    lock = router.get_redis_service().client.lock.return_value
    lock.acquire.return_value = False
    with pytest.raises(chat.HTTPException) as exc:
        await send(store, "N", turn)
    assert exc.value.status_code == 409
    assert router.get_redis_service().client.lock.call_args.args[0] == f"chat_turn:1:42:{turn}"
    assert store.query(MoodHistoryEntry).count() == 0


@pytest.mark.asyncio
async def test_non_hailo_response_after_commit(store):
    prefs = dict(memory_enabled=False, personality=None, custom_instructions=None)
    with (
        patch.object(chat, "hailo_enabled", return_value=False),
        patch.object(chat, "cluster_configured", return_value=True),
        patch.object(chat, "_get_personalized_context", return_value=""),
        patch.object(chat, "get_db_context"),
        patch.object(chat, "get_config_service"),
        patch.object(chat, "get_user_preferences", return_value=prefs),
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value="Hallo!"),
    ):
        req = chat.ChatRequest(message="Hallo", session_id=42, turn_id=uuid4())
        result = await chat.chat_with_liara(req, USER, store)
        assert result.response == "Hallo!"
        assert result.backend_latency_ms is result.backend_power_w is None
        with pytest.raises(chat.HTTPException) as exc:
            await chat.chat_with_liara(req, USER, store)
        assert exc.value.status_code == 409
    assert store.execute(text("SELECT COUNT(*) FROM chat_messages")).scalar() == 2


@pytest.mark.asyncio
async def test_forced_note_requires_actual_user_request(monkeypatch):
    for service in ("get_web_search_service", "get_search_broker", "get_proxy_sandbox"):
        monkeypatch.setattr(tool_executor, service, MagicMock())
    executor = tool_executor.ToolExecutor()
    executor._execute_tool = AsyncMock(return_value={})
    executor._invalidate_contradicted_capability_denials = AsyncMock()
    call = ToolCall(tool_name="create_note", parameters={"title": "Test", "content": "Probe"},
                    raw_text="", confidence=1.0)
    for msg in ("😡", "😠", "🤬", "Nein", "Okay", "„Notiz: Probe“", "Notiere nicht Probe"):
        result = await executor.execute(call, 1, session_id=42, user_message=msg, check_consent=False)
        assert not result["success"]
    for field, value in (("content", "Manipuliert"), ("parent_id", 99), ("tags", ["neu"])):
        with patch.dict(call.parameters, {field: value}):
            result = await executor.execute(call, 1, session_id=42, user_message='Notiz: "Test" Probe')
            assert not result["success"]
    assert not (await executor.execute(call, 1, session_id=42))["success"]
    executor._execute_tool.assert_not_awaited()
    result = await executor.execute(call, 1, user_message='Notiz: "Test" Probe', session_id=42)
    assert result["success"]
    executor._execute_tool.assert_awaited_once()
