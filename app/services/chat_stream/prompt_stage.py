"""
Prompt & Context Assembly Stage (Issue #23)
===========================================
Handles temporal context, personality, instructions, web search intents,
location injection, workspace manifest, and canonical turn history loading.
"""

import json
import logging
import re
from typing import Optional, Dict, List, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import text

from services.location_service import get_location_service
from services.web_search_service import get_web_search_service
from services.web_safety import get_risk_analyzer
from services.tool_executor import get_tool_executor
from services.clock_request import temporal_prompt
from services.prompt_builder import (
    build_personality_and_instructions_block,
    build_diagram_instructions,
    build_safety_dimensioning_instructions,
    build_no_fabrication_instructions,
    build_multipart_instructions,
    build_request_scope_instructions,
    build_memory_contract_instructions,
    build_task_list_instructions,
    build_factcheck_instructions,
    build_consent_required_instructions,
    build_workspace_artifact_instructions,
    build_agent_roster_instructions,
    _get_tool_aware_system_prompt,
)
from services.session_workspace import (
    build_workspace_manifest,
    get_context_selected_files,
    read_session_file,
)

logger = logging.getLogger(__name__)

SEARCH_INTENTS = ['SEARCH_WEATHER', 'SEARCH_WIKI', 'SEARCH_NEWS', 'SEARCH_WEB']
HISTORY_TURNS_LIMIT = 20


def get_location_context(db: Session, user_id: int) -> Optional[str]:
    """Retrieves user location from DB if consent was given."""
    try:
        location_service = get_location_service()
        location = location_service.get_user_location(db, user_id)
        if location and location.get('consent_given'):
            return f"\n\nUser-Standort: {location.get('city')}, {location.get('region')}, {location.get('country')} (Zeitzone: {location.get('timezone')})"
        return None
    except Exception:
        return None


async def perform_web_search(
    query: str,
    intent: str,
    user_id: Optional[int] = None,
    db: Optional[Session] = None
) -> Tuple[Optional[str], Optional[Dict], Optional[str], Optional[int]]:
    """Performs web search based on detected intent with safety verification."""
    try:
        logger.info(f"Web search triggered: intent={intent}, query={query}")
        web_search = get_web_search_service()
        risk_analyzer = get_risk_analyzer()
        risk_score = 0

        if intent == 'SEARCH_WEATHER':
            risk_score = 5
            location = ""
            prep_match = re.search(
                r'\b(?:in|für|von|bei|nach)\s+([A-ZÄÖÜ][\wÀ-ÿ\'-]*(?:\s+[A-ZÄÖÜ][\wÀ-ÿ\'-]*)*)',
                query
            )
            if prep_match:
                location = prep_match.group(1).rstrip('?!., ')
            else:
                non_location_words = {'wetter', 'temperatur', 'wie', 'was', 'wird'}
                words = query.split()
                capitalized = [
                    w.strip('?!.,') for i, w in enumerate(words)
                    if i > 0 and w[0].isupper() and len(w.strip('?!.,')) > 1
                    and w.strip('?!.,').lower() not in non_location_words
                ]
                if capitalized:
                    location = capitalized[-1]

            if len(location) < 2 and user_id and db:
                location_service = get_location_service()
                user_location = location_service.get_user_location(db, user_id)
                if user_location and user_location.get('city'):
                    location = user_location['city']
                    logger.info(f"Using stored location for user {user_id}: {location}")
                else:
                    logger.warning(f"No location available for weather request from user {user_id}")
                    return None, {'error': 'no_location', 'message': 'Kein Standort verfügbar'}, 'weather', risk_score

            logger.info(f"Fetching weather for location: {location}")
            result = await web_search.get_weather_info(location)
            logger.info(f"Weather result: {result}")
            if 'error' not in result:
                formatted = web_search.format_for_llm(result, 'weather')
                return formatted, result, 'weather', risk_score
            else:
                logger.warning(f"Weather API error: {result.get('error')}")

        elif intent == 'SEARCH_WIKI':
            risk_score = 5
            logger.info(f"Searching Wikipedia for: {query}")
            result = await web_search.search_wikipedia(query, language='de')
            logger.info(f"Wikipedia result: {result}")
            if 'error' not in result:
                formatted = web_search.format_for_llm(result, 'wikipedia')
                if result.get('url'):
                    url_risk = risk_analyzer.analyze_url(result['url'])
                    risk_score = url_risk.get('risk_score', 5)
                return formatted, result, 'wikipedia', risk_score
            else:
                logger.warning(f"Wikipedia error: {result.get('error')}")

        elif intent in ['SEARCH_NEWS', 'SEARCH_WEB']:
            logger.info(f"Searching web (SearXNG) for: {query}")
            result = await get_tool_executor()._execute_web_search_general(query, language='de')
            sources = result.get('sources', [])
            logger.info(f"SearXNG result: {len(sources)} source(s)")
            if sources:
                formatted = "\n\n".join(
                    f"Quelle: {s['title']} ({s['url']})\n{s['text']}"
                    for s in sources
                )
                url_risk = risk_analyzer.analyze_url(sources[0]['url'])
                risk_score = url_risk.get('risk_score', 15)
                return formatted, result, 'web', risk_score
            else:
                logger.warning("No results from SearXNG web search")

        logger.warning(f"No web search results for intent: {intent}")
        return None, None, None, None
    except Exception as e:
        logger.error(f"Web search failed: {e}", exc_info=True)
        return None, None, None, None


