"""Authenticated chat plans the reads before the first model response."""
import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat, chat_streaming as router
from services import productivity_tools as productivity
from services.chat_reads import model_result, read_plan
from services.tool_executor import ToolExecutor
from services.chat_stream import generator_stage as gen

USER = SimpleNamespace(id=1, username="qa", full_name="QA")
QUESTION = "Zeig mir meine Aufgaben, Termine und Notizen."
TASKS, CALENDAR, NOTES = "list_tasks", "list_calendar_events", "list_notes"


@pytest.mark.parametrize("message,names", [
    (QUESTION, [TASKS, CALENDAR, NOTES]),
    ("Prüfe Kalender und Aufgaben.", [CALENDAR, TASKS]),
    ("Kannst du mir meine Termine und Notizen zeigen?", [CALENDAR, NOTES]),
    ("Welche Aufgaben und Termine habe ich?", [TASKS, CALENDAR]),
    ("Bitte liste meine Notizen und meine Aufgaben auf.", [NOTES, TASKS]),
    ("Nutze list_tasks, list_notes und list_calendar_events.", [TASKS, NOTES, CALENDAR]),
    ("Call list_notes({}), list_calendar_events({}), list_tasks({}). Then print the three titles.",
     [NOTES, CALENDAR, TASKS]),
    ("Rufe list_tasks, list_calendar_events und list_notes als drei unabhängige native Tool Calls "
     "zusammen in der ersten Runde auf, jeweils ohne Filter. Gib danach die drei gefundenen Titel "
     "in der Reihenfolge Aufgabe, Termin, Notiz an. Keine Änderungen.", [TASKS, CALENDAR, NOTES]),
])
def test_direct_requests(message, names):
    assert [c["function"]["name"] for c in read_plan(message)] == names


@pytest.mark.parametrize("message", [
    "Zeige alle Aufgaben und Termine.", "Kannst du Termine und Notizen anzeigen?",
    "Zeig meine Aufgaben und die passenden Notizen dazu.", "Zeig Aufgaben und Notizen zu Projekt X.",
    "Zeig meine Notizen und Termine. Nenne die drei Titel.", "Zeige Termine und Aufgaben nur als Anzahl.",
    "Zeig Aufgaben und Notizen. Verschiebe den ersten Termin.", "Zeig Aufgaben und Kalender im Vergleich.",
    "Zeige meine Aufgaben", "Zeige Aufgaben und Aufgaben", "Zeig Termine und Kalender",
    "Zeig mir meine Aufgaben und Termine von morgen.", "Bitte keine Aufgaben und Notizen.",
    "Zeig mir die Aufgaben und lösche die Notizen.", "Zeig Notizen und Aufgaben. Lösche die erste.",
    "Zeige Aufgaben und dazu passende Termine.", "Rufe zuerst list_tasks und danach list_notes auf.",
    "Rufe list_tasks und list_notes auf, wenn ich Termine habe.", "Erkläre list_tasks und list_notes.",
    "Zeig meine Aufgaben und Notizen. Aber keine privaten!", "Zeig nur offene Aufgaben und Notizen",
    "Zeige list_tasks und list_notes. Arguments: {\"limit\": 0} for both.",
    "Zitat: Zeige meine Aufgaben und Termine.", "Zeige meine Aufgaben und Termine. Keine Termine.",
])
def test_ambiguous_is_not_a_plan(message):
    assert not read_plan(message)
    assert not read_plan(QUESTION, ["image"])


