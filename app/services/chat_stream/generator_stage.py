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
from liara_engine.memory.mood_system import MoodSystem
from liara_engine.nlp.reply_review import reply_review
from liara_engine.nlp.task_continuation import continuation
from services.config_service import get_config_service
from services.linep_provider import get_linep_provider, linep_enabled, LinepOutputLimitError, LinepUnavailableError
from services.cluster_info import cluster_configured
from services.ollama_capabilities import model_supports_tools, get_model_num_predict
from liara_engine.actions.local_reply import local_reply
from services.tool_executor import get_tool_executor
from services.meeting_clarification import meeting_reply
from services.tool_parser import ToolCall
from services.tool_run import PLAN, ToolRun
from services.chat_reads import SUMMARY, model_result, read_plan
from services.recall_shadow import observe as observe_recall
from services.clef_chat_shadow import observe_chat
from services.tool_dispatch import InvalidToolCall, ToolDispatch

from services.chat_stream.lock_guard import (
    SessionLockLostError,
    SessionLockTimeoutError,
    SessionLockUnavailableError,
    _acquire_session_lock,
    acquire_stream_lock,
    _race_with_lock_lost,
    _release_session_lock,
    _session_lock_watchdog,
    _with_lock_lost_guard,
)
from services.chat_stream.prompt_stage import (
    _build_agent_step_label,
    assemble_streaming_system_prompt,
    load_canonical_history,
    matches_latest_reply,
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
    calculate_usage_stats, note_visible_checklist,
    web_search_events, _answer_error, tool_result_events,
)
from services.chat_stream.response_blocks import ResponseBlocks, ResponseState
from services.chat_stream.round_text import RoundText, requested_progress
from services.answer_quality import AnswerQuality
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
    reply_to_id=None,
    partial_reply=None,
    reply_prompt_id=None,
    shadow_concept_calls=None,
    shadow_plain_chat=False,
    meeting_clock=False,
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
            session_lock = await acquire_stream_lock(acquire_fn, session_id)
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

    current = None
    if reply_to_id is not None or partial_reply is not None or reply_prompt_id is not None:
        try:
            with SessionLocal() as db_turn:
                current = matches_latest_reply(
                    db_turn, session_id, user_id, reply_to_id, partial_reply, reply_prompt_id
                )
        except Exception:
            logger.exception("Could not verify previous reply")
            current = False
        if not current:
            _release_session_lock(session_lock)
            detail = "Die Antwort ist nicht mehr aktuell oder noch nicht gespeichert. Bitte lade den Chat neu."
            yield f"data: {json.dumps({'type': 'error', 'error': detail})}\n\n"
            return

    if session_lock is not None:
        lock_watchdog_task = asyncio.create_task(watchdog_fn(session_lock, lock_lost_event))

    shadow_history = conversation_history
    if conversation_history is None and user_id is not None and session_id is not None:
        try:
            with SessionLocal() as db_turn:
                conversation_history = load_canonical_history(db_turn, session_id, user_id=user_id)
                # Keep the actual tail for shadow binding before trimming unanswered prompts.
                shadow_history = conversation_history[-2:]
                # Do not replay a stopped turn as a new task.
                while conversation_history and conversation_history[-1]["role"] == "user":
                    conversation_history.pop()
        except Exception:
            logger.exception("Could not load previous chat turns")
            conversation_history = []

    direct = local_reply(message, history=conversation_history)
    if shadow_concept_calls is not None:
        observe_chat(message, history=shadow_history, memory_enabled=memory_enabled,
                     session_verified=bool(user_id and session_id), plain=shadow_plain_chat and not direct)
        observe_recall(message, history=shadow_history,
                       local=bool(direct or meeting_clock), memory_enabled=memory_enabled,
                       session_verified=bool(user_id and session_id), stream_calls=shadow_concept_calls)
    if direct:
        model = "local"
    mood_system = mood_cls(user_id, session_id=session_id)
    interaction_type = mood_cls.detect_interaction_type(message, history=conversation_history)
    intensity = MoodSystem.chat_intensity(message, interaction_type)
    mood_snapshot = MoodSystem.response_snapshot(mood_system.get_snapshot(), interaction_type, intensity)
    mood_modifier = mood_snapshot["modifier"]

    keyed_local = (
        (direct is not None or meeting_clock) and user_id is not None and session_id is not None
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
    response_state = ResponseState()
    quality = AnswerQuality(message)
    progress = requested_progress(message)
    round_text = None
    total_prompt_tokens = 0
    total_eval_tokens = 0
    persisted_attempted = False

    def record_content(part):
        delta = round_text.feed(part, response_state.tasks)
        if not review and delta:
            return publish(delta)

    def publish(part):
        nonlocal full_response_text
        if not part:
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
            full_thinking_text=response_state.thinking,
            model=model,
            mood_snapshot=mood_snapshot,
            tokens=tokens_data,
            tasks=response_state.tasks,
            user_message_id=user_message_id,
            personality=personality,
            memory_enabled=memory_enabled,
            used_tools=used_tools,
            interrupted=interrupted,
        )

    try:
        if meeting_clock:
            _check_lock_held()
            direct, model = await asyncio.to_thread(meeting_reply, message, user_id, custom_instructions, model)
        metadata = {'type': 'metadata', 'model': model, 'mood': mood_snapshot["mood"]}
        if current and reply_to_id is None:
            metadata['resumed_reply'] = {
                'id': current.id, 'content': current.content, 'prompt_id': reply_prompt_id,
            }
        if user_message_id:
            metadata['user_message_id'] = user_message_id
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
                        message, direct.text, model=model, user_message_id=user_message_id,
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
            clock_message=message,
            memory_enabled=memory_enabled,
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

        if supports_tools:
            system_prompt += "\n\n" + PLAN
        followup = continuation(message, conversation_history)
        if followup:
            system_prompt += f"\n\nFür diese Antwort gilt: {followup.instruction}"
        review = None if images or action_result or web_search_data else reply_review(
            message, interaction_type, followup, memory_enabled=memory_enabled, history=conversation_history,
        )
        if review and review.instruction:
            system_prompt += f"\n\n{review.instruction}"

        context_res = await prepare_context(
            system_prompt, conversation_history, message, vision_context, session_id, model, memory_context
        )
        messages = context_res.messages
        if context_res.memory_items is not None:
            memory_context = context_res.memory_items

        no_tools = review is not None or (followup is not None and followup.text_only)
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

        dispatch = ToolDispatch()
        planned = read_plan(message, images) if user_id and ollama_tools and not action_result and not web_search_data else []
        available = {schema["function"]["name"] for schema in ollama_tools or []}
        if not all(c["function"]["name"] in available for c in planned):
            planned = []
        normal_rounds = 3
        run = ToolRun(request=message)
        max_rounds = normal_rounds + max(0, len(run.named_reads) - 1)
        offered = ollama_tools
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

        for iteration in range(max_rounds + 1):
            _check_lock_held()
            # Extra rounds may only complete explicitly named, still missing reads.
            if iteration >= normal_rounds:
                offered = run.remaining_reads(offered)
            iteration_tools = offered if iteration < max_rounds else None

            if iteration_tools is None and ollama_tools:
                messages.append({
                    "role": "user",
                    "content": SUMMARY if planned else "Es sind keine weiteren Tool-Aufrufe mehr möglich. Bitte beantworte die ursprüngliche Frage jetzt direkt mit den bisher erhaltenen Informationen. Kennzeichne fehlende Abfragen als ungeprüft, nicht als leere Listen."
                })

            payload = ollama_payload(model, messages, temperature, num_predict, iteration_tools)

            # LiNeP raises on missing COMPLETED. Ollama requires explicit done.
            completed = transport == "linep"
            round_text = RoundText(full_response_text, quality, progress)
            turn_tool_calls = []
            blocks = ResponseBlocks(
                response_state, record_content, user_id, None if no_tools else session_id,
                linep_calls=turn_tool_calls if transport == "linep" and iteration_tools else None,
            )

            if planned and iteration == 0:
                # The application planned these reads. Validate and execute them through
                # the same dispatch, lock and progress path as a native model batch.
                turn_tool_calls = planned
                completed = True
                used_tools = True
            elif transport == "linep":
                async for event_kind, event_payload in _with_lock_lost_guard(
                    get_linep_provider().chat_stream(
                        model, messages, num_predict, temperature, tools=iteration_tools
                    ),
                    lock_lost_event
                ):
                    _check_lock_held()
                    if event_kind == "thinking":
                        yield response_state.record_thinking(event_payload)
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

                    async for event in blocks.feed(event_payload):
                        yield event

                async for event in blocks.flush():
                    yield event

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
                                            yield response_state.record_thinking(native_thinking)

                                        content = chunk["message"].get("content", "")
                                        if content:
                                            async for event in blocks.feed(content):
                                                yield event

                                    if chunk.get("error"):
                                        yield _answer_error("provider_error")
                                        return
                                    if chunk.get("done", False):
                                        if chunk.get("done_reason") in ("length", "max_tokens"):
                                            raise LinepOutputLimitError("Ollama output limit")
                                        completed = True
                                        if chunk.get("prompt_eval_count"):
                                            total_prompt_tokens = chunk.get("prompt_eval_count", 0)
                                        if chunk.get("eval_count"):
                                            total_eval_tokens += chunk.get("eval_count", 0)

                                        async for event in blocks.flush():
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
            turn_tool_calls = dispatch.prepare(turn_tool_calls, iteration_tools)
            if turn_tool_calls and iteration_tools:
                previous_count = run.executions
                messages.append({
                    "role": "assistant",
                    "content": round_text.raw,
                    "tool_calls": turn_tool_calls
                })

                # Send the requested preface before "running" and execution.
                # Preserve the provider's raw content in the tool history above.
                if iteration == 0:
                    first_tool = turn_tool_calls[0]["function"]["name"]
                    if event := publish(round_text.before_tool(first_tool)):
                        yield event
                tool_executor = get_tool_executor()
                async def invoke(name, args):
                    call = ToolCall(tool_name=name, parameters=args, raw_text="", confidence=1.0)
                    return await tool_executor.execute(
                        call, user_id or 0, session_id=session_id,
                        user_message=message, custom_instructions=custom_instructions,
                    )

                for group in run.groups(turn_tool_calls):
                    _check_lock_held()
                    for op in group:
                        label = _build_agent_step_label(op.name, op.args)
                        if op.reused:
                            label += " (vorhandenes Ergebnis)"
                        elif op.skipped:
                            label += " (Wiederholung gestoppt)"
                        agent_steps.append({
                            "id": f"step-{len(agent_steps)}", "label": label,
                            "status": ("done" if op.reused else "error") if op.skipped else "running",
                        })
                    if any(not op.skipped for op in group):
                        yield f"data: {json.dumps({'type': 'agent_steps', 'items': agent_steps})}\n\n"
                        _check_lock_held()
                        await _race_with_lock_lost(run.execute(group, invoke), lock_lost_event)
                        _check_lock_held()
                    for item, op in zip(agent_steps[-len(group):], group):
                        item["status"] = "error" if op.failed else "done"
                    yield f"data: {json.dumps({'type': 'agent_steps', 'items': agent_steps})}\n\n"

                    for op in group:
                        tc, tool_name, tool_result = op.call, op.name, op.result
                        for event in tool_result_events(tool_name, tool_result, session_id):
                            yield event
                        inner_result = tool_result.get("result") or {}
                        quality.observe(tool_name, tool_result)
                        if tool_result.get("success") and inner_result.get("type") == "tasks":
                            if event := response_state.update_tasks(inner_result.get("items", [])):
                                yield event
                            if response_state.tasks:
                                note_visible_checklist(messages)

                        data = model_result(op, message) if planned else tool_result
                        tool_message = {"role": "tool", "content": json.dumps(data)}
                        if tc.get("id"):
                            tool_message["tool_call_id"] = tc["id"]
                        messages.append(tool_message)

                if planned:
                    offered = None
                elif run.executions == previous_count:
                    offered = run.remaining_reads(iteration_tools)
                if event := publish(round_text.finish(response_state.tasks, terminal=False)):
                    yield event
                continue

            # Authenticated chat expects a visible final answer. Tool success
            # and text emitted before a tool call do not satisfy that contract.
            if not turn_tool_calls and not round_text.raw.strip() and iteration + 1 < max_rounds:
                pending = run.recover_empty(iteration_tools, messages)
                if pending:
                    offered = pending
                    continue
            if turn_tool_calls or not round_text.raw.strip():
                yield _answer_error("empty_response")
                return
            break

        final = review.check(round_text.raw) if review else round_text.finish(response_state.tasks)
        if response_state.tasks and not (full_response_text + final).strip():
            final = "Die Checkliste ist im Chat verfügbar."
        if event := publish(final):
            yield event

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
            thinking_text=response_state.thinking,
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

    except InvalidToolCall as error:
        logger.warning("Tool dispatch rejected: %s", error)
        yield _answer_error("invalid_tool_call")

    except LinepOutputLimitError:
        # Keep visible text awaiting format checks, never unfinished control blocks.
        if round_text and not review:
            async for event in blocks.flush(interrupted=True):
                yield event
            if event := publish(round_text.finish(response_state.tasks, terminal=False)):
                yield event
        yield _answer_error("length")
    except LinepUnavailableError as e:
        logger.error(f"LiNeP transport failed mid-stream: {e}")
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'linep_error', 'message': 'Die KI-Anfrage konnte über LiNeP nicht abgeschlossen werden.', 'timestamp': datetime.now().isoformat(), 'recoverable': True, 'suggestion': 'Bitte erneut versuchen.'}})}\n\n"

    except httpx_mod.HTTPStatusError as e:
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'http_error', 'message': f'Ollama HTTP Error: {e.response.status_code}', 'timestamp': datetime.now().isoformat(), 'recoverable': False, 'suggestion': 'Model existiert möglicherweise nicht.'}})}\n\n"

    except Exception as e:
        yield f"data: {json.dumps({'type': 'error', 'error': {'error_type': 'unknown_error', 'message': f'Unbekannter Fehler: {str(e)}', 'timestamp': datetime.now().isoformat(), 'recoverable': False, 'suggestion': 'Kontaktiere System-Admin'}})}\n\n"

    finally:
        def finish_lock():
            if lock_watchdog_task is not None:
                lock_watchdog_task.cancel()
            if not lock_lost_event.is_set():
                _release_session_lock(session_lock)

        if not lock_lost_event.is_set() and not persisted_attempted and full_response_text.strip() and user_id is not None and session_id is not None:
            # Even a repeated disconnect cancellation must let the DB write
            # finish before the next request can read this turn.
            saving = asyncio.create_task(asyncio.to_thread(_persist_turn, True))

            def after_save(task):
                finish_lock()
                if not task.cancelled() and task.exception() is not None:
                    logger.error("Interrupted-turn persistence failed: %s", task.exception())

            saving.add_done_callback(after_save)
            await asyncio.shield(asyncio.gather(saving, return_exceptions=True))
        else:
            finish_lock()
        if lock_watchdog_task is not None:
            await asyncio.gather(lock_watchdog_task, return_exceptions=True)