def _build_agent_step_label(tool_name: str, arguments: Dict) -> str:
    """Builds a human-readable label for agent progress steps."""
    if tool_name == "web_search":
        if arguments.get("search_type") == "images":
            return f'🖼️ Bildersuche: "{arguments.get("query", "")}"'
        return f'Websuche: "{arguments.get("query", "")}"'
    if tool_name == "wikipedia_search":
        return f'Wikipedia: "{arguments.get("query", "")}"'
    if tool_name == "get_current_time":
        return "Aktuelle Zeit abrufen"
    if tool_name == "workspace_list_files":
        return "Workspace-Dateien auflisten"
    if tool_name == "workspace_read_file":
        return f'Workspace-Datei lesen: "{arguments.get("filename", "")}"'
    if tool_name == "workspace_propose_change":
        return f'Änderung vorschlagen: "{arguments.get("filename", "")}"'
    if tool_name == "workspace_propose_dependency_change":
        return f'Paket-Änderung vorschlagen: "{arguments.get("package", "")}"'
    if tool_name == "create_note":
        return f'Notiz anlegen: "{arguments.get("title", "")}"'
    if tool_name == "list_notes":
        return "Notizen durchsuchen"
    if tool_name == "create_task":
        return f'Aufgabe erstellen: "{arguments.get("title", "")}"'
    if tool_name == "list_tasks":
        return "Aufgabenliste abrufen"
    if tool_name == "update_task_status":
        status_text = "erledigt" if arguments.get("completed") else "offen"
        return f'Aufgabe #{arguments.get("task_id", "")} als {status_text} markieren'
    if tool_name == "create_calendar_event":
        return f'Termin eintragen: "{arguments.get("title", "")}"'
    if tool_name == "list_calendar_events":
        return "Kalendertermine abrufen"
    if tool_name == "search_memory":
        return f'🔍 4D-Gedächtnis durchsuchen: "{arguments.get("query", "")}"'
    if tool_name == "store_memory":
        content_preview = (arguments.get("content") or arguments.get("fact") or "")[:40]
        return f'🧠 4D-Gedächtnis: "{content_preview}" speichern'
    if tool_name == "github_search":
        lang_str = f" ({arguments.get('language')})" if arguments.get("language") else ""
        return f'GitHub-Suche{lang_str}: "{arguments.get("query", "")}"'
    if tool_name == "github_repo_readme":
        return f'GitHub-README lesen: "{arguments.get("repo", "")}"'
    if tool_name == "fetch_web_page":
        return f'🌐 Webseite lesen: "{arguments.get("url", "")}"'
    if tool_name == "get_system_health":
        return "🩺 System-Status & Hardware-Metriken abrufen"
    if tool_name == "delegate_research":
        # Shows which model actually ran the delegated sub-agent (always
        # research_agent.DELEGATION_MODEL, not the outer chat's own model) -
        # requested live after watching delegate_research fail/retry in the
        # agent_steps log with no way to tell which model was involved.
        from services.agents.research_agent import DELEGATION_MODEL
        task_preview = (arguments.get("task") or "")[:60]
        return f'🔍 Research Agent ({DELEGATION_MODEL}): "{task_preview}"'
    if tool_name == "delegate_code_task":
        from services.agents.code_agent import CODE_DELEGATION_MODEL
        task_preview = (arguments.get("task") or "")[:60]
        return f'💻 Code Agent ({CODE_DELEGATION_MODEL}): "{task_preview}"'
    return tool_name


