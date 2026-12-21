"""Scheduling, result correlation, interruption and explicit resume."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_agent_cluster import cluster  # noqa: F401
from services.agents.productivity_agent import ProductivityAgent
from services.chat_stream import generator_stage as gen
from services.chat_stream.lock_guard import _race_with_lock_lost
from services.tool_run import ToolRun

pytestmark = pytest.mark.asyncio


def call(name, ident, **args):
    return {"id": ident, "function": {"name": name, "arguments": args}}


async def test_chat_parallel_reads_order_and_reuse(stream_environment):
    requests, started = [], []
    both = asyncio.Event()

    async def stream(model, messages, *args, tools=None):
        requests.append((list(messages), tools))
        if len(requests) == 1:
            yield "tool_call", json.dumps(call("list_tasks", "a"))
            yield "tool_call", json.dumps(call("list_calendar_events", "b"))
        elif len(requests) == 2:
            yield "tool_call", json.dumps(call("list_tasks", "c"))
        else:
            yield "content", "Erledigt."

    async def execute(tool, *args, **kwargs):
        started.append(tool.tool_name)
        if len(started) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 1)
        if tool.tool_name == "list_tasks":
            await asyncio.sleep(0)
        return {"success": True, "result": {"source": tool.tool_name}}

    with patch.object(gen, "get_linep_provider") as provider, patch.object(gen, "get_tool_executor") as executor:
        provider.return_value.chat_stream = stream
        executor.return_value.execute = execute
        events = decode([line async for line in gen.stream_ollama_response(
            "Prüfe Kalender und Aufgaben für morgen.", user_id=1, session_lock=stream_environment.mock_lock)])
    assert started == ["list_tasks", "list_calendar_events"]
    assert requests[-1][1] is None
    results = [m for m in requests[-1][0] if m["role"] == "tool"]
    assert [r["tool_call_id"] for r in results] == ["a", "b", "c"]
    assert [json.loads(r["content"])["result"]["source"] for r in results] == started + started[:1]
    steps = [e["items"] for e in events if e["type"] == "agent_steps"]
    assert [item["status"] for item in steps[0]] == ["running", "running"]
    assert "vorhandenes Ergebnis" in steps[-1][-1]["label"]
    assert any(e["type"] == "done" for e in events)


async def test_write_barrier_duplicate_and_fresh_clock():
    run = ToolRun()
    calls = [call(name, str(i)) for i, name in enumerate([
        "list_tasks", "list_tasks", "create_task", "list_tasks",
        "create_task", "get_current_time", "get_current_time",
    ])]
    execute = AsyncMock(return_value={"success": True})
    ops = []
    for group in run.groups(calls):
        await run.execute(group, execute)
        ops.extend(group)
    assert ops[1].reused and not ops[3].reused
    assert ops[4].failed and not ops[4].reused
    assert [a.args[0] for a in execute.await_args_list] == [
        "list_tasks", "create_task", "list_tasks", "get_current_time", "get_current_time",
    ]


async def test_failure_isolated_and_changed_arguments_allowed():
    run = ToolRun()
    execute = AsyncMock(side_effect=[RuntimeError("private"), {"ok": 1}, {"ok": 2}])
    ops = []
    for group in run.groups([call("list_notes", "1"), call("list_tasks", "2"),
                             call("list_notes", "3"), call("list_notes", "4", limit=2)]):
        await run.execute(group, execute)
        ops.extend(group)
    assert ops[0].failed and "private" not in str(ops[0].result)
    assert ops[1].result == {"ok": 1}
    assert ops[2].failed and ops[2].skipped
    assert ops[3].result == {"ok": 2}


async def test_explicit_refresh_and_request_isolation():
    execute = AsyncMock(return_value={"ok": 1})
    for run in (ToolRun(), ToolRun(request="Bitte erneut prüfen")):
        for group in run.groups([call("list_notes", "1"), call("list_notes", "2")]):
            await run.execute(group, execute)
    assert execute.await_count == 3


async def test_parent_cancel_stops_pending_reads():
    ready = asyncio.Event()
    started, stopped = [], []

    async def wait(name, args):
        started.append(name)
        if len(started) == 2:
            ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(name)

    run = ToolRun()
    group = next(run.groups([call("list_notes", "1"), call("list_tasks", "2")]))
    task = asyncio.create_task(_race_with_lock_lost(run.execute(group, wait), asyncio.Event()))
    await asyncio.wait_for(ready.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sorted(stopped) == sorted(started)


async def test_cancel_checkpoint_and_resume_without_duplicate_write(cluster):
    agent = ProductivityAgent(user_id=3)
    agent.execute_tool = AsyncMock(return_value={"task_id": 123})
    agent._save_answer_artifact = AsyncMock()
    agent._clear_continuation = AsyncMock()
    create = call("create_task", "first", title="Einkauf")
    cluster.chat_message_sync.side_effect = [
        {"tool_calls": [create, call("list_tasks", "later")]},
        {"tool_calls": [dict(create, id="retry"), call("list_tasks", "verify")]},
        {"content": "Erledigt."},
    ]
    with patch("services.session_workspace.save_agent_context") as save:
        result = await agent.run("Einkauf", user_id=3, session_id=7,
                                 is_cancelled=AsyncMock(side_effect=[False, False, True]))
    assert result["cancelled"]
    assert agent.execute_tool.await_count == 1
    ctx = save.call_args.args[-1]
    assert "create_task erfolgreich (task_id=123)" in ctx["continuation_summary"]
    with patch("services.session_workspace.load_agent_context", return_value=ctx):
        stale = await agent.run("", user_id=3, session_id=7, resume=True, resume_id="stale")
        assert not stale["success"] and cluster.chat_message_sync.call_count == 1
        final = await agent.run("", user_id=3, session_id=7, resume=True, resume_id=ctx["id"])
    assert final["success"]
    assert [a.args[0] for a in agent.execute_tool.await_args_list] == ["create_task", "list_tasks"]

async def test_validation_correction_only_runs_changed_query():
    run = ToolRun()
    execute = AsyncMock(side_effect=[
        {"success": False, "parameter_error": True, "error": "Missing required parameter: city"},
        {"success": True, "result": {"city": "Dresden"}},
    ])
    calls = [call("get_weather", "1"), call("get_weather", "2"), call("get_weather", "3", city="Dresden")]
    ops = []
    for group in run.groups(calls):
        await run.execute(group, execute)
        ops.extend(group)
    assert ops[0].failed and ops[1].skipped and not ops[2].failed
    assert execute.await_count == 2


async def test_bounded_groups_and_expiry():
    run = ToolRun()
    calls = [call("list_tasks", str(i), limit=i) for i in range(1, 6)]
    execute = AsyncMock(return_value={"success": True})
    sizes = []
    for group in run.groups(calls):
        sizes.append(len(group))
        await run.execute(group, execute)
    assert sizes == [3, 2]
    with patch("services.tool_run.time.monotonic", return_value=float("inf")):
        assert not next(run.groups(calls[:1]))[0].skipped


async def test_cached_round_keeps_only_missing_requested_reads(stream_environment):
    requested = ["list_notes", "list_notes", "list_tasks", "list_calendar_events"]
    offers = []

    async def stream(model, messages, *args, tools=None):
        i = len(offers)
        offers.append({t["function"]["name"] for t in tools or []})
        if i < len(requested):
            yield "tool_call", json.dumps(call(requested[i], str(i)))
        else:
            yield "content", "Alle drei Listen geprüft."

    with patch.object(gen, "get_linep_provider") as provider, patch.object(gen, "get_tool_executor") as executor:
        provider.return_value.chat_stream = stream
        execute = executor.return_value.execute = AsyncMock(return_value={"success": True, "result": {}})
        events = decode([line async for line in gen.stream_ollama_response(
            "Nutze list_tasks, list_notes und list_calendar_events für morgen.", user_id=1,
            session_lock=stream_environment.mock_lock)])
    assert offers[2:] == [{"list_tasks", "list_calendar_events"}, {"list_calendar_events"}, set()]
    assert [a.args[0].tool_name for a in execute.await_args_list] == ["list_notes", "list_tasks", "list_calendar_events"]
    assert any(e["type"] == "done" for e in events)


async def test_empty_priority_does_not_invent_filter_or_mutate_model_history():
    raw = call("list_tasks", "a", priority="", completed=False, limit=4)
    op = next(ToolRun().groups([raw]))[0]
    assert op.args == {"completed": False, "limit": 4}
    assert raw["function"]["arguments"]["priority"] == ""
    other = call("create_task", "b", priority="")
    assert next(ToolRun().groups([other]))[0].args["priority"] == ""


async def test_empty_read_recovery_restricted_and_bounded(cluster):
    from services.linep_provider import LinepEmptyResponseError
    agent = ProductivityAgent(user_id=3, max_steps=6)
    agent.execute_tool = AsyncMock(return_value={"count": 1})
    cluster.chat_message_sync.side_effect = [
        {"tool_calls": [call("list_tasks", "a")]},
        LinepEmptyResponseError("empty"),
        LinepEmptyResponseError("empty"),
    ]
    result = await agent.run("Nutze list_tasks und list_notes.")
    assert not result["success"]
    assert agent.execute_tool.await_count == 1
    assert cluster.chat_message_sync.call_count == 3
    assert [t["function"]["name"] for t in cluster.chat_message_sync.call_args.kwargs["tools"]] == ["list_notes"]
