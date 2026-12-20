"""Prepare chat context, tool exposure and Ollama requests before streaming."""

import asyncio
import logging
from typing import Dict, List

from services.chat_stream.persistence_stage import (
    load_structured_session_state,
    persist_structured_session_state,
)
from services.context import ContextBudgetManager
from services.tool_registry import get_tool_registry

logger = logging.getLogger(__name__)


async def _run_background_context_compaction(
    session_id: int, turns: List[Dict], base_state, model: str
) -> None:
    """
    Holt sich per echtem LLM-Aufruf (StructuredCompactor.compact_via_llm)
    eine bessere Verdichtung derselben Turns, die gerade schon per Heuristik
    persistiert wurden, und schreibt sie nach. Läuft komplett im Hintergrund -
    blockiert nie eine Chat-Antwort. Lädt den State direkt vor dem Schreiben
    nochmal frisch, statt den übergebenen base_state blind zu überschreiben,
    damit ein inzwischen schon gelandeter Heuristik-Write (oder ein paralleler
    Compaction-Lauf) nicht verloren geht - merge() entfernt ohnehin nie etwas.
    """
    if not turns:
        return
    try:
        from services.context.structured_compactor import StructuredCompactor

        latest = await asyncio.to_thread(load_structured_session_state, session_id)
        merge_base = latest or base_state
        enriched = await StructuredCompactor.compact_via_llm(turns, merge_base)
        await asyncio.to_thread(persist_structured_session_state, session_id, enriched)
    except Exception as e:
        logger.error(f"Background context compaction failed for session {session_id}: {e}")


async def prepare_context(
    system_prompt, conversation_history, message, vision_context, session_id, model, memory_context
):
    user_turn_content = message
    if vision_context:
        user_turn_content = f"{vision_context}\n\nAktuelle Frage zum Bild: {message}" if message else vision_context

    messages = [
        {"role": "system", "content": system_prompt},
        *(conversation_history or []),
        {"role": "user", "content": user_turn_content}
    ]

    # Dynamisches 4-Schichten Context-Budgeting & Rolling Compaction
    persisted_state = None
    if session_id is not None:
        persisted_state = await asyncio.to_thread(load_structured_session_state, session_id)

    context_res = ContextBudgetManager.process_turn_context(
        messages=messages,
        model_name=model,
        session_state=persisted_state,
        memory_items=memory_context
    )
    # Ein neuer Kompaktierungs-Schub ist passiert, wenn last_compacted_turn_index
    # gegenüber dem geladenen Stand gewachsen ist. Sofort den (billigen)
    # Heuristik-Stand persistieren, damit last_compacted_turn_index in jedem
    # Fall vorrückt - unabhängig davon, ob der Hintergrund-LLM-Abgleich klappt.
    # Beides läuft als Fire-and-Forget-Task, blockiert diese Antwort nicht.
    prior_index = persisted_state.last_compacted_turn_index if persisted_state else 0
    if session_id is not None and context_res.session_state.last_compacted_turn_index > prior_index:
        asyncio.create_task(
            asyncio.to_thread(persist_structured_session_state, session_id, context_res.session_state)
        )
        asyncio.create_task(
            _run_background_context_compaction(
                session_id, context_res.newly_compacted_turns, context_res.session_state, model
            )
        )

    return context_res


def chat_tools(supports_tools, model, user_id, session_id):
    ollama_tools = None
    if supports_tools:
        # web_search/workspace_propose_change are hidden here (not
        # unregistered - other callers like the Agent Hub profiles still see
        # them where relevant) so the model reaches for delegate_research/
        # delegate_code_task instead: a single-shot tool call for "search
        # the web" or "write this file" doesn't get the multi-step
        # analyze-then-act loop those tasks usually need, and prompt-level
        # steering alone proved unreliable earlier this session (native tool
        # exposure is the one lever that actually holds).
        from services.tool_registry import CHAT_DELEGATION_EXCLUDED_TOOLS
        ollama_tools = get_tool_registry().get_tools_for_ollama(
            exclude=CHAT_DELEGATION_EXCLUDED_TOOLS
        )
        logger.info("Native tools enabled for model '%s' (%d tools, user_id=%s, session_id=%s)", model, len(ollama_tools), user_id, session_id)
    return ollama_tools


def ollama_payload(model, messages, temperature, num_predict, iteration_tools):
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {
            "temperature": temperature,
            "num_predict": num_predict,
            "repeat_penalty": 1.1
        }
    }
    if iteration_tools:
        payload["tools"] = iteration_tools
    return payload
