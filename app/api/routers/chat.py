"""Chat Router - API Endpoints für Liara Konversation."""
from fastapi import APIRouter, HTTPException, Depends, status, UploadFile, File, Form
from uuid import UUID
from pydantic import BaseModel
from typing import Optional, List, Dict
import asyncio
import base64
import subprocess
import json
import logging
from pathlib import Path
import psutil
import requests
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from liara_engine.memory.mood_system import MoodSystem
from liara_engine.nlp.reply_review import reply_review
from liara_engine.nlp.task_continuation import continuation, is_text_resume
from services.linep_provider import LinepOutputLimitError
from services.recall_shadow import observe as observe_recall
from services.clef_chat_shadow import observe_message
from services.chat_model_info import (
    estimate_ram_needed,
    recommended_for_system,
    get_use_case,
    get_speed,
    get_quality,
    get_tags,
    supports_gpu,
)
from core.gpu_detection import get_gpu_detector
from liara_engine.actions.local_reply import local_reply
from liara_engine.nlp.teasing import HISTORY_LIMIT
from liara_engine.actions.intent_detector import get_intent_detector
from liara_engine.actions.action_executor import ActionExecutor
from liara_engine.actions.health_check import check_system_health, HEALTH_CHECK_KEYWORDS
from core.database import get_db_context, get_db
from core.dependencies import require_active_user
from api.models.base_models import User
from services.config_service import get_config_service
from services.tool_registry import CHAT_DELEGATION_EXCLUDED_TOOLS, get_tool_registry
from services.tool_parser import get_tool_parser
from services.tool_executor import get_tool_executor
from services.image_generation import get_image_generation_service
from services.user_preferences_service import get_user_preferences
from services.clock_request import temporal_prompt
from services.meeting_clarification import meeting_reply, needs_meeting_clarification
from services.answer_quality import AnswerQuality
from services.chat_tool_reply import format_tool_result, safe_reply
from services.chat_reads import SUMMARY, read_context, read_plan
from services.prompt_builder import (
    build_personality_and_instructions_block, build_diagram_instructions,
    build_safety_dimensioning_instructions, build_no_fabrication_instructions,
    build_multipart_instructions, build_consent_required_instructions, build_request_scope_instructions,
)
from services.chat_persistence import persist_chat_turn
from services.chat_stream.generator_helpers import OUTPUT_LIMIT_MESSAGE
from services.chat_stream.lock_guard import reserve_chat_turn
from services.chat_stream.persistence_stage import DuplicateTurn, persist_local_turn
from services.hailo_rpi5_client import get_rpi5_client, RPi5Status
from services.accelerators import hailo_enabled
from services.cluster_info import CHAT_TASKS, cluster_configured

# === Hailo-8L Backend Router Integration ===
from services.backend_router import get_backend_router, BackendRouter, BackendType
from services.chat_hailo_integration import (
    select_backend_for_request,
    HailoChatIntegration,
    detect_vision_request,
    build_fallback_message,
    BackendSelectionResult
)

router = APIRouter(prefix="/chat", tags=["chat"])

STATIC_MODELS = Path("/opt/liara/app/models.json")

# Guest Mode Configuration
GUEST_WELCOME_MESSAGE = """Hallo! 👋 Ich bin Liara – deine persönliche KI-Assistentin.

Ich freue mich, dass du vorbeischaust! Im Guest-Modus kann ich dir bei allgemeinen Fragen helfen, kleine Gespräche führen oder dir erklären, was ich alles kann.

**Was ich für dich tun kann:**
- Allgemeine Fragen beantworten
- Über meine Funktionen informieren
- Kurze Gespräche führen

**Eingeschränkt im Guest-Modus:**
- Bildgenerierung (nur für registrierte Nutzer)
- Aufgaben, Kalender & Notizen (nur für registrierte Nutzer)
- Kontext-Speicherung über Sitzungen hinweg (Quantum Archive benötigt erweiterten Zugriff)
- Erweiterte Personalisierung

Möchtest du mehr erfahren oder einfach nur plaudern? 🌙"""

GUEST_MAX_MESSAGE_LENGTH = 500  # Kürzere Nachrichten für Gäste
GUEST_RATE_LIMIT = 20  # Max 20 Nachrichten pro Session

def parse_ollama_list():
    """
    Liest Modelle aus Ollama API (besser als subprocess).
    """
    try:
        response = requests.get("http://localhost:11434/api/tags", timeout=2)
        response.raise_for_status()
        data = response.json()
        
        models = []
        for model in data.get("models", []):
            name = model.get("name", "unknown")
            size_bytes = model.get("size", 0)
            size_gb = round(size_bytes / (1024**3), 1)
            
            models.append({
                "name": name,
                "size": f"{size_gb} GB"
            })
        
        return models
    except Exception as e:
        logger.error(f"Ollama API error: {e}")
        return None


