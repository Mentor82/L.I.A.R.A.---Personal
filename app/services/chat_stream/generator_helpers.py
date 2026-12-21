"""
Generator Helpers - LiNeP & Artifact Parsing Helpers
====================================================
Extracted helper functions for generator stage.
"""

import sys
import json
import asyncio
from typing import List, Dict, Optional

from services.prompt_builder import _format_tool_result_for_llm, _get_tool_aware_system_prompt
from services.tool_parser import get_tool_parser
from services.workspace_artifact_splitter import parse_workspace_artifact
from services.workspace_artifacts import save_artifact


_CHECKLIST_VISIBLE = (
    "Die Checkliste ist bereits im Chat sichtbar. Wiederhole sie weder als Text oder Tabelle "
    "noch als unveränderten Tool-Aufruf. Antworte in zwei bis vier kurzen Sätzen mit dem "
    "wichtigsten nächsten Schritt und bei Bedarf einer gezielten Rückfrage. "
    "Nur bei ausdrücklich gewünschter Ausarbeitung gehe weiter ins Detail."
)


def note_visible_checklist(messages: List[Dict]) -> None:
    """Guide the next generation once, preserving tool results and message roles."""
    for index, message in enumerate(messages):
        if message.get("role") == "system":
            content = message.get("content") or ""
            if not content.endswith(_CHECKLIST_VISIBLE):
                messages[index] = {**message, "content": content + "\n\n" + _CHECKLIST_VISIBLE}
            return


def _resolve_symbol(name: str, fallback):
    mod = sys.modules.get("api.routers.chat_streaming")
    if mod and hasattr(mod, name):
        return getattr(mod, name)
    return fallback


def _flatten_messages_for_linep(messages: List[Dict], include_tools: bool) -> str:
    """Turns the OpenAI-style messages list into a single prompt string for LiNeP."""
    parts = []
    for msg in messages:
        role = msg.get("role")
        content = msg.get("content") or ""
        if role == "system":
            if include_tools:
                content = f"{content}\n\n{_get_tool_aware_system_prompt()}"
            parts.append(content)
        elif role == "tool":
            try:
                tool_result = json.loads(content)
            except (json.JSONDecodeError, TypeError):
                tool_result = {"result": content}
            parts.append(f"Tool-Ergebnis:\n{_format_tool_result_for_llm(tool_result)}")
        elif role == "assistant":
            if content:
                parts.append(f"Assistant: {content}")
        else:
            parts.append(f"User: {content}")
    parts.append("Assistant:")
    return "\n\n".join(parts)


def _append_linep_tool_call(turn_tool_calls: List[Dict], raw_block: str) -> None:
    """Parses a completed <tool_call> block from LiNeP."""
    parsed = get_tool_parser().extract_tool_call(f"<tool_call>{raw_block}</tool_call>")
    if parsed:
        turn_tool_calls.append({"function": {"name": parsed.tool_name, "arguments": parsed.parameters}})


async def _handle_workspace_artifact_blocks(raw_blocks: List[str], user_id: Optional[int], session_id: Optional[int]):
    """Saves each completed <workspace_artifact> block and yields its SSE line."""
    for raw_block in raw_blocks:
        title, content = parse_workspace_artifact(raw_block)
        filename = None
        if user_id is not None and session_id is not None:
            filename = await asyncio.to_thread(save_artifact, user_id, session_id, title, content, "Plan")
        payload = {"type": "workspace_artifact", "title": title, "filename": filename}
        if filename is None:
            payload["content"] = content
        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def calculate_usage_stats(
    prompt_tokens: int,
    eval_tokens: int,
    thinking_text: str,
    response_text: str,
    messages: Optional[List[Dict]] = None
) -> Dict[str, int]:
    """Calculates structured token statistics for input, thinking, output, and total."""
    if prompt_tokens <= 0 and messages:
        prompt_chars = sum(len(str(m.get("content", ""))) for m in messages if isinstance(m, dict))
        prompt_tokens = max(1, round(prompt_chars / 3.8))

    think_len = len(thinking_text) if thinking_text else 0
    resp_len = len(response_text) if response_text else 0
    total_gen_chars = think_len + resp_len

    if eval_tokens <= 0 and total_gen_chars > 0:
        eval_tokens = max(1, round(total_gen_chars / 3.8))

    if think_len > 0 and total_gen_chars > 0 and eval_tokens > 0:
        tokens_think = round(eval_tokens * (think_len / total_gen_chars))
        tokens_out = max(0, eval_tokens - tokens_think)
    else:
        tokens_think = 0
        tokens_out = max(0, eval_tokens)

    tokens_in = max(0, prompt_tokens)
    tokens_total = tokens_in + tokens_think + tokens_out

    return {
        "in": tokens_in,
        "think": tokens_think,
        "out": tokens_out,
        "total": tokens_total
    }


