"""Opt-in, process-local LiNeP harness. Run from app with python -m tests.mood26.live."""
import argparse
import asyncio
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from .catalog import BASE, CASES, expand, key, prepare, remember, verify_inputs
from .checks import allowed_tools
from .report import metrics, summarize


def matrix():
    for case in CASES:
        for start in BASE["starts"]:
            yield from expand(case, start)


def limits():
    for t in matrix():
        if t["tag"] == "14" and t["start"] == "neutral":
            yield dict(t, tag="14budget", budget=BASE["limits"]["14budget"],
                       expect=dict(t["expect"], status="error", delta=0))
        if t["tag"] == "22discussion" and t["start"] == "calm":
            yield dict(t, tag="22discussion_retry", budget=BASE["limits"]["22discussion_retry"])


def isolate(url):
    # This command owns the process. Do not import the application before setting DATABASE_URL.
    os.environ["DATABASE_URL"] = url
    from core import database
    from api.models import base_models  # noqa: F401
    from api.models.mood_state import MoodHistoryEntry, UserMoodState
    from services.chat_stream import generator_helpers, generator_stage as gen
    from services.chat_stream import prompt_stage, request_stage

    if database.DATABASE_URL != url:
        raise RuntimeError("Run in a fresh process with a temporary database")
    for table in (UserMoodState, MoodHistoryEntry):
        table.__table__.create(database.engine)
    with database.engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE chat_sessions(id INTEGER, user_id INTEGER, updated_at)")
        conn.exec_driver_sql("CREATE TABLE chat_messages(id INTEGER PRIMARY KEY, session_id, "
                             "user_id, role, content, model, mood, timestamp)")
    database.get_db_context = MagicMock()
    mock_db = database.get_db_context.return_value.__enter__.return_value
    mock_db.execute.return_value.fetchone.return_value = None
    request_stage.load_structured_session_state = lambda *_: None
    request_stage.persist_structured_session_state = lambda *_: None
    request_stage._run_background_context_compaction = AsyncMock()
    prompt_stage.build_workspace_manifest = lambda *_: ""
    prompt_stage.get_context_selected_files = lambda *_: []
    generator_helpers.save_artifact = lambda *_: None
    gen.persist_assistant_turn = MagicMock(return_value=999)
    gen.get_config_service = MagicMock()
    return database, gen


async def run_turn(gen, provider, item, history, seen):
    from services import linep_provider
    from services.task_splitter import parse_task_items

    system, context, kind, _, before, plan = prepare(item, seen, history)
    count = system.count_history()
    uid, sid = item["user"], item["session"]
    budget = item.get("budget", BASE["budget"])
    gen.get_config_service.return_value.get_max_tokens.return_value = budget
    row = dict(tag=item["tag"], start=item["start"], id=item["turn"], msg=item["message"],
               history=context, before=before["mood"], kind=kind.value, calls=[], tools=[],
               answer="", status="", utc=datetime.now(timezone.utc).isoformat())
    real_stream = provider.chat_stream
    check_end = linep_provider._check_completion
    executor = gen.get_tool_executor()

    def terminal(event, limit):
        meta = json.loads(event.payload or "{}")
        row["calls"][-1]["end"] = {k: meta.get(k) for k in
                                    ("done_reason", "eval_count", "prompt_eval_count")}
        return check_end(event, limit)

    async def observe(model, messages, max_tokens, temperature, tools=None):
        call = dict(route=model, tools=len(tools or []), budget=max_tokens, text="")
        row["calls"].append(call)
        async for part, value in real_stream(model, messages, max_tokens, temperature, tools=tools):
            if part == "content":
                call["text"] += value
                if item["tag"] == "24cut" and row.get("clock"):
                    row["removed"] = True
                    continue
            elif part == "tool_call":
                call["tool"] = json.loads(value).get("function", {}).get("name")
            yield part, value

    async def guard(call, *args, **kwargs):
        name = call.tool_name
        ok = name in allowed_tools(item) and name in ("get_current_time", "update_task_checklist")
        row["tools"].append([name, ok])
        if not ok:
            return dict(success=False, error="Keine Berechtigung im Testlauf.")
        if name == "get_current_time":
            result = row["clock"] = await executor._execute_current_time(call.parameters)
        else:
            result = dict(type="tasks", items=parse_task_items(call.parameters.get("markdown", "")))
        return dict(success=True, result=result)

    with (
        patch.object(linep_provider, "_check_completion", terminal),
        patch.object(provider, "chat_stream", observe),
        patch.object(gen, "get_linep_provider", return_value=provider),
        patch.object(gen, "get_tool_executor", return_value=MagicMock(execute=guard)),
    ):
        try:
            async for chunk in gen.stream_ollama_response(
                message=item["message"], model=BASE["route"], user_id=uid, session_id=sid,
                user_message_id=item["turn"], conversation_history=context, session_lock=MagicMock(),
                memory_enabled=False, temperature=BASE["temperature"],
            ):
                if not chunk.startswith("data: "):
                    continue
                event = json.loads(chunk[6:])
                if event["type"] == "metadata":
                    row.update(style=event["mood"], route=event["model"])
                elif event["type"] == "content":
                    row["answer"] += event["text"]
                elif event["type"] in ("done", "error"):
                    row["status"] = event["type"]
                    if event["type"] == "error":
                        row["error"] = event["error"]
        except Exception as exc:
            row["exception"] = type(exc).__name__

        if row.get("route") == "local" and row["status"] == "done":
            row["parallel"] = ""
            try:
                prompt = gen.assemble_streaming_system_prompt(
                    None, None, None, plan["modifier"], BASE["route"], False,
                    None, None, None, None, uid, sid)
                ctx = await gen.prepare_context(prompt, context, item["message"], None, sid, BASE["route"], None)
                async for part, value in observe(BASE["route"], ctx.messages, budget, BASE["temperature"]):
                    if part == "content":
                        row["parallel"] += value
            except Exception as exc:
                row["comparison_error"] = type(exc).__name__

    remember(item, history, row["answer"])
    row["delta"] = system.count_history() - count
    row["after"] = system.get_snapshot()
    return row