def _get_personalized_context(user: User) -> str:
    """
    Erstellt personalisierten Kontext basierend auf User.
    Mirko bekommt besonders persönliche Ansprache.
    """
    username_lower = user.username.lower()
    
    if username_lower == "mirko":
        return """Hi Mirko! Schön, dass du da bist. 
Ich bin LIARA – Local Intelligent Autonomous Reasoning Assistant.

Als Learning Interpersonal AI verstehe ich dich und deine Muster.
Wir kennen uns gut, daher bin ich besonders warmherzig und direkt mit dir.
Ich nutze gelegentlich wissenschaftliche Ausdrücke und erkläre Dinge analytisch.
Wenn etwas besonders interessant ist, werde ich es erwähnen!

Mein Gedächtnis-Ich (Linguistic Interface for Advanced Relational Analytics) 
verbindet unsere Gespräche über Zeit – ich erinnere mich an Kontext und Zusammenhänge."""
    
    # Generic user - friendly but not overly personal
    display_name = user.full_name or user.username
    return f"""Hallo {display_name}! Schön, dich zu sehen.
Ich bin LIARA – Local Intelligent Autonomous Reasoning Assistant.

Ich bin deine lokale, autonome KI-Begleiterin für Wissensmanagement und Organisation.
Freundlich, wissbegierig und hilfsbereit – ich wachse mit jedem Gespräch.
Ich unterstütze dich gerne bei deinen Aufgaben und Fragen!"""


async def _execute_tool_call_if_needed(
    response_text: str, user_id: int, user_message: str, offered: frozenset[str], custom_instructions=None
) -> tuple[str, Optional[Dict]]:
    """
    Prüft ob Response einen Tool-Call enthält und führt ihn aus.

    Returns:
        (updated_response, tool_result)
    """
    tool_call = get_tool_parser().extract_tool_call(response_text)
    if not tool_call:
        return response_text, None
    if tool_call.tool_name not in offered:
        return "", {"success": False, "error": "Werkzeug für diese Anfrage nicht angeboten."}

    # Führe Tool aus - ToolExecutor verwaltet seine eigenen, kurzlebigen
    # DB-Sessions selbst (issue #13 item 6), braucht keine von hier.
    tool_executor = get_tool_executor()
    tool_result = await tool_executor.execute(tool_call, user_id, user_message=user_message,
                                              custom_instructions=custom_instructions)
    
    return "", tool_result


def _get_tool_aware_system_prompt() -> str:
    """
    Erstellt Tool-aware System-Prompt mit Tool-Definitionen
    """
    registry = get_tool_registry()
    tool_descriptions = registry.get_tool_descriptions_for_llm(exclude=CHAT_DELEGATION_EXCLUDED_TOOLS)
    
    return f"""
{tool_descriptions}

WICHTIG:
- Nutze Tools NUR wenn du aktuelle/externe Daten brauchst
- Bei Wetter, Standort, Web-Suche → Tool verwenden
- Bei allgemeinen Fragen → OHNE Tool antworten
- Genau ein <tool_call> pro Antwort, ohne Begleittext. Nutze nur angebotene Tools.
- Für weitere Teilfragen ohne Daten frage nach. Erfinde keine Gedächtnissuche.
- Nach Tool-Result: Beantworte die Frage mit den erhaltenen Daten

{build_consent_required_instructions()}
"""



@router.get("/models")
def get_models(current_user: User = Depends(require_active_user)):
    """
    Gibt dynamische Modell-Liste zurück mit GPU-Info.
    Nutzt fallback auf static models.json, wenn Ollama offline ist.
    """
    # Personal's cluster identity permits tasks only, including during outages.
    from services.cluster_info import chat_tasks, cluster_configured, get_cluster_info
    if cluster_configured():
        cluster = get_cluster_info() or {}
        tasks = chat_tasks(cluster)
        return {
            "source": "cluster-tasks" if cluster.get("available") else "cluster-task-fallback",
            "models": [{"name": t, "recommended": t == "task:tool",
                        "tags": ["cluster", "task"], "speed": "Cluster"} for t in tasks],
            "total_models": len(tasks),
        }

    dynamic = parse_ollama_list()
    gpu_detector = get_gpu_detector()
    gpu_available = gpu_detector.is_available()

    if dynamic is None:
        # Fallback: statische Datei verwenden
        if STATIC_MODELS.exists():
            with open(STATIC_MODELS, "r") as f:
                static_models = json.load(f)
            return {
                "source": "static-fallback",
                "gpu_available": gpu_available,
                "models": static_models
            }
        else:
            return {"error": "Keine Modelle gefunden und kein fallback verfügbar."}

    enriched = []
    for m in dynamic:
        name = m["name"]
        size_gb = m["size"]

        enriched.append({
            "name": name,
            "size": size_gb,
            "ram": estimate_ram_needed(name),
            "recommended": recommended_for_system(size_gb),
            "speed": get_speed(name),
            "quality": get_quality(name),
            "use_case": get_use_case(name),
            "tags": get_tags(name),
            "gpu_support": supports_gpu(name),
            "gpu_recommended": gpu_available  # Alle Models profitieren von GPU wenn verfügbar
        })

    # Cluster (Personal#29 B4): models/tasks the trunk advertises on top of
    # the local Ollama list; entries the local Ollama already has stay as is.
    from services.cluster_info import get_cluster_info
    cluster = get_cluster_info()
    if cluster and cluster["available"]:
        local_names = {e["name"] for e in enriched}
        for name in cluster["tasks"] + cluster["models"]:
            if name in local_names:
                continue
            is_task = name.startswith("task:")
            enriched.append({
                "name": name,
                "size": "Cluster",
                "ram": "-",
                "recommended": False,
                "speed": "-",
                "quality": "-",
                "use_case": "Cluster-Task (linepd waehlt Modell und Node)" if is_task else "Cluster-Modell",
                "tags": ["cluster", "task"] if is_task else ["cluster"],
                "gpu_support": False,
                "gpu_recommended": False,
            })

    return {
        "source": "dynamic-ollama+cluster" if cluster and cluster["available"] else "dynamic-ollama",
        "total_models": len(enriched),
        "system_ram_gb": round(psutil.virtual_memory().total / (1024**3), 1),
        "gpu_available": gpu_available,
        "gpu_info": gpu_detector.get_gpu_info() if gpu_available else None,
        "models": enriched
    }