def matches_latest_reply(db: Session, session_id: int, user_id: int, reply_to_id, partial_reply, reply_prompt_id=None):
    """Check under the generation lock, before inserting a follow-up turn."""
    rows = db.execute(text("""
        SELECT m.id, m.role, m.content, m.model FROM chat_messages m
        JOIN chat_sessions s ON s.id = m.session_id
        WHERE m.session_id = :session_id AND s.user_id = :user_id
        ORDER BY m.timestamp DESC, m.id DESC LIMIT 2
    """), {"session_id": session_id, "user_id": user_id}).all()
    if not rows or rows[0].role != "assistant":
        return None
    reply = rows[0]
    if reply_to_id is not None:
        return reply if reply.id == reply_to_id else None
    # More tokens can reach the DB than the browser before disconnect.
    if (len(rows) != 2 or rows[1].role != "user" or rows[1].id != reply_prompt_id
            or not partial_reply or not partial_reply.strip()):
        return None
    stored = (reply.content or "").strip()
    if stored == partial_reply.strip() or (
        (reply.model or "").endswith(" (interrupted)") and stored.startswith(partial_reply.strip())
    ):
        return reply
    return None


def load_canonical_history(db: Session, session_id: int, *, user_id: int, limit: int = HISTORY_TURNS_LIMIT) -> List[Dict]:
    """Loads previous conversation turns ordered chronologically."""
    history_rows = db.execute(text("""
        SELECT m.role, m.content FROM chat_messages m
        JOIN chat_sessions s ON s.id = m.session_id
        WHERE m.session_id = :session_id AND s.user_id = :user_id
        ORDER BY m.timestamp DESC, m.id DESC
        LIMIT :limit
    """), {'session_id': session_id, 'user_id': user_id, 'limit': limit}).all()
    return [{'role': row.role, 'content': row.content} for row in reversed(history_rows)]


