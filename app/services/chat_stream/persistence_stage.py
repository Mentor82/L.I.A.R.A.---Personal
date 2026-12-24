"""
Turn Persistence Stage (Issue #23)
==================================
Handles atomic database persistence for user messages, canonical history,
assistant turns, 4D memory integration, and Neo4j concept relations under the session lock.
"""

import json
import logging
import threading
from datetime import datetime, timezone
from typing import Optional, Dict, Any, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import text

from core.database import SessionLocal
from services.memory_integration import store_in_4d_memory, store_message_with_concepts
from services.neo4j_service import get_neo4j_service

logger = logging.getLogger(__name__)


def persist_user_turn_under_lock(
    user_id: int,
    session_id: int,
    message: str,
    model: str,
    mood_snapshot: Dict[str, Any],
    memory_enabled: bool = True,
    used_tools: bool = False
) -> Optional[int]:
    """
    Persists the incoming user turn message and triggers 4D memory integration.
    Must be called under the acquired session lock to ensure strict ordering.
    """
    db = SessionLocal()
    user_message_id = None
    try:
        message_insert = text("""
            INSERT INTO chat_messages 
                (user_id, session_id, role, content, model, mood, timestamp)
            VALUES 
                (:user_id, :session_id, 'user', :content, :model, :mood, CURRENT_TIMESTAMP)
            RETURNING id
        """)
        result = db.execute(message_insert, {
            'user_id': user_id,
            'session_id': session_id,
            'content': message,
            'model': model,
            'mood': mood_snapshot.get("mood", "neutral")
        })
        user_message_id = result.scalar()
        db.commit()

        db.execute(text("""
            UPDATE chat_sessions 
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = :session_id
        """), {'session_id': session_id})
        db.commit()

        logger.info(f"Persisted user message {user_message_id} in session {session_id}")

        if memory_enabled and user_message_id:
            _remember_user(user_id, session_id, user_message_id, message, model, mood_snapshot)
        return user_message_id
    except Exception as e:
        logger.error(f"Failed to persist user turn in session {session_id}: {e}")
        return None
    finally:
        db.close()


def load_structured_session_state(session_id: int):
    """Lädt den zuletzt persistierten Structured-Context-State einer Session.
    Gibt None zurück, wenn noch nie kompaktiert wurde (leere Session,
    frisch angelegte Session) oder bei jedem DB-Fehler - der Aufrufer
    behandelt None gleichwertig zu einem frischen, leeren State."""
    from services.context.structured_compactor import StructuredSessionState

    db = SessionLocal()
    try:
        row = db.execute(
            text("SELECT structured_state FROM chat_sessions WHERE id = :session_id"),
            {'session_id': session_id}
        ).first()
        if not row or not row.structured_state:
            return None
        return StructuredSessionState.from_dict(json.loads(row.structured_state))
    except Exception as e:
        logger.error(f"Failed to load structured_state for session {session_id}: {e}")
        return None
    finally:
        db.close()


def persist_structured_session_state(session_id: int, state) -> bool:
    """Schreibt den Structured-Context-State zurück. Best effort - ein
    Fehlschlag hier darf nie einen Chat-Turn scheitern lassen, deshalb wird
    hier nichts geraised, nur geloggt."""
    db = SessionLocal()
    try:
        db.execute(
            text("UPDATE chat_sessions SET structured_state = :state WHERE id = :session_id"),
            {'state': json.dumps(state.to_dict(), ensure_ascii=False), 'session_id': session_id}
        )
        db.commit()
        return True
    except Exception as e:
        logger.error(f"Failed to persist structured_state for session {session_id}: {e}")
        db.rollback()
        return False
    finally:
        db.close()


def persist_assistant_turn(
    user_id: Optional[int],
    session_id: Optional[int],
    full_response_text: str,
    full_thinking_text: Optional[str],
    model: str,
    mood_snapshot: Dict[str, Any],
    tokens: Optional[Dict[str, Any]] = None,
    tasks: Optional[list] = None,
    user_message_id: Optional[int] = None,
    personality: Optional[str] = None,
    memory_enabled: bool = True,
    used_tools: bool = False,
    interrupted: bool = False
) -> Optional[int]:
    """
    Persists the completed or interrupted assistant turn message and updates Neo4j relationships.

    Returns the new chat_messages.id on success (truthy, usable by callers that
    only check success) or None on failure - lets the SSE 'persisted' event
    also carry the real message id (needed client-side to later PATCH a
    <tasks> checklist item's done-state on this exact message).
    """
    if user_id is None or session_id is None:
        return None

    db = SessionLocal()
    try:
        tokens_json = json.dumps(tokens) if tokens else None
        tasks_json = json.dumps(tasks) if tasks else None
        try:
            insert_result = db.execute(text("""
                INSERT INTO chat_messages
                    (user_id, session_id, role, content, model, mood, thinking, tokens, tasks, timestamp)
                VALUES
                    (:user_id, :session_id, 'assistant', :content, :model, :mood, :thinking, :tokens, :tasks, CURRENT_TIMESTAMP)
                RETURNING id
            """), {
                'user_id': user_id,
                'session_id': session_id,
                'content': full_response_text,
                'model': f"{model} (interrupted)" if interrupted else model,
                'mood': mood_snapshot.get("mood", "neutral"),
                'thinking': full_thinking_text or None,
                'tokens': tokens_json,
                'tasks': tasks_json
            })
        except Exception:
            db.rollback()
            insert_result = db.execute(text("""
                INSERT INTO chat_messages
                    (user_id, session_id, role, content, model, mood, thinking, timestamp)
                VALUES
                    (:user_id, :session_id, 'assistant', :content, :model, :mood, :thinking, CURRENT_TIMESTAMP)
                RETURNING id
            """), {
                'user_id': user_id,
                'session_id': session_id,
                'content': full_response_text,
                'model': f"{model} (interrupted)" if interrupted else model,
                'mood': mood_snapshot.get("mood", "neutral"),
                'thinking': full_thinking_text or None
            })
        assistant_message_id = insert_result.scalar()
        db.commit()

        db.execute(text("""
            UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = :session_id
        """), {'session_id': session_id})
        db.commit()

        if memory_enabled and assistant_message_id:
            _remember_assistant(user_id, session_id, user_message_id, assistant_message_id, full_response_text, model, mood_snapshot, personality, used_tools, interrupted)
        return assistant_message_id
    except Exception as e:
        logger.error(f"Assistant message persistence failed: {e}")
        return None
    finally:
        db.close()