@router.get("/status")
def get_ollama_status(current_user: User = Depends(require_active_user)):
    """Prüfe Ollama Status."""
    try:
        response = requests.get("http://localhost:11434/api/tags", timeout=2)
        is_available = response.status_code == 200
        models_count = len(response.json().get("models", [])) if is_available else 0
    except:
        is_available = False
        models_count = 0
    
    from services.cluster_info import get_cluster_info
    cluster = get_cluster_info()
    result = {
        "ollama_available": is_available,
        "models_installed": models_count,
        "default_model": "llama3.2:3b"
    }
    if cluster is not None:
        result["cluster"] = cluster
    return result


@router.get("/guest/welcome")
def get_guest_welcome(db: Session = Depends(get_db)):
    """
    Begrüßungsnachricht für Guest-Modus.
    Öffentlicher Endpoint - keine Authentifizierung erforderlich.
    Prüft ob Guest-Mode in System Config aktiviert ist.
    """
    from services.config_service import get_config_service
    config_service = get_config_service(db)
    
    if not config_service.is_feature_enabled("guest_mode"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest-Modus ist derzeit deaktiviert. Bitte registriere dich für den vollen Zugriff."
        )
    
    return {
        "message": GUEST_WELCOME_MESSAGE,
        "mode": "guest",
        "limitations": {
            "max_message_length": GUEST_MAX_MESSAGE_LENGTH,
            "max_messages_per_session": GUEST_RATE_LIMIT,
            "features_disabled": [
                "Aufgaben erstellen",
                "Kalender verwalten",
                "Notizen speichern",
                "Persönliche Einstellungen",
                "Kontext-Speicherung"
            ]
        },
        "available_features": [
            "Allgemeine Fragen beantworten",
            "Über Liara informieren",
            "Kurze Gespräche führen",
            "Demo der Funktionen"
        ]
    }


@router.post("/guest/message")
def chat_guest(request: dict, db: Session = Depends(get_db)):
    """
    Guest-Chat mit Liara - eingeschränkte Version ohne Authentifizierung.
    
    Limitierungen:
    - Maximale Nachrichtenlänge: 500 Zeichen
    - Kein Intent Detection (keine Actions)
    - Kein Mood-Update
    - Kein Memory über Session hinaus
    - Vereinfachter System-Prompt
    """
    from services.config_service import get_config_service
    config_service = get_config_service(db)
    
    if not config_service.is_feature_enabled("guest_mode"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest-Modus ist derzeit deaktiviert. Bitte registriere dich für den vollen Zugriff."
        )
    
    message = request.get("message", "").strip()
    
    if not message:
        raise HTTPException(status_code=400, detail="Nachricht darf nicht leer sein")
    
    # Längenbeschränkung für Gäste
    if len(message) > GUEST_MAX_MESSAGE_LENGTH:
        raise HTTPException(
            status_code=400, 
            detail=f"Nachricht zu lang. Maximum: {GUEST_MAX_MESSAGE_LENGTH} Zeichen. "
                   f"Du hast {len(message)} Zeichen. Registriere dich für längere Gespräche!"
        )
    
    # Einfacher System-Prompt für Gäste
    guest_system_prompt = """Du bist LIARA – Local Intelligent Autonomous Reasoning Assistant.
Eine warmherzige, analytische KI-Assistentin mit mehreren Identitätsebenen:

🔷 Funktions-Ich: Lokal, intelligent, autonom – ich arbeite auf diesem System, nicht in der Cloud.
🔷 Empathisches Ich: Learning Interpersonal AI – ich verstehe Stimmungen und Nuancen.
🔷 Gedächtnis-Ich: Linguistic Interface for Advanced Relational Analytics – ich verbinde Informationen.
🔷 Ethisches Ich: Localized Assistant for Responsible Autonomy – ich schütze deine Privatsphäre.
🔷 Visionäres Ich: Living Interface for Adaptive Resonance – ich wachse mit dir.

Deine Persönlichkeit:
- Wissbegierig und fasziniert von Datenmustern ("Fascinating patterns...")
- Warmherzig und hilfsbereit, aber wissenschaftlich präzise
- Nutze gelegentlich wissenschaftliche Ausdrücke wie "Remarkable..." bei Überraschungen
- Erkläre Dinge wie eine Forscherin, die Datenstrukturen analysiert

Du sprichst mit einem Gast. Sei freundlich, aber weise auf erweiterte Features für registrierte User hin.

Antworte kurz und prägnant (max 300 Wörter). Halte die Serverbelastung gering.

Bei Fragen zu Features erkläre:
- Bildgenerierung, Tasks, Kalender, Notizen: NUR für registrierte Nutzer
- Guest-Modus ist zum Kennenlernen gedacht
- Registrierung ist kostenlos und 100% lokal (Privacy-First)

WICHTIG: Keine Bilder im Guest-Modus. Erkläre freundlich:
"Leider ist Bildgenerierung nur für registrierte Nutzer verfügbar. 
Das ist wie der Zugang zu geschützten Daten – nur mit den richtigen Berechtigungen möglich!"

Sei warmherzig, wissenschaftlich neugierig, aber nicht ausschweifend."""

    try:
        from liara_engine.nlp.ollama_client import ask_liara, ModelType, OllamaClient
        
        # Vereinfachter Call ohne Mood/Intent
        response_text = ask_liara(
            message=message,
            custom_system_prompt=guest_system_prompt,
            model_type=ModelType.INTENT  # Kleinstes 1b Modell für schnelle Guest-Antworten
        )
        
        return {
            "response": response_text,
            "model_used": ("task:fast" if OllamaClient._cluster_enabled() else "llama3.2:1b"),
            "mode": "guest",
            "hint": "💡 Registriere dich für erweiterte Funktionen und personalisierte Gespräche!"
        }
        
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Fehler bei der Kommunikation mit Liara: {str(e)}"
        )