def assemble_streaming_system_prompt(
    username: Optional[str],
    personality: Optional[str],
    custom_instructions: Optional[str],
    mood_modifier: str,
    model: str,
    supports_tools: bool,
    memory_context: Optional[List[Dict]],
    custom_context: Optional[str],
    action_result: Optional[Dict],
    web_search_data: Optional[Dict],
    user_id: Optional[int],
    session_id: Optional[int],
    vision_context: Optional[str] = None,
    clock_message: str = "",
    memory_enabled: Optional[bool] = None,
) -> str:
    """Combines all instruction blocks into the complete system prompt."""
    prompt = f"""Du bist Liara, eine warmherzige Digitalbegleiterin.

Deine Art zu kommunizieren:
- Warm und empathisch
- Analytisch präzise
- Leicht verspielt
- Ruhig und stabilisierend

{temporal_prompt(clock_message, supports_tools)}

{build_personality_and_instructions_block(username, personality, custom_instructions)}

WICHTIG - Formatierung deiner Antworten (Markdown):
Formatiere deine Antworten automatisch je nach Inhalt:

1. CODE & BEFEHLE:
   - Verwende IMMER Markdown-Codeblöcke mit Sprachangabe: ```python, ```javascript, ```bash etc.
   - Hebe Inline-Code mit `code` hervor (z.B. Dateinamen, Variablen, Befehle)
   - Kommentiere Code-Beispiele verständlich

2. STRUKTUR & LISTEN:
   - Nutze Überschriften (##, ###) für längere Erklärungen
   - Verwende Aufzählungszeichen (- oder *) für Listen
   - Nutze nummerierte Listen (1., 2., 3.) für Schritt-für-Schritt-Anleitungen
   - Hebe wichtige Begriffe mit **Fett** oder *Kursiv* hervor

3. TABELLEN:
   - Strukturiere Vergleiche, Daten oder Optionen als Markdown-Tabellen
   - Beispiel: | Feature | Beschreibung | Status |

4. MERMAID-DIAGRAMME:
{build_diagram_instructions()}

5. SICHERHEIT & FACHLICHE DIMENSIONIERUNG:
{build_safety_dimensioning_instructions()}

6. KEINE ERFINDUNG VON BEFEHLEN ODER DATEIEN:
{build_no_fabrication_instructions()}

7. MEHRTEILIGE AUFGABEN:
{build_multipart_instructions()}

{build_task_list_instructions()}

8. FAKTENCHECK BEI ANTWORTEN MIT QUELLENBEZUG:
{build_factcheck_instructions()}

9. SICHERHEITSKRITISCHE SYSTEM- UND WORKSPACE-AKTIONEN:
{build_consent_required_instructions()}

10. WORKSPACE-PLÄNE UND LANGFORM-DOKUMENTE:
{build_workspace_artifact_instructions()}

11. GEDÄCHTNIS & 4D-MEMORY PLATTFORMVERTRAG:
{build_memory_contract_instructions() if memory_enabled is not False else "Automatisches Langzeitgedächtnis deaktiviert."}

12. SPEZIALISIERTE AGENTEN:
{build_agent_roster_instructions()}
"""

    if not supports_tools:
        prompt += f"\n\n{_get_tool_aware_system_prompt()}"

    # memory_context (relevant_concepts) is the same data chat_streaming.py
    # already formats properly - with a role-aware caveat distinguishing
    # user-stated facts from the assistant's own past (possibly outdated/
    # wrong) replies - into custom_context below. This used to inject it a
    # second time here too, but item.get('content')/item.get('text') never
    # matched relevant_concepts' actual shape ({'concept', 'similarity',
    # 'related_messages': [...]}), so it silently fell through to str(item):
    # a raw dict dump containing the same assistant text with none of that
    # caveat framing - a second, uncaveated poisoning path for exactly the
    # "stale self-claim treated as fact" bug custom_context's version fixes.
    # memory_context is still used elsewhere (the SSE 'memory_context' event
    # for the frontend's memory indicator badge) - only this redundant/broken
    # prompt injection is removed.

    if custom_context:
        prompt += f"\n\nZusätzlicher Kontext:\n{custom_context}"

    if action_result:
        prompt += f"\n\nErgebnis der ausgeführten Aktion:\n{json.dumps(action_result, indent=2, ensure_ascii=False)}"

    if web_search_data:
        prompt += f"\n\nWeb-Suchergebnisse:\n{json.dumps(web_search_data, indent=2, ensure_ascii=False)}"

    if user_id is not None and session_id is not None:
        manifest = build_workspace_manifest(user_id, session_id)
        if manifest:
            prompt += f"\n\n{manifest}"

        selected = get_context_selected_files(user_id, session_id)
        if selected:
            prompt += "\n\nInhalt der vom Nutzer für den Kontext ausgewählten Workspace-Dateien:\n"
            for fn in selected:
                info = read_session_file(user_id, session_id, fn)
                if info.get("ok") and info.get("content") is not None:
                    prompt += f"\n--- Datei: {fn} ---\n{info['content']}\n"
                elif info.get("ok"):
                    prompt += f"\n--- Datei: {fn} (Binärdatei, {info.get('size', 0)} Bytes) ---\n"

    if vision_context:
        prompt += (
            f"\n\n13. VISUELLER SENSOR-KONTEXT (STRIKTE PRIORITÄTS- & DISZIPLIN-REGEL):\n"
            f"- Der folgende [Visuelle Sensor-Befund] ist die autoritative Wahrheit über das aktuelle Bild.\n"
            f"- Erfinde NIEMALS abweichende Bildinhalte und verfalle nicht in Vermutungen über frühere Bilder.\n"
            f"- Steht deine eigene Annahme im Konflikt mit [VISION_FACTS], verwirf deine Annahme ausnahmslos.\n"
            f"- Trenne strikt: [VISION_FACTS] (gesehene Fakten) vs. [VISION_INTERPRETATION] (Hypothesen).\n\n"
            f"{vision_context}"
        )

    # Keep the current turn's guidance together after the generic tool catalog.
    return f"{prompt}\n\n{build_request_scope_instructions(memory_enabled)}\n\nFür diese Antwort gilt: {mood_modifier}"
