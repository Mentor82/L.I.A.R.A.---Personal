"""SSE regressions through the real guest and authenticated generators."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests import test_chat_stream_e2e as stream_fixtures
from api.routers import chat_streaming as router
from services.chat_stream.generator_stage import stream_ollama_response
from services.linep_provider import LinepOutputLimitError, LinepUnavailableError


def decode(lines):
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ")]


@pytest.fixture
def stream_environment():
    fixture = stream_fixtures.TestChatStreamE2E()
    fixture.setUp()
    try:
        with patch("services.chat_stream.generator_stage.cluster_configured", return_value=True), \
             patch("services.chat_stream.generator_stage.model_supports_tools", new_callable=AsyncMock) as caps, \
             patch("api.routers.chat_streaming.get_model_num_predict", new_callable=AsyncMock) as tokens, \
             patch("api.routers.chat_streaming.httpx.AsyncClient") as local:
            yield fixture
            caps.assert_not_awaited()
            tokens.assert_not_awaited()
            local.assert_not_called()
    finally:
        fixture.tearDown()


@pytest.mark.asyncio
async def test_authenticated_structured_tool_roundtrip_sse(stream_environment):
    requests = []
    call = {"id": "lookup-1", "function": {"name": "wikipedia_search", "arguments": {"query": "test"}}}

    async def stream(model, messages, max_tokens, temperature, tools=None):
        requests.append(deepcopy((model, messages, temperature, tools)))
        if len(requests) == 1:
            yield "thinking", "Prüfen"
            yield "tool_call", json.dumps(call)
        else:
            yield "content", "Antwort: geprüft."

    provider = MagicMock()
    provider.chat_stream = stream
    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"success": True, "result": {"text": "gefunden"}})
    with patch("services.chat_stream.generator_stage.get_linep_provider", return_value=provider), \
         patch("services.chat_stream.generator_stage.get_tool_executor", return_value=executor):
        events = decode([line async for line in stream_ollama_response(
            "Frage", model=None, temperature=0.3, user_id=1,
            session_lock=stream_environment.mock_lock)])
    assert len(requests) == 2
    assert requests[0][0] == "task:tool"
    assert requests[0][1][0]["role"] == "system"
    assert requests[0][2] == 0.3
    assert requests[0][3]
    assert requests[1][1][-2]["tool_calls"] == [call]
    assert requests[1][1][-1]["role"] == "tool"
    assert requests[1][1][-1]["tool_call_id"] == "lookup-1"
    assert "gefunden" in requests[1][1][-1]["content"]
    assert sum(e["type"] == "done" for e in events) == 1
    assert any(e["type"] == "agent_steps" for e in events)
    assert any(e["type"] == "thinking" for e in events)
    content = "".join(e.get("text", "") for e in events if e["type"] == "content")
    assert content == "Antwort: geprüft."
    assert "tool_call" not in content


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["visible", "blocked", "empty", "length", "updated"])
async def test_checklist_followup_guidance_and_token_limit(stream_environment, state):
    requests = []
    count = 2 if state == "updated" else 1
    items = [] if state == "empty" else [{"id": "step-0", "label": "Status prüfen", "done": False}]
    result = {"success": state != "blocked", "result": {"type": "tasks", "items": items}}
    results = [result]
    if state == "updated":
        results.append(deepcopy(result))
        results[-1]["result"]["items"][0]["done"] = True

    async def stream(model, messages, max_tokens, temperature, tools=None):
        requests.append((deepcopy(messages), max_tokens))
        if len(requests) <= count:
            mark = "x" if len(requests) == 2 else " "
            yield "tool_call", json.dumps({"id": str(len(requests)), "function": {
                "name": "update_task_checklist", "arguments": {"markdown": f"- [{mark}] Status prüfen"}}})
        elif state == "length":
            raise LinepOutputLimitError("limit")
        else:
            yield "content", "Ist der Server erreichbar?"

    execute = AsyncMock(side_effect=results)
    with patch("services.chat_stream.generator_stage.get_linep_provider") as provider, \
         patch("services.chat_stream.generator_stage.get_tool_executor") as executor:
        provider.return_value.chat_stream = stream
        executor.return_value.execute = execute
        events = decode([line async for line in stream_ollama_response(
            "Super! 🤦🏻‍♂️ Der Server ist wieder ausgefallen.", user_id=1,
            session_lock=stream_environment.mock_lock)])

    assert len(requests) == count + 1 and execute.await_count == count
    marker = "Die Checkliste ist bereits im Chat sichtbar"
    assert marker not in requests[0][0][0]["content"]
    assert len({limit for _, limit in requests}) == 1
    for (messages, _), expected in zip(requests[1:], results):
        assert messages[0]["role"] == "system"
        assert messages[0]["content"].count(marker) == int(state not in ("blocked", "empty"))
        assert json.loads(messages[-1]["content"]) == expected
    assert sum(e["type"] == "tasks" for e in events) == (0 if state == "blocked" else count)
    assert sum(e["type"] == "done" for e in events) == int(state != "length")
    if state == "length":
        assert events[-1]["error"]["error_type"] == "length"


@pytest.mark.asyncio
async def test_authenticated_cluster_failure_is_error_without_done(stream_environment):
    async def stream(*args, **kwargs):
        yield "content", "Teilantwort"
        raise LinepUnavailableError("private diagnostic")

    provider = MagicMock()
    provider.chat_stream = stream
    with patch("services.chat_stream.generator_stage.get_linep_provider", return_value=provider):
        events = decode([line async for line in stream_ollama_response(
            "Frage", model="task:fast", session_lock=stream_environment.mock_lock)])
    assert any(e["type"] == "error" for e in events)
    assert not any(e["type"] == "done" for e in events)
    assert "private diagnostic" not in str(events)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "transport", "tool", "length"])
async def test_guest_cluster_sse(failure):
    requests = []

    async def stream(*args, **kwargs):
        requests.append(deepcopy((args, kwargs)))
        yield "thinking", "Überlegen"
        if failure == "length":
            raise LinepOutputLimitError("private diagnostic")
        if failure == "transport":
            raise LinepUnavailableError("private diagnostic")
        if failure == "tool":
            yield "tool_call", json.dumps({"function": {"name": "forbidden", "arguments": {}}})
        else:
            yield "content", "Hallo!"

    provider = MagicMock()
    provider.chat_stream = stream
    embedding = MagicMock()
    embedding.detect_intent.return_value = "conversation"
    with patch.object(router, "cluster_configured", return_value=True), \
         patch.object(router, "get_linep_provider", return_value=provider), \
         patch.object(router, "get_embedding_service", return_value=embedding), \
         patch.object(router.requests, "post") as local:
        events = decode([line async for line in router.stream_guest_response("Hallo")])
    local.assert_not_called()
    args, kwargs = requests[0]
    assert args[0] == "task:fast"
    assert [m["role"] for m in args[1]] == ["system", "user"]
    assert args[1][-1]["content"] == "Hallo"
    if failure == "length":
        assert "Ausgabelimit" in events[-1]["error"]
    assert args[2:] == (300, 0.7)
    assert kwargs["tools"] is None
    assert sum(e["type"] == "done" for e in events) == (0 if failure else 1)
    assert sum(e["type"] == "error" for e in events) == (1 if failure else 0)
    assert "private diagnostic" not in str(events)


@pytest.mark.asyncio
async def test_guest_local_mode_still_streams():
    response = MagicMock()
    response.iter_lines.return_value = [json.dumps({"response": "Lokal"}), json.dumps({"done": True})]
    embedding = MagicMock()
    embedding.detect_intent.return_value = "conversation"
    with patch.object(router, "cluster_configured", return_value=False), \
         patch.object(router, "get_embedding_service", return_value=embedding), \
         patch.object(router.requests, "post", return_value=response) as local:
        events = decode([line async for line in router.stream_guest_response("Hallo")])
    assert local.call_args.kwargs["json"]["model"] == "llama3.2:1b"
    assert sum(e["type"] == "done" for e in events) == 1
    assert "".join(e.get("text", "") for e in events if e["type"] == "content") == "Lokal"


@pytest.mark.asyncio
async def test_authenticated_disconnect_closes_stream_and_releases_lock(stream_environment):
    closed = []

    async def stream(*args, **kwargs):
        try:
            yield "thinking", "start"
            yield "content", "never consumed"
        finally:
            closed.append(True)

    provider = MagicMock()
    provider.chat_stream = stream
    with patch("services.chat_stream.generator_stage.get_linep_provider", return_value=provider):
        generator = stream_ollama_response("Frage", session_lock=stream_environment.mock_lock)
        async for line in generator:
            if '"thinking"' in line:
                break
        await generator.aclose()
        # Nested generators may be finalized by the event loop on its next turn.
        import asyncio
        for _ in range(3):
            await asyncio.sleep(0)
    assert closed
    stream_environment.mock_lock.release.assert_called_once()


@pytest.mark.parametrize("model,expected", [(None, "task:fast"), ("chosen-model", "chosen-model")])
def test_nonstream_chat_routes_structured_roles_and_explicit_models(model, expected):
    from liara_engine.nlp.ollama_client import OllamaClient
    provider = MagicMock()
    provider.chat_sync.return_value = "Antwort"
    with patch.object(OllamaClient, "_cluster_enabled", return_value=True), \
         patch("services.linep_provider.get_linep_provider", return_value=provider), \
         patch("requests.post") as local:
        assert OllamaClient().chat("Frage", model=model, system_prompt="System") == "Antwort"
    local.assert_not_called()
    args = provider.chat_sync.call_args.args
    assert args[0] == expected
    assert args[1] == [{"role": "system", "content": "System"}, {"role": "user", "content": "Frage"}]


def test_nonstream_cluster_failure_has_no_http_fallback():
    from liara_engine.nlp.ollama_client import OllamaClient
    provider = MagicMock()
    provider.chat_sync.side_effect = LinepUnavailableError("unavailable")
    with patch.object(OllamaClient, "_cluster_enabled", return_value=True), \
         patch("services.linep_provider.get_linep_provider", return_value=provider), \
         patch("requests.post") as local:
        with pytest.raises(LinepUnavailableError):
            OllamaClient().chat("Frage")
    local.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("limited", [False, True])
async def test_successful_tool_with_incomplete_final_answer(stream_environment, limited):
    async def stream(model, messages, *args, **kwargs):
        if messages[-1]["role"] != "tool":
            yield "content", "Ich prüfe das."
            yield "tool_call", json.dumps({"function": {"name": "get_current_time", "arguments": {}}})
        else:
            if limited:
                yield "content", "Schau auf die Status-Seite deines Host"
                raise LinepOutputLimitError("private diagnostic")
            yield "content", "  "

    provider = MagicMock()
    provider.chat_stream = stream
    executor = MagicMock()
    executor.execute = AsyncMock(return_value={"success": True, "result": {}})
    with patch("services.chat_stream.generator_stage.get_linep_provider", return_value=provider), \
         patch("services.chat_stream.generator_stage.get_tool_executor", return_value=executor), \
         patch.object(router.MoodSystem, "update_mood") as update:
        events = decode([line async for line in stream_ollama_response(
            "Wie spät ist es?", user_id=1, session_lock=stream_environment.mock_lock)])
    assert [e["items"][-1]["status"] for e in events if e["type"] == "agent_steps"] == ["running", "done"]
    executor.execute.assert_awaited_once()
    assert events[-1]["error"]["error_type"] == ("length" if limited else "empty_response")
    if limited:
        assert "Fortsetzung" in events[-1]["error"]["message"]
    assert not any(e["type"] == "done" for e in events)
    update.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal,reason", [
    (None, "missing_terminal"),
    ({"done": True, "done_reason": "length"}, "length"),
    ({"error": "diagnostic"}, "provider_error"),
])
async def test_incomplete_ollama_answer(terminal, reason):
    async def chunks():
        yield json.dumps({"message": {"content": "Teilantwort"}})
        if terminal:
            yield json.dumps(terminal)

    fixture = stream_fixtures.TestChatStreamE2E()
    fixture.setUp()
    try:
        with patch("services.chat_stream.generator_stage.cluster_configured", return_value=False), \
             patch("services.chat_stream.generator_stage.model_supports_tools", new_callable=AsyncMock, return_value=False), \
             patch.object(router, "get_model_num_predict", new_callable=AsyncMock, return_value=256), \
             patch.object(router.httpx, "AsyncClient") as client, \
             patch.object(router.MoodSystem, "update_mood") as update:
            client.return_value.__aenter__.return_value = client.return_value
            response = MagicMock()
            client.return_value.stream.return_value.__aenter__.return_value = response
            response.aiter_lines.side_effect = chunks
            events = decode([line async for line in stream_ollama_response(
                "Hallo", user_id=1, session_lock=fixture.mock_lock)])
        assert events[-1]["error"]["error_type"] == reason
        assert not any(e["type"] == "done" for e in events)
        update.assert_not_called()
    finally:
        fixture.tearDown()


@pytest.mark.asyncio
async def test_chat_retry_uuid_survives_new_database_message_id(stream_environment, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from liara_engine.memory import mood_system as mood
    from api.models.mood_state import UserMoodState, MoodHistoryEntry

    engine = create_engine("sqlite://")
    UserMoodState.__table__.create(engine)
    MoodHistoryEntry.__table__.create(engine)
    monkeypatch.setattr(mood, "SessionLocal", sessionmaker(engine))
    request = router.StreamChatRequest(message="Danke", session_id=42,
                                       turn_id="b514d592-6dd1-4897-9209-c69a6430ecef")

    async def stream(*args, **kwargs):
        yield "content", "Bitte!"

    provider = MagicMock()
    provider.chat_stream = stream
    with patch("services.chat_stream.generator_stage.get_linep_provider", return_value=provider), \
         patch("services.chat_stream.generator_stage.persist_user_turn_under_lock", side_effect=[11, 12]), \
         patch("services.chat_stream.generator_stage.persist_assistant_turn", return_value=77):
        for expected in [True, False]:
            events = decode([line async for line in stream_ollama_response(
                request.message, user_id=1, session_id=request.session_id, turn_id=request.turn_id,
                conversation_history=[], memory_enabled=False, session_lock=stream_environment.mock_lock)])
            assert next(e["mood_updated"] for e in events if e["type"] == "done") is expected
    assert mood.MoodSystem(1).count_history() == 1
    engine.dispose()


@pytest.mark.asyncio
async def test_whitespace_is_not_saved_as_interrupted_answer(stream_environment):
    async def stream(*args, **kwargs):
        yield "content", "  \n "

    provider = MagicMock()
    provider.chat_stream = stream
    with patch("services.chat_stream.generator_stage.get_linep_provider", return_value=provider), \
         patch("services.chat_stream.generator_stage.persist_assistant_turn") as persist:
        events = decode([line async for line in stream_ollama_response(
            "Hallo", user_id=1, session_id=42, user_message_id=7, memory_enabled=False,
            conversation_history=[], session_lock=stream_environment.mock_lock)])
    assert events[-1]["error"]["error_type"] == "empty_response"
    persist.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id,expected", [(41, "playful"), (42, "calm"), (43, "neutral")])
async def test_context_is_loaded_before_tone_and_scoped_to_owner(stream_environment, session_id, expected):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from services.chat_stream import generator_stage as stage

    engine = create_engine("sqlite://")
    with engine.begin() as db:
        db.execute(text("CREATE TABLE chat_sessions (id INTEGER, user_id INTEGER)"))
        db.execute(text("CREATE TABLE chat_messages (id INTEGER, session_id INTEGER, role TEXT, content TEXT, timestamp INTEGER)"))
        db.execute(text("INSERT INTO chat_sessions VALUES (41,1),(42,1),(43,2)"))
        db.execute(text("""INSERT INTO chat_messages VALUES
            (1,41,'assistant','Das war ein freundlicher Scherz 😂',1),
            (2,42,'assistant','Es gab wiederholt Datenverlust.',1),
            (3,43,'assistant','Es gab wiederholt Datenverlust.',1)"""))
    prompts = []

    async def stream(model, messages, *args, **kwargs):
        prompts.append(messages[0]["content"])
        yield "content", "Antwort"

    provider = MagicMock()
    provider.chat_stream = stream
    config = MagicMock()
    config.get_max_tokens.return_value = 256
    with patch.object(router, "get_config_service", return_value=config), \
         patch.object(stage, "SessionLocal", sessionmaker(engine)), \
         patch.object(stage, "get_linep_provider", return_value=provider), \
         patch.object(stage, "persist_local_turn", return_value=(77, None)) as local, \
         patch.object(stage, "persist_assistant_turn", return_value=77) as persist, \
         patch("services.chat_stream.request_stage.load_structured_session_state", return_value=None):
        events = decode([line async for line in stream_ollama_response(
            "Du spinnst 😂", user_id=1, session_id=session_id, user_message_id=7,
            memory_enabled=False, session_lock=stream_environment.mock_lock)])
    assert events[0]["mood"] == expected
    assert any(event["type"] == "done" for event in events), events[-1]
    reply = "".join(e["text"] for e in events if e["type"] == "content")
    if expected == "neutral":
        assert not prompts
        assert reply == local.call_args.args[5] == "Wie meinst du das gerade?"
        persist.assert_not_called()
        engine.dispose()
        return
    assert ("geschilderten Datenverlust" in prompts[0]) == (expected == "calm")
    local.assert_not_called()
    assert reply == persist.call_args.kwargs["full_response_text"]
    if expected == "calm":
        assert "Datenverlust" in reply and "Antwort" not in reply
    else:
        assert reply == "Antwort"
    engine.dispose()


@pytest.mark.parametrize("in_flight,completed", [(True, False), (False, True), (False, False)])
def test_reserve_stream_turn_before_actions(in_flight, completed):
    from types import SimpleNamespace
    from contextlib import contextmanager
    request = router.StreamChatRequest(message="Danke", session_id=42,
                                       turn_id="b514d592-6dd1-4897-9209-c69a6430ecef")
    db = MagicMock()
    query = db.query.return_value.filter_by
    query.return_value.first.return_value = (1,) if completed else None
    with patch.object(router, "get_redis_service") as service:
        create_lock = service.return_value.client.lock
        lock = create_lock.return_value
        lock.acquire.return_value = not in_flight
        reservation = contextmanager(router.reserve_stream_turn)(request, SimpleNamespace(id=7), db)
        if in_flight or completed:
            with pytest.raises(router.HTTPException) as exc:
                with reservation:
                    pytest.fail("duplicate reached action handling")
            assert exc.value.status_code == 409
        else:
            with reservation:
                lock.release.assert_not_called()
        assert create_lock.call_args.args[0] == f"chat_turn:7:42:{request.turn_id}"
        if in_flight:
            lock.release.assert_not_called()
            query.assert_not_called()
        else:
            query.assert_called_once_with(user_id=7, session_id=42, turn_key=f"turn:{request.turn_id}")
            lock.release.assert_called_once()