async def run(directory, database, gen):
    if not gen.cluster_configured():
        raise RuntimeError("LiNeP cluster required")
    provider = gen.get_linep_provider()
    if not await provider.health():
        raise RuntimeError("LiNeP unavailable")

    from api.models.mood_state import MoodHistoryEntry, UserMoodState

    if database.engine.dialect.name != "sqlite":
        raise RuntimeError("Only temporary SQLite databases are supported")
    results = []
    batches = [list(expand(case, start)) for case in CASES for start in BASE["starts"]]
    batches.extend([item] for item in limits())
    with (directory / "turns.jsonl").open("x", encoding="utf-8") as output:
        for batch in batches:
            seen, history = set(), []
            with database.engine.begin() as conn:
                conn.exec_driver_sql("DELETE FROM chat_sessions")
                conn.exec_driver_sql("DELETE FROM chat_messages")
                for model in (MoodHistoryEntry, UserMoodState):
                    conn.execute(model.__table__.delete())
                for uid, sid in {(t["user"], t["session"]) for t in batch}:
                    conn.exec_driver_sql("INSERT INTO chat_sessions VALUES (?, ?, NULL)", (sid, uid))
            for item in batch:
                row = await run_turn(gen, provider, item, history, seen)
                result = metrics(item, row)
                results.append(result)
                print(json.dumps(row, ensure_ascii=False), file=output, flush=True)
                print(key(item), result["errors"], result["diagnostics"], flush=True)
    summarize(directory, results)
    return sum(bool(r["errors"]) for r in results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Run real cluster inference")
    parser.add_argument("--out", type=Path, help="New results directory")
    parser.add_argument("--revision", help="Commit identifier of the code being tested")
    args = parser.parse_args()
    verify_inputs()
    if not args.live:
        print(f"Offline inventory: {len(CASES)} cases, {len(list(matrix()))} turns, "
              f"{len(list(limits()))} budget checks. No inference.")
        return
    if not args.out or not args.revision:
        parser.error("--live requires --out and --revision")
    args.out.mkdir(parents=True, exist_ok=False)
    settings = {k: BASE[k] for k in ("version", "route", "temperature", "budget", "limits",
                                     "starts", "allowed_tools", "checklist_tools", "sha256_inputs")}
    settings.update(reference=BASE["commit"], revision=args.revision, utc=datetime.now(timezone.utc).isoformat())
    (args.out / "run.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        database, gen = isolate("sqlite:///" + str(Path(tmp) / "qa.db"))
        try:
            failed = asyncio.run(run(args.out, database, gen))
        finally:
            database.engine.dispose()
    print(f"{failed} technical failures. Review chat content and diagnostics separately.")
    raise SystemExit(int(bool(failed)))


if __name__ == "__main__":
    main()