def test_common_limit_applies_to_both():
    plan = read_plan('Call both list_notes and list_calendar_events in parallel using the tools. '
                     'Arguments: {"limit": 1} for both. Then output both titles.')
    assert [c["function"]["arguments"] for c in plan] == [{"limit": 1}, {"limit": 1}]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_routes_overlap_and_summarize_once(store, stream):
    prefs = dict(memory_enabled=False, personality=None, custom_instructions=None)
    opened, closed, models = [], [], []
    ready = asyncio.Event()

    async def execute(call, user_id, **kwargs):
        assert user_id == 1 and kwargs["user_message"] == QUESTION
        opened.append(call.tool_name)
        if len(opened) == 3:
            ready.set()
        await asyncio.wait_for(ready.wait(), 1)
        closed.append(call.tool_name)
        if call.tool_name == TASKS:
            return {"success": False, "error": "Testfehler"}
        return {"success": True, "result": {"title": "QA-" + call.tool_name}}

    async def provider(model, messages, *args, tools=None):
        assert len(closed) == 3 and tools is None
        models.append(messages)
        yield "content", "Teilergebnis"

    def normal(**kwargs):
        assert len(closed) == 3
        models.append(kwargs)
        return "Teilergebnis"

    with (
        patch.object(chat, "get_user_preferences", return_value=prefs),
        patch.object(router, "get_user_preferences", return_value=prefs),
        patch.object(router, "get_location_context", return_value=None),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "get_tool_executor") as regular,
        patch.object(gen, "get_tool_executor") as streaming,
        patch.object(gen, "get_linep_provider") as linep,
        patch("liara_engine.nlp.ollama_client.ask_liara", side_effect=normal),
    ):
        regular.return_value.execute = streaming.return_value.execute = execute
        linep.return_value.chat_stream = provider
        config.return_value.get_system_prompt.return_value = ""
        if stream:
            response = await router.stream_chat(router.StreamChatRequest(message=QUESTION, session_id=42), USER, store)
            events = decode([line async for line in response.body_iterator])
            steps = [e["items"] for e in events if e["type"] == "agent_steps"]
            assert [s["status"] for s in steps[0]] == ["running"] * 3
            assert [s["status"] for s in steps[-1]] == ["error", "done", "done"]
            assert [e["text"] for e in events if e["type"] == "content"] == ["Teilergebnis"]
            results = [m for m in models[0] if m["role"] == "tool"]
            assert [r["tool_call_id"] for r in results] == [f"chat-read-{i}" for i in range(3)]
            data = str(results)
        else:
            result = await chat.chat_with_liara(chat.ChatRequest(message=QUESTION), USER, store)
            assert result.response == "Teilergebnis"
            assert "QA-list_notes" not in models[0]["custom_system_prompt"]
            data = models[0]["context"]
    assert len(models) == 1
    assert opened == [TASKS, CALENDAR, NOTES]
    assert all(t in data for t in ("Testfehler", "QA-list_calendar_events", "QA-list_notes"))


@pytest.mark.asyncio
async def test_unavailable_tool_disables_whole_plan(stream_environment):
    async def provider(*args, **kwargs):
        yield "content", "Nicht verfügbar."

    with (patch.object(gen, "get_linep_provider") as linep,
          patch.object(gen, "get_tool_executor") as executor,
          patch.object(gen, "chat_tools", return_value=[{"function": {"name": TASKS}}])):
        linep.return_value.chat_stream = provider
        events = decode([line async for line in gen.stream_ollama_response(
            QUESTION, user_id=1, session_lock=stream_environment.mock_lock)])
    executor.assert_not_called()
    assert any(e["type"] == "done" for e in events)