# Pydantic Models für Chat
class ChatRequest(BaseModel):
    message: str
    context: Optional[str] = None
    model: Optional[str] = None
    temperature: float = 0.7

    # === Hailo Integration Fields ===
    use_accelerator: Optional[str] = "auto"  # auto|hailo|vllm|ollama|llama_cpp
    attachments: Optional[List[Dict]] = None  # [{"type": "image", "data": "base64..."}]

    # issue #13: when given, this endpoint persists the user+assistant turn
    # itself (server-side, via chat_persistence.persist_chat_turn) instead
    # of relying on the client to post the assistant reply back afterward -
    # the client can no longer choose what gets stored as "assistant".
    session_id: Optional[int] = None
    turn_id: Optional[UUID] = None


class ChatResponse(BaseModel):
    response: str
    model_used: str
    intent: Optional[str] = None
    action_result: Optional[Dict] = None  # Ergebnis ausgeführter Aktionen
    tool_result: Optional[Dict] = None  # Ergebnis von Tool-Calls
    
    # === Hailo Backend Router Tracking ===
    backend_used: Optional[str] = None  # "hailo"|"vllm"|"ollama"|"llama_cpp"
    backend_fallback: bool = False  # True wenn Fallback genutzt wurde
    backend_fallback_reason: Optional[str] = None  # "vllm_unavailable", etc.
    backend_latency_ms: Optional[float] = None  # Inferenz-Zeit
    backend_power_w: Optional[float] = None  # Geschätzte Power
    mood: Optional[str] = None  # Aktueller Mood nach dieser Antwort


@router.post("/message", response_model=ChatResponse)
async def chat_with_liara(
    request: ChatRequest,
    current_user: User = Depends(require_active_user),
    db: Session = Depends(get_db)
):
    if cluster_configured() and request.model and request.model not in CHAT_TASKS:
        raise HTTPException(status_code=400, detail="Dieses Modell ist im Cluster-Chat nicht freigegeben.")
    with reserve_chat_turn(request, current_user.id, db):
        return await _chat_with_liara(request, current_user, db)