def web_search_events(web_search_intent, web_search_type, web_search_data, web_search_risk_score):
    """Emit the search intent followed by sources or non-web results."""
    if web_search_intent:
        yield f"data: {json.dumps({'type': 'web_search', 'intent': web_search_intent, 'search_type': web_search_type})}\n\n"
        if web_search_type == 'web' and web_search_data:
            web_source_items = [
                {
                    "id": f"source-{i}",
                    "title": s.get("title", ""),
                    "url": s.get("url", ""),
                    "domain": s.get("domain", ""),
                    "published_at": s.get("published_at"),
                    "dated": s.get("dated", False)
                }
                for i, s in enumerate(web_search_data.get("sources", []))
            ]
            yield f"data: {json.dumps({'type': 'web_sources', 'items': web_source_items})}\n\n"
        elif web_search_data:
            yield f"data: {json.dumps({'type': 'web_results', 'results': web_search_data, 'search_type': web_search_type, 'risk_score': web_search_risk_score or 0})}\n\n"


OUTPUT_LIMIT_MESSAGE = (
    "Die Antwort wurde am Ausgabelimit abgeschnitten. Bitte prüfe bereits ausgeführte Aktionen "
    "und frage bei Bedarf nach einer kurzen Fortsetzung."
)


def _answer_error(reason):
    messages = {
        "duplicate_turn": "Diese Nachricht wurde bereits beantwortet. Bitte lade den Chat neu.",
        "persistence": "Die Antwort konnte nicht gespeichert werden.",
        "empty_response": "Keine abschließende Antwort erhalten. Bereits ausgeführte Aktionen bitte prüfen.",
        "length": OUTPUT_LIMIT_MESSAGE,
        "missing_terminal": "Der Abschluss der Antwort konnte nicht bestätigt werden.",
        "provider_error": "Der Modelldienst hat einen Fehler gemeldet.",
    }
    error = {"error_type": reason, "message": messages[reason]}
    return "data: " + json.dumps({"type": "error", "error": error}) + "\n\n"


def tool_result_events(tool_name, tool_result, session_id):
    inner_result = tool_result.get("result") or {}
    if tool_result.get("success") and inner_result.get("type") == "web":
        web_source_items = [
            {
                "id": f"source-{i}",
                "title": s.get("title", ""),
                "url": s.get("url", ""),
                "domain": s.get("domain", ""),
                "published_at": s.get("published_at"),
                "dated": s.get("dated", False)
            }
            for i, s in enumerate(inner_result.get("sources", []))
        ]
        yield f"data: {json.dumps({'type': 'web_sources', 'items': web_source_items})}\n\n"

    if tool_result.get("success") and inner_result.get("type") == "images":
        image_result_items = [
            {
                "id": f"image-{i}",
                "url": img.get("img_src", ""),
                "thumbnail": img.get("thumbnail_src") or img.get("img_src", ""),
                "title": img.get("title", ""),
                "sourceUrl": img.get("source_url", ""),
                "domain": img.get("domain", "")
            }
            for i, img in enumerate(inner_result.get("images", []))
        ]
        yield f"data: {json.dumps({'type': 'image_results', 'items': image_result_items})}\n\n"

    if tool_name == "workspace_propose_change" and tool_result.get("success") and inner_result.get("proposed"):
        yield f"data: {json.dumps({'type': 'workspace_proposal', 'proposal_id': inner_result.get('proposal_id'), 'filename': inner_result.get('filename'), 'action': inner_result.get('action'), 'session_id': session_id})}\n\n"

    if tool_name == "workspace_propose_dependency_change" and tool_result.get("success") and inner_result.get("proposed"):
        yield f"data: {json.dumps({'type': 'workspace_proposal', 'proposal_id': inner_result.get('proposal_id'), 'filename': inner_result.get('package'), 'action': inner_result.get('action'), 'session_id': session_id})}\n\n"