def _remember_user(user_id, session_id, user_message_id, message, model, mood_snapshot):
    try:
        store_message_with_concepts(
            user_id=user_id,
            message_id=user_message_id,
            content=message,
            role='user',
            timestamp=datetime.now(timezone.utc),
            session_id=session_id
        )
    except Exception as e:
        logger.error(f"Concept extraction failed: {e}")

    def store_memory_async(u_id, m_id, s_id, c_mood, e_level):
        db_async = SessionLocal()
        try:
            store_in_4d_memory(
                db=db_async,
                user_id=u_id,
                content_type='message',
                content_id=m_id,
                content_text=message,
                session_id=s_id,
                mood=c_mood,
                energy_level=e_level,
                additional_context={'model': model}
            )
        except Exception as ex:
            logger.error(f"4D Memory async storage failed: {ex}")
        finally:
            db_async.close()

    threading.Thread(
        target=store_memory_async,
        args=(user_id, user_message_id, session_id, mood_snapshot.get("mood", "neutral"), mood_snapshot.get("intensity", 1.0)),
        daemon=True
    ).start()


def _remember_assistant(user_id, session_id, user_message_id, assistant_message_id, full_response_text, model, mood_snapshot, personality, used_tools, interrupted):
    try:
        store_message_with_concepts(
            user_id=user_id,
            message_id=assistant_message_id,
            content=full_response_text,
            role='assistant',
            timestamp=datetime.now(timezone.utc),
            session_id=session_id
        )
    except Exception as e:
        logger.error(f"Assistant concept storage failed: {e}")

    if user_message_id:
        try:
            get_neo4j_service().create_relationship(
                source_type='Message', source_id=user_message_id,
                target_type='Message', target_id=assistant_message_id,
                relation_type='RESULTED_IN', user_id=user_id,
                properties={
                    'personality': personality,
                    'mood': mood_snapshot.get("mood", "neutral"),
                    'model': model,
                    'used_tools': used_tools,
                    'interrupted': interrupted,
                }
            )
        except Exception as e:
            logger.error(f"RESULTED_IN relationship failed: {e}")


class DuplicateTurn(Exception):
    """Another writer already committed this turn."""


def persist_local_turn(mood_system, interaction, intensity, turn_key, message, answer,
                       *, user_message_id=None, memory_enabled=False, personality=None, model="local"):
    """Record a keyed local response atomically across both chat transports."""
    user_id, session_id = mood_system.user_id, mood_system.session_id
    inserted_user = user_message_id is None
    with SessionLocal() as db, db.begin():
        owner = db.execute(text(
            "SELECT id FROM chat_sessions WHERE id=:sid AND user_id=:uid"
        ), {"sid": session_id, "uid": user_id}).first()
        if owner is None:
            raise LookupError("Chat session not found")
        target, applied = mood_system.stage_mood(db, interaction, intensity, turn_key)
        if not applied:
            raise DuplicateTurn(turn_key)

        def insert(role, content):
            return db.execute(text("""
                INSERT INTO chat_messages (user_id, session_id, role, content, model, mood, timestamp)
                VALUES (:uid, :sid, :role, :content, :model, :mood, CURRENT_TIMESTAMP)
                RETURNING id
            """), dict(uid=user_id, sid=session_id, role=role, content=content, model=model, mood=target.value)).scalar_one()

        if inserted_user:
            user_message_id = insert("user", message)
        assistant_id = insert("assistant", answer)
        db.execute(text("UPDATE chat_sessions SET updated_at=CURRENT_TIMESTAMP WHERE id=:sid"),
                   {"sid": session_id})

    mood_system.last_update_applied = True
    if memory_enabled:
        snapshot = {"mood": target.value, "intensity": intensity}
        try:
            if inserted_user:
                _remember_user(user_id, session_id, user_message_id, message, model, snapshot)
            _remember_assistant(user_id, session_id, user_message_id, assistant_id, answer,
                                model, snapshot, personality, False, False)
        except Exception:
            logger.exception("Memory processing failed after committed local turn")
    return assistant_id, target