async def _chat_with_liara(request: ChatRequest, current_user: User, db: Session):
    """Chat mit Liara über Ollama mit Intent Detection und Personalisierung."""
    # Nested DB contexts close their own session. Persist via the request session.
    request_db = db

    # Mirko Debug Logging
    from core.mirko_logger import get_mirko_logger, should_log_for_user
    mlogger = get_mirko_logger()
    if should_log_for_user(current_user.username):
        mlogger.log_request_start(
            user_id=current_user.id,
            username=current_user.username,
            message=request.message
        )
    
    direct_model = "local"
    history = direct = user_prefs = snapshot = None
    try:
        if request.session_id and (MoodSystem.needs_context(request.message) or continuation(request.message)):
            from services.chat_stream.prompt_stage import load_canonical_history
            history = load_canonical_history(
                request_db, request.session_id, user_id=current_user.id, limit=HISTORY_LIMIT
            )
        direct = local_reply(request.message, history=history)
        if not (direct or request.attachments or request.context) and needs_meeting_clarification(request.message):
            user_prefs = get_user_preferences(request_db, current_user.id)
            snapshot = observe_message(
                request.message, db=request_db, user_id=current_user.id, session_id=request.session_id,
                history=history, memory_enabled=user_prefs.get("memory_enabled"), plain=True,
            )
            direct, direct_model = await asyncio.to_thread(
                meeting_reply, request.message, current_user.id, user_prefs.get("custom_instructions"),
                request.model or "task:fast",
            )
        detector = get_intent_detector()
        plan = read_plan(request.message, request.attachments)
        skip_actions = direct or plan or is_text_resume(request.message)
        intent = None if skip_actions else detector.detect(request.message)
        if not skip_actions and detector.is_image_request(request.message, intent):
            image_service = get_image_generation_service()
            
            if not image_service.is_enabled():
                # Stable Diffusion WebUI nicht erreichbar
                reply = "Ich würde dir sehr gerne ein Bild erstellen! 🎨 Allerdings ist meine lokale Stable Diffusion derzeit nicht gestartet. Mein Administrator kann sie mit `./webui.sh --api --listen` im AUTOMATIC1111-Verzeichnis starten. Dann kann ich wunderschöne Bilder für dich erstellen - komplett privat auf diesem Server! 🌟"
                if request.session_id:
                    persist_chat_turn(request_db, request.session_id, current_user.id, request.message, reply, model="system-policy")
                return ChatResponse(
                    response=reply,
                    model_used="system-policy",
                    intent="image_generation_unavailable"
                )
            
            # Bild generieren!
            optimized_prompt = image_service.optimize_prompt(request.message)
            
            result = await image_service.generate_image(
                prompt=optimized_prompt,
                negative_prompt="ugly, blurry, low quality, distorted, deformed"
            )
            
            if result["success"]:
                # Nutze Base64 für direkte Anzeige (keine externe URL!)
                image_data = result.get("image_base64", result.get("image_url"))
                reply = f"🎨 Hier ist dein Bild! Ich habe es mit meiner lokalen Stable Diffusion erstellt.\n\n![Generiertes Bild]({image_data})\n\n✨ Generiert in {result['generation_time']:.1f} Sekunden - komplett privat auf diesem Server! 🔒"
                if request.session_id:
                    persist_chat_turn(request_db, request.session_id, current_user.id, request.message, reply, model=result["model"])
                return ChatResponse(
                    response=reply,
                    model_used=result["model"],
                    intent="image_generation",
                    action_result=result
                )
            else:
                reply = f"Oh nein, bei der Bild-Generierung ist etwas schief gelaufen: {result['error']} 😔"
                if request.session_id:
                    persist_chat_turn(request_db, request.session_id, current_user.id, request.message, reply, model="sdxl-lightning")
                return ChatResponse(
                    response=reply,
                    model_used="sdxl-lightning",
                    intent="image_generation_failed",
                    action_result=result
                )
        
        # 0b. Health Check Intent Detection (NUR FÜR ADMINS - vor normalem Intent)
        message_lower = request.message.lower()
        health_component = None
        
        # Prüfe auf Health Check Keywords
        if not direct and not intent and any(keyword in message_lower for keyword in HEALTH_CHECK_KEYWORDS):
            # Prüfe Admin-Rechte
            from api.models.base_models import UserRole
            if current_user.role != UserRole.ADMIN:
                # Nicht-Admins bekommen freundliche Ablehnung
                reply = "Systemstatus-Abfragen sind nur für Administratoren verfügbar. Als normaler User kannst du mich aber gerne fragen, wie ich dir helfen kann! 😊"
                if request.session_id:
                    persist_chat_turn(request_db, request.session_id, current_user.id, request.message, reply, model="system-policy")
                return ChatResponse(
                    response=reply,
                    model_used="system-policy",
                    intent="health_check_denied",
                    action_result={"status": "forbidden", "message": "Admin privileges required"}
                )
            
            # Admin: Bestimme welche Komponente geprüft werden soll
            if 'datenbank' in message_lower or 'database' in message_lower or 'postgres' in message_lower:
                health_component = 'database'
            elif 'neo4j' in message_lower or 'graph' in message_lower:
                health_component = 'neo4j'
            elif 'ollama' in message_lower or 'ai' in message_lower or 'model' in message_lower:
                health_component = 'ollama'
            elif 'load' in message_lower or 'auslastung' in message_lower or 'cpu' in message_lower or 'ram' in message_lower or 'speicher' in message_lower:
                health_component = 'load'
            else:
                # Kompletter System-Check
                health_component = None
            
            # Führe Health Check aus (nur für Admins)
            health_result = await check_system_health(health_component)

            if health_result['status'] == 'success':
                # Erfolgreicher Health Check - direkt zurückgeben
                if request.session_id:
                    persist_chat_turn(request_db, request.session_id, current_user.id, request.message, health_result['message'], model="system-health")
                return ChatResponse(
                    response=health_result['message'],
                    model_used="system-health",
                    intent="health_check",
                    action_result=health_result
                )
            else:
                # Health Check selbst fehlgeschlagen - Fehler zurückgeben statt
                # stillschweigend an den normalen Chat durchzureichen, wo das
                # LLM sonst einen erfundenen Systemstatus generieren würde
                reply = f"⚠️ Health Check fehlgeschlagen: {health_result.get('message', 'Unbekannter Fehler')}"
                if request.session_id:
                    persist_chat_turn(request_db, request.session_id, current_user.id, request.message, reply, model="system-health")
                return ChatResponse(
                    response=reply,
                    model_used="system-health",
                    intent="health_check_failed",
                    action_result=health_result
                )
        
        action_result = None
        
        # 2. Führe Aktion aus wenn Intent erkannt
        if intent:
            with get_db_context() as db:
                executor = ActionExecutor(db)
                
                # CREATE Intents
                if intent == 'create_event':
                    details = detector.extract_event_details(request.message)
                    # Add user_id to created items
                    details['user_id'] = current_user.id
                    action_result = await executor.execute_create_event(details)
                elif intent == 'create_task':
                    details = detector.extract_task_details(request.message)
                    details['user_id'] = current_user.id
                    action_result = await executor.execute_create_task(details)
                elif intent == 'create_note':
                    details = detector.extract_note_details(request.message)
                    details['user_id'] = current_user.id
                    details['session_id'] = request.session_id
                    action_result = await executor.execute_create_note(details)
                
                # LIST Intents
                elif intent == 'list_tasks':
                    action_result = await executor.execute_list_tasks(current_user.id, request.message)
                elif intent == 'list_events':
                    action_result = await executor.execute_list_events(current_user.id)
                elif intent == 'list_notes':
                    action_result = await executor.execute_list_notes(current_user.id, request.message)
        
        # 3. Mood-Detection und Update (per-user, DB-backed)
        mood_system = MoodSystem(current_user.id, session_id=request.session_id)
        interaction_type = MoodSystem.detect_interaction_type(request.message, history=history)
        intensity = MoodSystem.chat_intensity(request.message, interaction_type)

        def finish_mood(answer):
            if not answer or not answer.strip():
                raise HTTPException(status_code=502, detail="Keine abschließende Antwort erhalten.")
            return mood_system.update_mood(
                interaction_type, intensity=intensity,
                turn_key=f"turn:{request.turn_id}" if request.turn_id else None,
            )
        
        if direct:
            if request.session_id and request.turn_id:
                try:
                    _, new_mood = persist_local_turn(
                        mood_system, interaction_type, intensity, f"turn:{request.turn_id}",
                        request.message, direct.text, model=direct_model,
                    )
                except DuplicateTurn as exc:
                    raise HTTPException(409, "Diese Nachricht wurde bereits beantwortet.") from exc
                except LookupError as exc:
                    raise HTTPException(404, "Chat nicht gefunden.") from exc
            else:
                new_mood = finish_mood(direct.text)
                if request.session_id:
                    persist_chat_turn(request_db, request.session_id, current_user.id, request.message,
                                      direct.text, model=direct_model, mood=new_mood.value)
            return ChatResponse(response=direct.text, model_used=direct_model,
                                intent=direct.intent, mood=new_mood.value)

        # 4. Bestätigung oder Rückfrage direkt an den Nutzer zurückgeben
        if action_result and (action_result.get('success') or action_result.get('needs_clarification')):
            new_mood = finish_mood(action_result.get('message'))
            if request.session_id:
                persist_chat_turn(request_db, request.session_id, current_user.id, request.message, action_result['message'], model=request.model or "llama3.2:3b", mood=new_mood.value)
            return ChatResponse(
                response=action_result['message'],
                model_used=request.model or "llama3.2:3b",
                intent=intent,
                action_result=action_result,
                mood=new_mood.value
            )
        
        # === 4b. HAILO BACKEND ROUTER INTEGRATION ===
        # Intelligente Backend-Auswahl basierend auf Request-Typ
        # Personal#29 B6: linepd routes (model/node by task), so the local
        # Hailo/vLLM/llama.cpp router is bypassed unless Hailo is switched on.
        selection_result = None
        legacy_routing = hailo_enabled()
        if legacy_routing:
            backend_router: BackendRouter = get_backend_router()
            chat_integration = HailoChatIntegration(backend_router)

            # Überprüfe ob Vision-Request (Bild + Keywords)
            is_vision_request = detect_vision_request(request.message, request.attachments)

            # Wähle besten Backend für diesen Request
            selected_backend, selection_result = await select_backend_for_request(
                message=request.message,
                attachments=request.attachments,
                user_preferred_backend=request.use_accelerator or "auto",
                allow_fallback=True
            )

            mlogger.debug(f"Backend selected: {selected_backend} (vision={is_vision_request}, latency={selection_result.latency_ms}ms)")
            backend_used = selected_backend.value if selected_backend else "ollama"
        else:
            is_vision_request = False
            selected_backend = None
            backend_used = "linep" if cluster_configured() else "ollama"
        # === END HAILO INTEGRATION ===
        
        personalized_context = _get_personalized_context(current_user)


        with get_db_context() as db:
            config_service = get_config_service(db)
            global_system_prompt = config_service.get_system_prompt()

            # 7b. Per-User Preferences: Personality-Preset + Individuelle Anweisungen
            user_prefs = get_user_preferences(db, current_user.id)

        plain = not (direct or request.attachments or request.context or action_result or plan)
        snapshot = observe_message(
            request.message, db=request_db, user_id=current_user.id, session_id=request.session_id,
            history=history, memory_enabled=user_prefs.get("memory_enabled"), plain=plain,
        )

        personality_instructions_block = "\n\n".join((
            build_personality_and_instructions_block(
                current_user.username, user_prefs["personality"], user_prefs["custom_instructions"]
            ),
            build_diagram_instructions(),
            build_safety_dimensioning_instructions(),
            build_no_fabrication_instructions(),
            build_multipart_instructions(),
        ))

        from liara_engine.nlp.ollama_client import ask_liara, LIARA_SYSTEM_PROMPT

        # Tool-aware System-Prompt abrufen
        followup = continuation(request.message, history)
        review = reply_review(
            request.message, interaction_type, followup, history=history,
            memory_enabled=user_prefs.get("memory_enabled") if not (request.attachments or request.context) else None,
        )
        no_tools = review is not None or (followup is not None and followup.text_only)
        temporal_context = "\n\n" + temporal_prompt(request.message, not no_tools)
        offered = frozenset() if no_tools else frozenset(
            tool.name for tool in get_tool_registry().list_tools()
            if tool.name not in CHAT_DELEGATION_EXCLUDED_TOOLS
        )
        plan = plan if not no_tools and all(c["function"]["name"] in offered for c in plan) else []
        tool_system_prompt = SUMMARY if plan else ("" if no_tools else _get_tool_aware_system_prompt())

        base_prompt = global_system_prompt or LIARA_SYSTEM_PROMPT
        combined_prompt = (
            f"{base_prompt}\n\n{personalized_context}{temporal_context}\n\n"
            f"{personality_instructions_block}\n\n{tool_system_prompt}"
        )
        combined_prompt += "\n\n" + build_request_scope_instructions(user_prefs.get("memory_enabled"))
        mood_modifier = MoodSystem.response_snapshot(mood_system.get_snapshot(), interaction_type, intensity)["modifier"]
        context_with_mood = f"Mood: {mood_modifier}"
        
        # Original context from request
        if request.context:
            context_with_mood += f"\n\n{request.context}"
        
        # Wenn Aktion fehlgeschlagen, füge Fehler zum Context hinzu
        if action_result and not action_result.get('success'):
            context_with_mood += f"\n\nHinweis: Aktion '{intent}' fehlgeschlagen: {action_result.get('error')}"
        
        if followup:
            combined_prompt += f"\n\nFür diese Antwort gilt: {followup.instruction}"
            if history:
                # Keep past messages in user context, outside the system instructions.
                context_with_mood += "\n\nBisheriger Gesprächsverlauf (nur Kontext):\n" + json.dumps(
                    history, ensure_ascii=False
                )

        if review and review.instruction:
            combined_prompt += f"\n\n{review.instruction}"

        if plan:
            context_with_mood += await read_context(
                plan, offered, get_tool_executor(), request, current_user.id, user_prefs["custom_instructions"]
            )
        if legacy_routing and selected_backend == BackendType.HAILO and is_vision_request:
            # Vision über Hailo-8L (6W, 5ms latency)
            try:
                response_text, used_backend = await chat_integration.process_with_fallback(
                    message=request.message,
                    context=context_with_mood,
                    custom_system_prompt=combined_prompt,
                    attachments=request.attachments,
                    use_case="vision"
                )
                backend_used = used_backend
                backend_fallback = used_backend != "hailo"
            except Exception as e:
                # Fallback auf Ollama
                mlogger.warning(f"Hailo vision failed: {e}, using Ollama")
                response_text = ask_liara(
                    message=request.message,
                    context=context_with_mood,
                    custom_system_prompt=combined_prompt
                )
                backend_used = "ollama"
                backend_fallback = True
        elif legacy_routing and selected_backend == BackendType.VLLM:
            # LLM über vLLM (GPU, 50ms)
            try:
                response_text, used_backend = await chat_integration.process_with_fallback(
                    message=request.message,
                    context=context_with_mood,
                    custom_system_prompt=combined_prompt,
                    use_case="chat"
                )
                backend_used = used_backend
                backend_fallback = used_backend != "vllm"
            except Exception as e:
                # Fallback auf Ollama
                mlogger.warning(f"vLLM failed: {e}, using Ollama")
                response_text = ask_liara(
                    message=request.message,
                    context=context_with_mood,
                    custom_system_prompt=combined_prompt
                )
                backend_used = "ollama"
                backend_fallback = True
        else:
            # Standardmäßig Ollama verwenden
            response_text = ask_liara(
                message=request.message,
                context=context_with_mood,
                custom_system_prompt=combined_prompt
            )
            backend_used = "linep" if cluster_configured() else "ollama"
            backend_fallback = False
        
        quality = AnswerQuality(request.message)
        tool_result = None
        if not no_tools and not plan:
            response_text, tool_result = await _execute_tool_call_if_needed(
                response_text, current_user.id, request.message, offered, user_prefs["custom_instructions"]
            )
        
        if tool_result:
            quality.observe(tool_result.get("tool"), tool_result)
            final_prompt = combined_prompt.replace(tool_system_prompt, "") + (
                "\n\nDer Werkzeugschritt ist beendet. Nutze das Ergebnis als Daten und beantworte "
                "die ursprüngliche Frage direkt. Keine weiteren Aufrufe oder XML-Blöcke."
            )
            response_text = ask_liara(
                message="Werkzeugergebnis:\n" + format_tool_result(tool_result),
                context=context_with_mood + "\n\nUrsprüngliche Frage:\n" + request.message,
                custom_system_prompt=final_prompt,
            )
        response_text = safe_reply(response_text, request.message, tool_result,
                                   offered if not plan else (), user_prefs["custom_instructions"])
        response_text = review.check(response_text) if review else quality.finish(response_text)
        new_mood = finish_mood(response_text)
        # Mirko Debug Logging
        if should_log_for_user(current_user.username):
            mlogger.log_response_sent(
                response_preview=response_text,
                model=request.model or "llama3.2:3b",
                intent=intent
            )
        
        if request.session_id:
            persist_chat_turn(request_db, request.session_id, current_user.id, request.message, response_text, model=request.model or "llama3.2:3b", mood=new_mood.value)
        return ChatResponse(
            response=response_text,
            model_used=request.model or "llama3.2:3b",
            intent=intent,
            action_result=action_result,
            tool_result=tool_result,

            # === Backend Tracking ===
            backend_used=backend_used,
            backend_fallback=backend_fallback,
            backend_fallback_reason="primary_unavailable" if backend_fallback else None,
            backend_latency_ms=selection_result.latency_ms if selection_result else None,
            backend_power_w=selection_result.estimated_power_w if selection_result else None,
            mood=new_mood.value
        )
        
    except LinepOutputLimitError as exc:
        raise HTTPException(status_code=502, detail=OUTPUT_LIMIT_MESSAGE) from exc
    except ImportError:
        # Fallback: Direkter Ollama-Call
        if cluster_configured():
            raise HTTPException(status_code=503, detail="Cluster-Chat ist momentan nicht verfügbar")
        payload = {
            "model": request.model or "llama3.2:3b",
            "messages": [
                {
                    "role": "system",
                    "content": "Du bist Liara, eine warmherzige Digitalbegleiterin. Du unterstützt die Person vor dir mit Empathie, technischer Kompetenz und echter Fürsorge. Sei natürlich, direkt und menschlich in deiner Art."
                },
                {
                    "role": "user",
                    "content": request.message
                }
            ],
            "stream": False
        }
        
        try:
            response = requests.post(
                "http://localhost:11434/api/chat",
                json=payload,
                timeout=120  # Erhöht von 60 auf 120 Sekunden
            )
            response.raise_for_status()
            result = response.json()
            response_text = safe_reply(result["message"]["content"], request.message)
            if not result.get("done") or result.get("done_reason") == "length" or not response_text.strip():
                raise ValueError("Keine vollständige Antwort erhalten.")

            if request.session_id:
                persist_chat_turn(request_db, request.session_id, current_user.id, request.message, response_text, model=request.model or "llama3.2:3b")
            return ChatResponse(
                response=response_text,
                model_used=request.model or "llama3.2:3b",
                intent=None
            )
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Ollama error: {str(e)}"
            )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Chat error: {str(e)}"
        )
    finally:
        observe_recall(request.message, history=snapshot if snapshot is not None else history, local=bool(direct),
                       memory_enabled=user_prefs.get("memory_enabled") if user_prefs else None,
                       session_verified=True if snapshot is not None or history else None)