@pytest.mark.asyncio
async def test_real_list_queries_overlap_and_stay_scoped(store, monkeypatch):
    engine = store.get_bind()
    for model in (productivity.Note, productivity.CalendarEvent, productivity.Task):
        model.__table__.create(engine)
    monkeypatch.setattr(productivity, "SessionLocal", sessionmaker(engine))
    monkeypatch.setattr(productivity, "store_in_4d_memory", lambda **kwargs: None)
    for uid in (1, 2):
        for name, args in (
            ("create_task", {"title": f"Aufgabe-{uid}"}),
            ("create_note", {"title": f"Notiz-{uid}", "content": "Text"}),
            ("create_calendar_event", {"title": f"Termin-{uid}", "start_time": "2027-01-08 14:00",
                                       "end_time": "2027-01-08 15:00"}),
        ):
            assert productivity.execute_productivity_tool(name, uid, args)["success"]

    # None of the three SELECTs can finish until all three connections enter.
    barrier = threading.Barrier(3, timeout=3)
    threads = set()
    tables = [m.__tablename__ for m in (productivity.Note, productivity.CalendarEvent, productivity.Task)]

    def before_query(conn, cursor, statement, params, context, many):
        if (statement.startswith("SELECT") and any(f"FROM {table} " in statement for table in tables)
                and threading.get_ident() not in threads):
            threads.add(threading.get_ident())
            barrier.wait()

    async def model(model, messages, *args, tools=None):
        data = str([m for m in messages if m["role"] == "tool"])
        assert tools is None
        for title in ("Aufgabe", "Termin", "Notiz"):
            assert f"{title}-1" in data and f"{title}-2" not in data
        yield "content", "Alle drei Listen geprüft."

    with (patch("services.tool_executor.get_web_search_service"),
          patch("services.tool_executor.get_location_service"),
          patch("services.tool_executor.get_search_broker"),
          patch("services.tool_executor.get_proxy_sandbox")):
        executor = ToolExecutor()
    monkeypatch.setattr(gen, "get_tool_executor", lambda: executor)
    event.listen(engine, "before_cursor_execute", before_query)
    try:
        with (patch.object(gen, "get_linep_provider") as linep,
              patch.object(ToolExecutor, "_invalidate_contradicted_capability_denials", new_callable=AsyncMock)):
            linep.return_value.chat_stream = model
            events = decode([line async for line in gen.stream_ollama_response(QUESTION, user_id=1)])
    finally:
        event.remove(engine, "before_cursor_execute", before_query)
    assert len(threads) == 3 and not barrier.broken
    assert "".join(e["text"] for e in events if e["type"] == "content") == "Alle drei Listen geprüft."

def test_title_only_omits_contents_without_changing_original():
    raw = {"success": True, "result": {"notes": [{"title": "Plan", "content": "private"}]}}
    op = SimpleNamespace(name=NOTES, result=raw, failed=False)
    assert model_result(op, "Nur die Titel.")["result"] == {"notes": [{"title": "Plan"}], "count": 1}
    assert model_result(op, QUESTION)["result"]["notes"][0]["content"] == "private"

@pytest.mark.asyncio
async def test_planned_batch_closes_tool_access_for_summary(stream_environment):
    async def model(model, messages, *args, tools=None):
        assert tools is None
        yield "tool_call", json.dumps({"function": {"name": "create_task", "arguments": {"title": "X"}}})

    with (patch.object(gen, "get_linep_provider") as linep, patch.object(gen, "get_tool_executor") as executor):
        executor.return_value.execute = execute = AsyncMock(return_value={"success": True, "result": {}})
        linep.return_value.chat_stream = model
        events = decode([line async for line in gen.stream_ollama_response(QUESTION, user_id=1)])
    assert [a.args[0].tool_name for a in execute.await_args_list] == [TASKS, CALENDAR, NOTES]
    assert events[-1]["type"] == "error"


@pytest.mark.asyncio
async def test_cancel_planned_batch_never_summarizes(stream_environment):
    started, cancelled = set(), set()
    ready = asyncio.Event()

    async def execute(call, *args, **kwargs):
        started.add(call.tool_name)
        if len(started) == 3:
            ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.add(call.tool_name)

    async def consume():
        async for _ in gen.stream_ollama_response(QUESTION, user_id=1):
            pass

    with (patch.object(gen, "get_linep_provider") as linep, patch.object(gen, "get_tool_executor") as executor):
        executor.return_value.execute = execute
        task = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(ready.wait(), 2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        linep.return_value.chat_stream.assert_not_called()
    assert cancelled == {TASKS, CALENDAR, NOTES}
