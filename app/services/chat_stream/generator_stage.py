"""
Generator & Tool Execution Stage (Issue #23)
============================================
Handles SSE streaming generation via LiNeP and Ollama-HTTP, reasoning/task/factcheck/artifact
splitters, token pacing, multi-iteration agent tool dispatch, and graceful fallback.
"""

import sys
import asyncio
import json
import logging
from datetime import datetime
from typing import Optional, AsyncGenerator, List, Dict, Any

import httpx

from core.database import SessionLocal
from core.mirko_logger import get_mirko_logger, should_log_for_user
from liara_engine.memory.mood_system import MoodSystem, checked_reply, needs_reply_check
from liara_engine.nlp.task_continuation import continuation
from services.config_service import get_config_service
from services.factcheck_splitter import FactCheckBlockExtractor, parse_factcheck_items
from services.linep_provider import get_linep_provider, linep_enabled, LinepOutputLimitError, LinepUnavailableError
from services.cluster_info import cluster_configured
from services.ollama_capabilities import model_supports_tools, get_model_num_predict
from services.task_splitter import TaskBlockExtractor, parse_task_items
from services.thinking_splitter import ThinkingSplitter
from liara_engine.actions.local_reply import local_reply
from services.tool_executor import get_tool_executor
from services.tool_parser import ToolCall, get_tool_parser
from services.toolcall_splitter import ToolCallBlockExtractor
from services.workspace_artifact_splitter import WorkspaceArtifactBlockExtractor, parse_workspace_artifact
from services.workspace_artifacts import save_artifact

from services.chat_stream.lock_guard import (
    SessionLockLostError,
    SessionLockTimeoutError,
    SessionLockUnavailableError,
    _acquire_session_lock,
    _race_with_lock_lost,
    _release_session_lock,
    _session_lock_watchdog,
    _with_lock_lost_guard,
)
from services.chat_stream.prompt_stage import (
    _build_agent_step_label,
    assemble_streaming_system_prompt,
    load_canonical_history,
)
from services.chat_stream.persistence_stage import (
    DuplicateTurn,
    persist_local_turn,
    persist_user_turn_under_lock,
    persist_assistant_turn,
)
from services.chat_persistence import persist_assistant_message
from services.chat_stream.generator_helpers import (
    _resolve_symbol,
    _append_linep_tool_call,
    _handle_workspace_artifact_blocks,
    calculate_usage_stats,
    web_search_events, _answer_error, tool_result_events,
)
from services.chat_stream.request_stage import chat_tools, ollama_payload, prepare_context

logger = logging.getLogger(__name__)
mlogger = get_mirko_logger()