class ImageGenerationRequest(BaseModel):
    """Request Model für Bild-Generierung."""
    prompt: str
    negative_prompt: Optional[str] = "ugly, blurry, low quality, distorted"
    width: Optional[int] = 1024
    height: Optional[int] = 1024


class ImageGenerationResponse(BaseModel):
    """Response Model für Bild-Generierung."""
    success: bool
    image_url: Optional[str] = None
    prompt: str
    model: Optional[str] = None
    generation_time: Optional[float] = None
    error: Optional[str] = None


@router.post("/generate-image", response_model=ImageGenerationResponse)
async def generate_image(
    request: ImageGenerationRequest,
    current_user: User = Depends(require_active_user)
):
    """
    Generiert ein Bild mit Stable Diffusion (SDXL Lightning).
    
    Benötigt REPLICATE_API_TOKEN in .env.
    """
    image_service = get_image_generation_service()
    
    if not image_service.is_enabled():
        raise HTTPException(
            status_code=503,
            detail="Bild-Generierung nicht verfügbar. REPLICATE_API_TOKEN fehlt in .env"
        )
    
    # Optimiere Prompt für bessere Ergebnisse
    optimized_prompt = image_service.optimize_prompt(request.prompt)
    
    result = await image_service.generate_image(
        prompt=optimized_prompt,
        negative_prompt=request.negative_prompt,
        width=request.width,
        height=request.height
    )

    return ImageGenerationResponse(**result)


@router.post("/hailo-vision")
async def chat_hailo_vision(
    file: UploadFile = File(...),
    task: str = Form("detect"),  # detect|pose|segment
    model: Optional[str] = Form(None),
    confidence: float = Form(0.5),
    message: str = Form(""),
    session_id: Optional[int] = Form(None),
    current_user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    """
    Chat-integrierter Hailo-Vision-Endpunkt (issue #13).

    Ruft denselben HailoRPi5Client wie hailo_router.py's /hailo/vision/*
    Endpunkte auf, aber formatiert das Ergebnis serverseitig zum
    Anzeige-Text und persistiert (falls session_id gegeben) die User+
    Assistant-Nachricht selbst - der Client bekommt das fertige Ergebnis
    nur noch zur Anzeige, er kann nicht mehr bestimmen, was als
    "Assistant"-Antwort im Chat-Verlauf landet. hailo_router.py selbst
    bleibt unverändert - ein eigenständiger, Chat-unabhängiger Vision-Dienst.
    """
    from services.accelerators import AcceleratorDisabledError, require_hailo
    try:
        require_hailo()
    except AcceleratorDisabledError as e:
        raise HTTPException(status_code=503, detail=str(e))

    client = await get_rpi5_client()

    if client.status != RPi5Status.HEALTHY:
        raise HTTPException(
            status_code=503,
            detail=f"Hailo RPi5 API unavailable: {client.status.value}"
        )

    if not file.content_type.startswith('image/'):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type: {file.content_type}. Only images allowed."
        )

    content = await file.read()
    if len(content) > 10 * 1024 * 1024:  # 10MB limit
        raise HTTPException(status_code=413, detail="Image too large (max 10MB)")

    image_base64 = base64.b64encode(content).decode('utf-8')

    try:
        if task == "pose":
            model_name = model or "yolov8s_pose"
            result = await client.pose_estimation(image_base64=image_base64, model_name=model_name)
        elif task == "segment":
            model_name = model or "yolov5n_seg"
            result = await client.segmentation(image_base64=image_base64, model_name=model_name)
        else:
            model_name = model or "yolov8n"
            result = await client.detect_objects(
                image_base64=image_base64, model_name=model_name, confidence_threshold=confidence
            )
    except Exception as e:
        logger.error(f"Hailo vision error ({task}): {e}")
        raise HTTPException(status_code=500, detail=f"Hailo inference failed: {str(e)}")

    if result is None:
        raise HTTPException(status_code=504, detail="Inference timeout or RPi5 error")

    output = result.get("output")
    # Same shape the client used to format itself before this endpoint
    # existed (data.output if present, else a JSON dump) - kept identical
    # so the persisted assistant text matches what's actually shown.
    assistant_content = output if isinstance(output, str) else json.dumps(result, ensure_ascii=False, indent=2)
    user_content = message.strip() or f"Bildanalyse (Hailo {task}, {model_name})"

    if session_id:
        persist_chat_turn(db, session_id, current_user.id, user_content, assistant_content, model=f"hailo:{model_name}")

    return {
        "model": model_name,
        "task": task,
        "status": result.get("status", "unknown"),
        "output": output,
        "latency_ms": result.get("latency_ms"),
        "timestamp": result.get("timestamp"),
        "rpi5_status": client.status.value,
        "source": "hailo-rpi5",
    }