async def stream_ollama_response(
    message: str,
    model: str = "llama3.2:3b",
    temperature: float = 0.7,
    context: Optional[str] = None,
    web_search_intent: Optional[str] = None,
    web_search_type: Optional[str] = None,
    web_search_data: Optional[Dict] = None,
    web_search_risk_score: Optional[int] = None,
    action_result: Optional[Dict] = None,
    memory_context: Optional[List[Dict]] = None,
    session_id: Optional[int] = None,
    user_id: int = None,
    username: Optional[str] = None,
    personality: Optional[str] = None,
    custom_instructions: Optional[str] = None,
    user_message_id: Optional[int] = None,
    memory_enabled: bool = True,
    used_tools: bool = False,
    conversation_history: Optional[List[Dict]] = None,
    session_lock=None,
    images: Optional[List[str]] = None,
    turn_id=None,
) -> AsyncGenerator[str, None]:
    """Streame Ollama-Response via Server-Sent Events."""
    use_cluster = cluster_configured()
    model = model or ("task:tool" if use_cluster else "llama3.2:3b")
    lock_watchdog_task = None
    lock_lost_event = asyncio.Event()

    def _check_lock_held():
        if lock_lost_event.is_set():
            raise SessionLockLostError("Sitzungskoordination wurde während der Anfrage unterbrochen (Lease-Verlust).")

    acquire_fn = _resolve_symbol("_acquire_session_lock", _acquire_session_lock)
    watchdog_fn = _resolve_symbol("_session_lock_watchdog", _session_lock_watchdog)
    mood_cls = _resolve_symbol("MoodSystem", MoodSystem)
    cfg_fn = _resolve_symbol("get_config_service", get_config_service)
    num_predict_fn = _resolve_symbol("get_model_num_predict", get_model_num_predict)
    httpx_mod = _resolve_symbol("httpx", httpx)

    if session_lock is None and session_id is not None:
        try:
            session_lock = await asyncio.to_thread(acquire_fn, session_id)
        except SessionLockTimeoutError:
            logger.error("Session generation lock acquisition timed out for session %s", session_id)
            yield f"data: {json.dumps({'type': 'error', 'error': 'Die vorherige Anfrage in dieser Sitzung läuft noch oder hat das Zeitlimit überschritten.'})}\n\n"
            return
        except SessionLockUnavailableError as ex:
            logger.error("Session generation lock unavailable for session %s (%s)", session_id, ex)
            yield f"data: {json.dumps({'type': 'error', 'error': 'Sitzungskoordination momentan nicht verfügbar. Bitte versuche es in Kürze erneut.'})}\n\n"
            return
        except Exception as ex:
            logger.error("Unexpected error acquiring session lock for session %s: %s", session_id, ex)
            yield f"data: {json.dumps({'type': 'error', 'error': 'Sitzungsfehler aufgetreten. Bitte versuche es erneut.'})}\n\n"
            return

    if session_lock is not None:
        lock_watchdog_task = asyncio.create_task(watchdog_fn(session_lock, lock_lost_event))

    if conversation_history is None and user_id is not None and session_id is not None:
        try:
            with SessionLocal() as db_turn:
                conversation_history = load_canonical_history(db_turn, session_id, user_id=user_id)
        except Exception:
            logger.exception("Could not load previous chat turns")
            conversation_history = []

    direct = local_reply(message, history=conversation_history)
    if direct:
        model = "local"
    mood_system = mood_cls(user_id, session_id=session_id)
    interaction_type = mood_cls.detect_interaction_type(message, history=conversation_history)
    intensity = MoodSystem.chat_intensity(message, interaction_type)
    mood_snapshot = MoodSystem.response_snapshot(mood_system.get_snapshot(), interaction_type, intensity)
    mood_modifier = mood_snapshot["modifier"]

    keyed_local = (
        direct is not None and user_id is not None and session_id is not None
        and (turn_id is not None or user_message_id is not None)
    )
    if not keyed_local and user_id is not None and session_id is not None and user_message_id is None:
        user_message_id = persist_user_turn_under_lock(
            user_id=user_id, session_id=session_id, message=message, model=model,
            mood_snapshot=mood_snapshot, memory_enabled=memory_enabled, used_tools=used_tools,
        )

    # Retransmitted requests can get a different DB message ID. Prefer
    # their stable client UUID, falling back to an existing persisted ID.
    turn_key = f"turn:{turn_id}" if turn_id else (
        f"message:{user_message_id}" if user_message_id is not None else None
    )

    full_response_text = ""
    full_thinking_text = ""
    full_tasks_items = None
    total_prompt_tokens = 0
    total_eval_tokens = 0
    persisted_attempted = False

    def record_content(part):
        nonlocal full_response_text, turn_content
        turn_content += part
        if check_reply:
            return None
        full_response_text += part
        try:
            if username and should_log_for_user(username):
                mlogger.log_sse_chunk("content", content=part)
        except Exception:
            logger.debug("Could not log content", exc_info=True)
        return f"data: {json.dumps({'type': 'content', 'text': part})}\n\n"

    def _persist_turn(interrupted: bool = False, tokens_data: Optional[Dict[str, Any]] = None) -> Optional[int]:
        return persist_assistant_turn(
            user_id=user_id,
            session_id=session_id,
            full_response_text=full_response_text,
            full_thinking_text=full_thinking_text,
            model=model,
            mood_snapshot=mood_snapshot,
            tokens=tokens_data,
            tasks=full_tasks_items,
            user_message_id=user_message_id,
            personality=personality,
            memory_enabled=memory_enabled,
            used_tools=used_tools,
            interrupted=interrupted,
        )

    try:
        metadata = {'type': 'metadata', 'model': model, 'mood': mood_snapshot["mood"]}
        if session_id:
            metadata['session_id'] = session_id
        if direct:
            _check_lock_held()
            yield f"data: {json.dumps(metadata)}\n\n"
            _check_lock_held()
            persisted_attempted = True
            if keyed_local:
                try:
                    saved_id, _ = await asyncio.to_thread(
                        persist_local_turn, mood_system, interaction_type, intensity, turn_key,
                        message, direct.text, user_message_id=user_message_id,
                        memory_enabled=memory_enabled, personality=personality,
                    )
                except DuplicateTurn:
                    yield _answer_error("duplicate_turn")
                    return
            else:
                full_response_text = direct.text
                if user_id is not None and session_id is not None:
                    saved_id = await asyncio.to_thread(_persist_turn)
                    if saved_id is None:
                        yield _answer_error("persistence")
                        return
                if user_id is not None:
                    mood_system.update_mood(interaction_type, intensity=intensity, turn_key=turn_key)
            _check_lock_held()
            yield f"data: {json.dumps({'type': 'content', 'text': direct.text})}\n\n"
            updated = user_id is not None and mood_system.last_update_applied
            yield f"data: {json.dumps({'type': 'done', 'mood_updated': updated, 'action_executed': False})}\n\n"
            if user_id is not None and session_id is not None:
                yield f"data: {json.dumps({'type': 'persisted', 'success': saved_id is not None, 'message_id': saved_id})}\n\n"
            return

        vision_context = ""
        if images and len(images) > 0:
            try:
                from services.vision_service import analyze_image_with_gemma, format_vision_context_block
                logger.info("Analyzing %d image(s) via Gemma Vision worker...", len(images))
                yield f"data: {json.dumps({'type': 'thinking', 'text': 'Analysiere Bild(er) mit Gemma Vision in der Cloud...\\n'})}\n\n"
                for img in images:
                    analysis = await asyncio.to_thread(analyze_image_with_gemma, img, message)
                    if analysis:
                        vision_context += format_vision_context_block(analysis)
            except Exception as vis_err:
                logger.error("Gemma Vision analysis error: %s", vis_err)

        supports_tools = use_cluster or await model_supports_tools(model)
        system_prompt = assemble_streaming_system_prompt(
            username=username,
            personality=personality,
            custom_instructions=custom_instructions,
            mood_modifier=mood_modifier,
            model=model,
            supports_tools=supports_tools,
            memory_context=memory_context,
            custom_context=context,
            action_result=action_result,
            web_search_data=web_search_data,
            user_id=user_id,
            session_id=session_id,
            vision_context=vision_context,
        )

        followup = continuation(message, conversation_history)
        if followup:
            system_prompt += f"\n\nFür diese Antwort gilt: {followup.instruction}"

        context_res = await prepare_context(
            system_prompt, conversation_history, message, vision_context, session_id, model, memory_context
        )
        messages = context_res.messages
        if context_res.memory_items is not None:
            memory_context = context_res.memory_items

        # Hold only standalone teasing until its short answer can be checked.
        # The browser and the database must receive the same final text.
        check_reply = not (images or action_result or web_search_data) and needs_reply_check(message, interaction_type)
        no_tools = check_reply or (followup is not None and followup.text_only)
        ollama_tools = None if no_tools else chat_tools(supports_tools, model, user_id, session_id)

        # The real, post-compaction prompt size for this turn - not the same
        # thing as summing every stored message's tokens (what
        # SessionContextBar used to do client-side), which only ever grows
        # and never reflects that compaction is actually keeping the real
        # prompt bounded. See context_res above (ContextBudgetManager).
        metadata['context_tokens'] = context_res.optimized_tokens
        metadata['context_limit'] = context_res.decision.context_limit
        yield f"data: {json.dumps(metadata)}\n\n"

        if memory_context:
            yield f"data: {json.dumps({'type': 'memory_context', 'data': memory_context})}\n\n"

        if action_result:
            yield f"data: {json.dumps({'type': 'action_result', 'result': action_result})}\n\n"
            if action_result.get('success') or action_result.get('needs_clarification'):
                confirmation_text = action_result.get('message')
                if not confirmation_text or not confirmation_text.strip():
                    yield _answer_error("empty_response")
                    return
                if user_id and session_id:
                    db_shortcut = SessionLocal()
                    try:
                        persist_assistant_message(db_shortcut, session_id, user_id, confirmation_text,
                                                  model=model, mood=mood_snapshot["mood"])
                    finally:
                        db_shortcut.close()
                if user_id is not None:
                    _check_lock_held()
                    mood_system.update_mood(interaction_type, intensity=intensity, turn_key=turn_key)
                yield f"data: {json.dumps({'type': 'content', 'text': confirmation_text})}\n\n"
                yield f"data: {json.dumps({'type': 'done', 'action_executed': bool(action_result.get('success'))})}\n\n"
                return

        for event in web_search_events(web_search_intent, web_search_type, web_search_data, web_search_risk_score):
            yield event

        MAX_AGENT_ITERATIONS = 3
        agent_tool_used = False
        agent_steps: List[Dict] = []

        db_config = SessionLocal()
        try:
            configured_max_tokens = cfg_fn(db_config).get_max_tokens()
        finally:
            db_config.close()
        num_predict = configured_max_tokens if use_cluster else await num_predict_fn(model, configured_max_tokens)

        transport = "ollama"
        if use_cluster:
            transport = "linep"
        elif linep_enabled():
            if await get_linep_provider().health():
                transport = "linep"
                logger.info("[LiNeP-Switch] Chat turn (session=%s) using LiNeP transport", session_id)
            else:
                logger.warning("[LiNeP-Switch] LINEP_ENABLED, but linep-server unreachable -> fallback to Ollama-HTTP (session=%s)", session_id)

        for iteration in range(MAX_AGENT_ITERATIONS + 1):
            _check_lock_held()
            iteration_tools = ollama_tools if iteration < MAX_AGENT_ITERATIONS else None

            if iteration_tools is None and ollama_tools:
                messages.append({
                    "role": "user",
                    "content": "Es sind keine weiteren Tool-Aufrufe mehr möglich. Bitte beantworte die ursprüngliche Frage jetzt direkt mit den bisher erhaltenen Informationen."
                })

            payload = ollama_payload(model, messages, temperature, num_predict, iteration_tools)

            thinking_splitter = ThinkingSplitter()
            task_extractor = TaskBlockExtractor()
            factcheck_extractor = FactCheckBlockExtractor()
            artifact_extractor = WorkspaceArtifactBlockExtractor()
            toolcall_extractor = ToolCallBlockExtractor() if transport == "linep" else None
            # LiNeP raises on missing COMPLETED. Ollama requires explicit done.
            completed = transport == "linep"
            turn_content = ""
            turn_tool_calls = []

            if transport == "linep":
                async for event_kind, event_payload in _with_lock_lost_guard(
                    get_linep_provider().chat_stream(
                        model, messages, num_predict, temperature, tools=iteration_tools
                    ),
                    lock_lost_event
                ):
                    _check_lock_held()
                    if event_kind == "thinking":
                        full_thinking_text += event_payload
                        yield f"data: {json.dumps({'type': 'thinking', 'text': event_payload})}\n\n"
                        continue

                    if event_kind == "tool_call":
                        if not iteration_tools:
                            raise LinepUnavailableError("Unexpected tool call without enabled tools")
                        try:
                            native_call = json.loads(event_payload)
                        except json.JSONDecodeError as error:
                            raise LinepUnavailableError("Invalid tool-call JSON") from error
                        if isinstance(native_call, dict) and native_call.get("function"):
                            turn_tool_calls.append(native_call)
                        else:
                            raise LinepUnavailableError("Invalid tool-call structure")
                        continue

                    content = event_payload
                    thinking_part, content_part = thinking_splitter.feed(content)
                    if thinking_part:
                        full_thinking_text += thinking_part
                        yield f"data: {json.dumps({'type': 'thinking', 'text': thinking_part})}\n\n"

                    if content_part:
                        content_part, completed_task_blocks = task_extractor.feed(content_part)
                        for raw_block in completed_task_blocks:
                            full_tasks_items = parse_task_items(raw_block)
                            yield f"data: {json.dumps({'type': 'tasks', 'items': full_tasks_items})}\n\n"

                    if content_part:
                        content_part, completed_factcheck_blocks = factcheck_extractor.feed(content_part)
                        for raw_block in completed_factcheck_blocks:
                            yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(raw_block)})}\n\n"

                    if content_part:
                        content_part, completed_artifact_blocks = artifact_extractor.feed(content_part)
                        async for sse_line in _handle_workspace_artifact_blocks(completed_artifact_blocks, user_id, session_id):
                            yield sse_line

                    if content_part:
                        content_part, completed_toolcall_blocks = toolcall_extractor.feed(content_part)
                        for raw_block in completed_toolcall_blocks:
                            _append_linep_tool_call(turn_tool_calls, raw_block)

                    if content_part:
                        if event := record_content(content_part):
                            yield event

                leftover_thinking, leftover_content = thinking_splitter.flush()
                if leftover_thinking:
                    full_thinking_text += leftover_thinking
                    yield f"data: {json.dumps({'type': 'thinking', 'text': leftover_thinking})}\n\n"
                if leftover_content:
                    leftover_content, leftover_task_blocks = task_extractor.feed(leftover_content)
                    for raw_block in leftover_task_blocks:
                        full_tasks_items = parse_task_items(raw_block)
                        yield f"data: {json.dumps({'type': 'tasks', 'items': full_tasks_items})}\n\n"
                    if leftover_content:
                        leftover_content, leftover_factcheck_blocks = factcheck_extractor.feed(leftover_content)
                        for raw_block in leftover_factcheck_blocks:
                            yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(raw_block)})}\n\n"
                        if leftover_content:
                            leftover_content, leftover_artifact_blocks = artifact_extractor.feed(leftover_content)
                            async for sse_line in _handle_workspace_artifact_blocks(leftover_artifact_blocks, user_id, session_id):
                                yield sse_line
                        if leftover_content:
                            leftover_content, leftover_toolcall_blocks = toolcall_extractor.feed(leftover_content)
                            for raw_block in leftover_toolcall_blocks:
                                _append_linep_tool_call(turn_tool_calls, raw_block)
                            if leftover_content:
                                if event := record_content(leftover_content):
                                    yield event

                final_task_content = task_extractor.flush()
                if final_task_content:
                    final_task_content, final_task_factcheck_blocks = factcheck_extractor.feed(final_task_content)
                    for raw_block in final_task_factcheck_blocks:
                        yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(raw_block)})}\n\n"
                    if final_task_content:
                        final_task_content, final_task_artifact_blocks = artifact_extractor.feed(final_task_content)
                        async for sse_line in _handle_workspace_artifact_blocks(final_task_artifact_blocks, user_id, session_id):
                            yield sse_line
                    if final_task_content:
                        final_task_content, final_task_toolcall_blocks = toolcall_extractor.feed(final_task_content)
                        for raw_block in final_task_toolcall_blocks:
                            _append_linep_tool_call(turn_tool_calls, raw_block)
                        if final_task_content:
                            if event := record_content(final_task_content):
                                yield event

                final_factcheck_content = factcheck_extractor.flush()
                if final_factcheck_content:
                    final_factcheck_content, final_fc_artifact_blocks = artifact_extractor.feed(final_factcheck_content)
                    async for sse_line in _handle_workspace_artifact_blocks(final_fc_artifact_blocks, user_id, session_id):
                        yield sse_line
                if final_factcheck_content:
                    final_factcheck_content, final_fc_toolcall_blocks = toolcall_extractor.feed(final_factcheck_content)
                    for raw_block in final_fc_toolcall_blocks:
                        _append_linep_tool_call(turn_tool_calls, raw_block)
                    if final_factcheck_content:
                        if event := record_content(final_factcheck_content):
                            yield event

                final_artifact_content = artifact_extractor.flush()
                if final_artifact_content:
                    final_artifact_content, final_artifact_toolcall_blocks = toolcall_extractor.feed(final_artifact_content)
                    for raw_block in final_artifact_toolcall_blocks:
                        _append_linep_tool_call(turn_tool_calls, raw_block)
                    if final_artifact_content:
                        if event := record_content(final_artifact_content):
                            yield event

                final_toolcall_content = toolcall_extractor.flush()
                if final_toolcall_content:
                    if event := record_content(final_toolcall_content):
                        yield event

                if not turn_tool_calls and iteration_tools:
                    fallback_call = get_tool_parser().extract_tool_call(turn_content)
                    if fallback_call:
                        turn_tool_calls.append({
                            "function": {"name": fallback_call.tool_name, "arguments": fallback_call.parameters}
                        })

            else:
                ollama_timeout = httpx_mod.Timeout(connect=10.0, read=280.0, write=10.0, pool=10.0)
                async with httpx_mod.AsyncClient(timeout=ollama_timeout) as client:
                    async with client.stream("POST", "http://localhost:11434/api/chat", json=payload) as response:
                        response.raise_for_status()
                        async for line in _with_lock_lost_guard(response.aiter_lines(), lock_lost_event):
                            _check_lock_held()
                            if line:
                                try:
                                    chunk = json.loads(line)
                                    if "message" in chunk:
                                        if chunk["message"].get("tool_calls"):
                                            turn_tool_calls.extend(chunk["message"]["tool_calls"])

                                        native_thinking = chunk["message"].get("thinking", "")
                                        if native_thinking:
                                            full_thinking_text += native_thinking
                                            yield f"data: {json.dumps({'type': 'thinking', 'text': native_thinking})}\n\n"

                                        content = chunk["message"].get("content", "")
                                        if content:
                                            thinking_part, content_part = thinking_splitter.feed(content)
                                            if thinking_part:
                                                full_thinking_text += thinking_part
                                                yield f"data: {json.dumps({'type': 'thinking', 'text': thinking_part})}\n\n"

                                            if content_part:
                                                content_part, completed_task_blocks = task_extractor.feed(content_part)
                                                for raw_block in completed_task_blocks:
                                                    full_tasks_items = parse_task_items(raw_block)
                                                    yield f"data: {json.dumps({'type': 'tasks', 'items': full_tasks_items})}\n\n"

                                            if content_part:
                                                content_part, completed_factcheck_blocks = factcheck_extractor.feed(content_part)
                                                for raw_block in completed_factcheck_blocks:
                                                    yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(raw_block)})}\n\n"

                                            if content_part:
                                                content_part, completed_artifact_blocks = artifact_extractor.feed(content_part)
                                                async for sse_line in _handle_workspace_artifact_blocks(completed_artifact_blocks, user_id, session_id):
                                                    yield sse_line

                                            if content_part:
                                                if event := record_content(content_part):
                                                    yield event

                                    if chunk.get("error"):
                                        yield _answer_error("provider_error")
                                        return
                                    if chunk.get("done", False):
                                        if chunk.get("done_reason") in ("length", "max_tokens"):
                                            yield _answer_error("length")
                                            return
                                        completed = True
                                        if chunk.get("prompt_eval_count"):
                                            total_prompt_tokens = chunk.get("prompt_eval_count", 0)
                                        if chunk.get("eval_count"):
                                            total_eval_tokens += chunk.get("eval_count", 0)

                                        leftover_thinking, leftover_content = thinking_splitter.flush()
                                        if leftover_thinking:
                                            full_thinking_text += leftover_thinking
                                            yield f"data: {json.dumps({'type': 'thinking', 'text': leftover_thinking})}\n\n"
                                        if leftover_content:
                                            leftover_content, leftover_task_blocks = task_extractor.feed(leftover_content)
                                            for raw_block in leftover_task_blocks:
                                                full_tasks_items = parse_task_items(raw_block)
                                                yield f"data: {json.dumps({'type': 'tasks', 'items': full_tasks_items})}\n\n"
                                            if leftover_content:
                                                leftover_content, leftover_factcheck_blocks = factcheck_extractor.feed(leftover_content)
                                                for raw_block in leftover_factcheck_blocks:
                                                    yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(raw_block)})}\n\n"
                                                if leftover_content:
                                                    leftover_content, leftover_artifact_blocks = artifact_extractor.feed(leftover_content)
                                                    async for sse_line in _handle_workspace_artifact_blocks(leftover_artifact_blocks, user_id, session_id):
                                                        yield sse_line
                                                if leftover_content:
                                                    if event := record_content(leftover_content):
                                                        yield event

                                        final_task_content = task_extractor.flush()
                                        if final_task_content:
                                            final_task_content, final_task_factcheck_blocks = factcheck_extractor.feed(final_task_content)
                                            for raw_block in final_task_factcheck_blocks:
                                                yield f"data: {json.dumps({'type': 'factcheck', 'items': parse_factcheck_items(raw_block)})}\n\n"
                                            if final_task_content:
                                                final_task_content, final_task_artifact_blocks = artifact_extractor.feed(final_task_content)
                                                async for sse_line in _handle_workspace_artifact_blocks(final_task_artifact_blocks, user_id, session_id):
                                                    yield sse_line
                                            if final_task_content:
                                                if event := record_content(final_task_content):
                                                    yield event
                                        final_factcheck_content = factcheck_extractor.flush()
                                        if final_factcheck_content:
                                            final_factcheck_content, final_fc_artifact_blocks = artifact_extractor.feed(final_factcheck_content)
                                            async for sse_line in _handle_workspace_artifact_blocks(final_fc_artifact_blocks, user_id, session_id):
                                                yield sse_line
                                        if final_factcheck_content:
                                            if event := record_content(final_factcheck_content):
                                                yield event
                                        final_artifact_content = artifact_extractor.flush()
                                        if final_artifact_content:
                                            if event := record_content(final_artifact_content):
                                                yield event
                                        break

                                except json.JSONDecodeError:
                                    continue

            if not completed:
                yield _answer_error("missing_terminal")
                return
            if no_tools and turn_tool_calls:
                yield _answer_error("empty_response")
                return
            if turn_tool_calls and iteration < MAX_AGENT_ITERATIONS:
                agent_tool_used = True
                messages.append({
                    "role": "assistant",
                    "content": turn_content,
                    "tool_calls": turn_tool_calls
                })

                tool_executor = get_tool_executor()
                for tc in turn_tool_calls:
                    _check_lock_held()
                    fn = tc.get("function", {})
                    tool_name = fn.get("name", "")
                    arguments = fn.get("arguments") or {}

                    agent_steps.append({
                        "id": f"step-{len(agent_steps)}",
                        "label": _build_agent_step_label(tool_name, arguments),
                        "status": "running"
                    })
                    yield f"data: {json.dumps({'type': 'agent_steps', 'items': agent_steps})}\n\n"

                    tool_call = ToolCall(tool_name=tool_name, parameters=arguments, raw_text="", confidence=1.0)
                    try:
                        tool_result = await _race_with_lock_lost(
                            tool_executor.execute(tool_call, user_id or 0, session_id=session_id,
                                                  user_message=message),
                            lock_lost_event
                        )
                    except SessionLockLostError:
                        raise
                    except Exception as e:
                        logger.error(f"Agent tool execution failed: {tool_name}: {e}")
                        tool_result = {"success": False, "error": str(e)}

                    _check_lock_held()

                    agent_steps[-1]["status"] = "done" if tool_result.get("success") else "error"
                    yield f"data: {json.dumps({'type': 'agent_steps', 'items': agent_steps})}\n\n"

                    for event in tool_result_events(tool_name, tool_result, session_id):
                        yield event
                    inner_result = tool_result.get("result") or {}
                    if tool_result.get("success") and inner_result.get("type") == "tasks":
                        full_tasks_items = inner_result.get("items", [])
                        yield f"data: {json.dumps({'type': 'tasks', 'items': full_tasks_items})}\n\n"

                    tool_message = {"role": "tool", "content": json.dumps(tool_result)}
                    if tc.get("id"):
                        tool_message["tool_call_id"] = tc["id"]
                    messages.append(tool_message)

                continue

            # Authenticated chat expects a visible final answer. Tool success
            # and text emitted before a tool call do not satisfy that contract.
            if turn_tool_calls or not turn_content.strip():
                yield _answer_error("empty_response")
                return
            break

        if check_reply:
            full_response_text = checked_reply(interaction_type, turn_content)
            yield f"data: {json.dumps({'type': 'content', 'text': full_response_text})}\n\n"

        mood_updated = False
        if user_id is not None:
            _check_lock_held()
            mood_system.update_mood(interaction_type, intensity=intensity, turn_key=turn_key)
            mood_updated = mood_system.last_update_applied
        try:
            if username and should_log_for_user(username):
                mlogger.log_sse_chunk("done", metadata={"mood_updated": mood_updated})
        except Exception:
            logger.debug("Could not log completion", exc_info=True)

        usage_info = calculate_usage_stats(
            prompt_tokens=total_prompt_tokens,
            eval_tokens=total_eval_tokens,
            thinking_text=full_thinking_text,
            response_text=full_response_text,
            messages=messages
        )
        yield f"data: {json.dumps({'type': 'usage', 'usage': usage_info, 'tokens_in': usage_info['in'], 'tokens_think': usage_info['think'], 'tokens_out': usage_info['out'], 'tokens_total': usage_info['total']})}\n\n"

        if user_id is not None and session_id is not None and full_response_text:
            _check_lock_held()
            persisted_attempted = True
            yield f"data: {json.dumps({'type': 'done', 'mood_updated': mood_updated, 'usage': usage_info})}\n\n"

            persisted_message_id = None
            try:
                persisted_message_id = await asyncio.to_thread(_persist_turn, False, usage_info)
            except Exception as e:
                logger.error(f"Assistant message persistence task failed: {e}")
            yield f"data: {json.dumps({'type': 'persisted', 'success': persisted_message_id is not None, 'message_id': persisted_message_id})}\n\n"
        else:
            yield f"data: {json.dumps({'type': 'done', 'mood_updated': mood_updated, 'usage': usage_info})}\n\n"

    except SessionLockLostError as e:
        logger.error("Turn aborted due to lock lease loss (session=%s): %s", session_id, e)
        persisted_attempted = True
        yield f"data: {json.dumps({'type': 'error', 'error': 'Sitzungskoordination wurde während der Anfrage unterbrochen.'})}\n\n"

    except httpx_mod.TimeoutException:
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'timeout', 'message': 'Ollama antwortet nicht (Timeout nach 280s)', 'timestamp': datetime.now().isoformat(), 'recoverable': True, 'suggestion': 'Versuche es mit einem schnelleren Modell'}})}\n\n"

    except httpx_mod.ConnectError:
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'connection_error', 'message': 'Kann nicht mit Ollama verbinden', 'timestamp': datetime.now().isoformat(), 'recoverable': True, 'suggestion': 'Prüfe ob Ollama läuft: systemctl status ollama'}})}\n\n"

    except LinepOutputLimitError:
        yield _answer_error("length")
    except LinepUnavailableError as e:
        logger.error(f"LiNeP transport failed mid-stream: {e}")
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'linep_error', 'message': 'Die KI-Anfrage konnte über LiNeP nicht abgeschlossen werden.', 'timestamp': datetime.now().isoformat(), 'recoverable': True, 'suggestion': 'Bitte erneut versuchen.'}})}\n\n"

    except httpx_mod.HTTPStatusError as e:
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'http_error', 'message': f'Ollama HTTP Error: {e.response.status_code}', 'timestamp': datetime.now().isoformat(), 'recoverable': False, 'suggestion': 'Model existiert möglicherweise nicht.'}})}\n\n"

    except Exception as e:
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'unknown_error', 'message': f'Unbekannter Fehler: {str(e)}', 'timestamp': datetime.now().isoformat(), 'recoverable': False, 'suggestion': 'Kontaktiere System-Admin'}})}\n\n"

    finally:
        if not lock_lost_event.is_set() and not persisted_attempted and full_response_text.strip() and user_id is not None and session_id is not None:
            try:
                await asyncio.to_thread(_persist_turn, True)
            except Exception as e:
                logger.error(f"Interrupted-turn persistence failed: {e}")

        if lock_watchdog_task is not None:
            lock_watchdog_task.cancel()
            try:
                await asyncio.gather(lock_watchdog_task, return_exceptions=True)
            except Exception:
                pass

        if not lock_lost_event.is_set():
            _release_session_lock(session_lock)
