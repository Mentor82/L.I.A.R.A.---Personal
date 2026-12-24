"""
Action Executor
Führt erkannte Aktionen aus (Calendar, Tasks, Notes)
"""

from typing import Dict, Optional
import logging
from datetime import datetime
from html import escape
import re
from .note_intent import split_metadata
from api.schemas.note_schemas import note_text
from .task_intent import task_filters
from api.models.base_models import Task, CalendarEvent, Note
from services.memory_integration import store_in_4d_memory

logger = logging.getLogger(__name__)


class ActionExecutor:
    """Führt Aktionen basierend auf Intents aus"""
    
    def __init__(self, db_session):
        self.db = db_session
    
    async def execute_create_event(self, details: Dict, user_id: int = 1) -> Dict:
        """
        Erstellt einen Kalender-Event mit SQLAlchemy ORM
        
        Returns:
            Erfolgs-Info mit Event-ID
        """
        try:
            start_dt = datetime.fromisoformat(details.get("start_time") or "")
            end_dt = datetime.fromisoformat(details.get("end_time") or "")
            if end_dt <= start_dt:
                raise ValueError("Invalid event interval")
        except (TypeError, ValueError):
            return {
                "success": False, "action": "create_event", "needs_clarification": True,
                "message": "Ich habe keinen Termin angelegt. Welches Datum, welche Uhrzeit "
                           "und welche Dauer meinst du?",
            }

        try:
            event = CalendarEvent(
                title=details.get('title', 'Neuer Termin'),
                description=details.get('description', ''),
                start_time=start_dt,
                end_time=end_dt,
                location=details.get('location'),
                event_type=details.get('event_type', 'meeting'),
                user_id=details.get('user_id', user_id)
            )
            
            self.db.add(event)
            self.db.commit()
            self.db.refresh(event)
            
            logger.info(f"Created calendar event #{event.id}: {event.title}")
            
            # 🌌 Store in 4D Memory System
            try:
                store_in_4d_memory(
                    db=self.db,
                    user_id=event.user_id,
                    content_type='event',
                    content_id=event.id,
                    content_text=f"{event.title}. {event.description or ''} Ort: {event.location or 'Nicht angegeben'}",
                    additional_context={
                        'event_type': event.event_type,
                        'location': event.location,
                        'start_time': str(event.start_time),
                        'end_time': str(event.end_time)
                    }
                )
                logger.info(f"Event #{event.id} stored in 4D Memory")
            except Exception as e:
                logger.warning(f"Failed to store event in 4D Memory: {e}")
            
            # Relative Zeit (morgen, heute, etc.)
            day_diff = (start_dt.date() - datetime.now().date()).days
            if day_diff == 0:
                day_name = "heute"
            elif day_diff == 1:
                day_name = "morgen"
            elif day_diff == 2:
                day_name = "übermorgen"
            else:
                day_name = f"am {start_dt.strftime('%d.%m.')}"
            
            # Baue schöne Bestätigungsnachricht
            location_part = f" in {event.location}" if event.location else ""
            message = f"✅ Ich habe dir {day_name} um {start_dt.strftime('%H:%M')} Uhr einen Termin \"{event.title}\"{location_part} erstellt."
            
            return {
                'success': True,
                'action': 'create_event',
                'event_id': event.id,
                'title': event.title,
                'start_time': str(event.start_time),
                'location': event.location,
                'message': message
            }
            
        except Exception as e:
            logger.error(f"Failed to create event: {e}")
            self.db.rollback()
            return {
                'success': False,
                'action': 'create_event',
                'error': str(e),
                'message': f"❌ Fehler beim Erstellen des Termins: {str(e)}"
            }
    
    async def execute_create_task(self, details: Dict, user_id: int = 1) -> Dict:
        """
        Erstellt eine Task mit SQLAlchemy ORM
        
        Returns:
            Erfolgs-Info mit Task-ID
        """
        if details.get("clarification"):
            return {"success": False, "action": "create_task", "needs_clarification": True,
                    "message": "Ich habe keine Aufgabe angelegt. " + details["clarification"]}
        try:
            task = Task(
                due_date=details.get("due_date"),
                title=details.get('title', 'Neue Aufgabe'),
                description=details.get('description', ''),
                priority=details.get('priority', 'medium'),
                tags=details.get('tags', []),
                completed=False,
                user_id=details.get('user_id', user_id)
            )
            
            self.db.add(task)
            self.db.commit()
            self.db.refresh(task)
            
            logger.info(f"Created task #{task.id}: {task.title}")
            
            # 🌌 Store in 4D Memory System
            try:
                store_in_4d_memory(
                    db=self.db,
                    user_id=task.user_id,
                    content_type='task',
                    content_id=task.id,
                    content_text=f"{task.title}. {task.description or ''}",
                    additional_context={
                        'priority': task.priority,
                        'tags': task.tags,
                        'due_date': task.due_date.isoformat() if task.due_date else None,
                        'completed': task.completed
                    }
                )
                logger.info(f"Task #{task.id} stored in 4D Memory")
            except Exception as e:
                logger.warning(f"Failed to store task in 4D Memory: {e}")
            
            # Priority mit Emoji
            priority_map = {
                'high': ('🔴', 'Hohe'),
                'medium': ('🟡', 'Mittlere'),
                'low': ('🟢', 'Niedrige')
            }
            priority_emoji, priority_name = priority_map.get(task.priority, priority_map["medium"])
            message = f'✅ Aufgabe „{task.title}“ erstellt. {priority_emoji} {priority_name} Priorität.'
            if task.due_date:
                message += task.due_date.strftime(" Fällig am %d.%m.%Y um %H:%M Uhr.")
            if task.tags:
                message += " " + " ".join("#" + tag for tag in task.tags)
            return {
                "success": True, "action": "create_task", "task_id": task.id,
                "title": task.title, "priority": task.priority, "tags": task.tags,
                "due_date": task.due_date.isoformat() if task.due_date else None,
                "message": message,
            }
        except Exception as e:
            logger.error(f"Failed to create task: {e}")
            self.db.rollback()
            return {
                'success': False,
                'action': 'create_task',
                'error': str(e),
                'message': f"❌ Fehler beim Erstellen der Aufgabe: {str(e)}"
            }
    
    async def execute_create_note(self, details: Dict, user_id: int = 1) -> Dict:
        """
        Erstellt eine Notiz mit SQLAlchemy ORM
        
        Returns:
            Erfolgs-Info mit Note-ID
        """
        body = (details.get("content") or "").strip()
        if details.get("clarification") or not body:
            return dict(success=False, needs_clarification=True, action="create_note",
                        message=details.get("clarification") or "Was soll ich festhalten?")
        try:
            note = Note(
                title=details.get("title") or body[:80],
                content=escape(body, quote=False).replace("\n", "<br>"),
                category=details.get("category"),
                tags=details.get("tags", []),
                is_pinned=details.get("is_pinned", False),
                is_archived=False,
                user_id=details.get('user_id', user_id),
                session_id=details.get('session_id')
            )
            
            self.db.add(note)
            self.db.commit()
            self.db.refresh(note)
            
            logger.info("Created note #%s", note.id)
            
            # 🌌 Store in 4D Memory System
            try:
                store_in_4d_memory(
                    db=self.db,
                    user_id=note.user_id,
                    content_type='note',
                    content_id=note.id,
                    content_text=f"{note.title}. {body}",
                    additional_context={
                        'category': note.category,
                        'tags': note.tags,
                        'is_pinned': note.is_pinned
                    }
                )
                logger.info(f"Note #{note.id} stored in 4D Memory")
            except Exception as e:
                logger.warning(f"Failed to store note in 4D Memory: {e}")
            
            category_part = f" in Kategorie \"{note.category}\"" if note.category else ""
            
            return {
                'success': True,
                'action': 'create_note',
                'note_id': note.id,
                'title': note.title,
                'message': f"✅ Notiz \"{note.title}\" wurde gespeichert{category_part}!"
            }
            
        except Exception as e:
            logger.error(f"Failed to create note: {e}")
            self.db.rollback()
            return {
                'success': False,
                'action': 'create_note',
                'error': str(e),
                'message': f"❌ Fehler beim Erstellen der Notiz: {str(e)}"
            }
    
    async def execute_list_tasks(self, user_id: int, message: str = "") -> Dict:
        """Count all matching tasks, showing a bounded preview per status."""
        try:
            return self._task_summary(user_id, message)
        except Exception:
            logger.exception("Failed to list tasks")
            return {"success": False, "action": "list_tasks", "message": "Aufgaben konnten nicht geladen werden."}

    def _task_summary(self, user_id, message):
        filters = task_filters(message, datetime.now())
        query = self.db.query(Task).filter(Task.user_id == user_id)
        if "since" in filters:
            query = query.filter(Task.due_date >= filters["since"])
        if "before" in filters:
            query = query.filter(Task.due_date < filters["before"])
        counts = {"pending": 0, "completed": 0}
        lines = []
        for done, key, label, limit in ((False, "pending", "Offen", 10), (True, "completed", "Erledigt", 5)):
            if filters.get("completed", done) != done:
                continue
            group = query.filter(Task.completed == done)
            count = counts[key] = group.count()
            if not count:
                continue
            lines.append(f"{label} ({count})")
            rows = group.order_by(Task.due_date.asc().nullslast(), Task.id.desc()).limit(limit)
            for task in rows:
                due = task.due_date.strftime(" · %d.%m.%Y %H:%M") if task.due_date else ""
                lines.append(f"• {task.title}{due}")
            if count > limit:
                lines.append(f"… und {count - limit} weitere")
        return {"success": True, "action": "list_tasks", "count": sum(counts.values()), **counts,
                "message": "\n".join(lines) or "Keine passenden Aufgaben gefunden."}

    async def execute_list_events(self, user_id: int) -> Dict:
        """Liste alle Events des Users"""
        try:
            from datetime import datetime, timedelta
            now = datetime.now()
            week_later = now + timedelta(days=7)
            
            events = self.db.query(CalendarEvent).filter(
                CalendarEvent.user_id == user_id,
                CalendarEvent.start_time >= now
            ).order_by(CalendarEvent.start_time.asc()).limit(10).all()
            
            if not events:
                return {
                    'success': True,
                    'action': 'list_events',
                    'count': 0,
                    'message': "📅 Keine anstehenden Termine gefunden."
                }
            
            lines = ["📅 **Deine anstehenden Termine:**\n"]
            for event in events:
                start = event.start_time.strftime("%d.%m. %H:%M")
                type_emoji = {'meeting': '🤝', 'reminder': '⏰', 'appointment': '📌'}.get(event.event_type, '📅')
                lines.append(f"{type_emoji} {start} - {event.title}")
                if event.location:
                    lines.append(f"   📍 {event.location}")
            
            return {
                'success': True,
                'action': 'list_events',
                'count': len(events),
                'message': '\n'.join(lines)
            }
            
        except Exception as e:
            logger.error(f"Failed to list events: {e}")
            return {
                'success': False,
                'action': 'list_events',
                'error': str(e),
                'message': f"❌ Fehler beim Laden der Termine: {str(e)}"
            }
    
    async def execute_list_notes(self, user_id: int, message: str = "") -> Dict:
        """Show up to ten matching notes in the same order as the notes view."""
        try:
            request, category, tags = split_metadata(message.strip())
            command, _, term = request.casefold().partition(" nach ")
            term = term.strip(' "?„“')
            archived = bool(re.search(r"\barchiv(?:ierte[nr]?)?\b", command))
            query = self.db.query(Note).filter(Note.user_id == user_id, Note.is_archived == archived)
            if "angepinnt" in command:
                query = query.filter(Note.is_pinned.is_(True))
            if category:
                query = query.filter((Note.category == category) |
                                     Note.category.startswith(category + "/", autoescape=True))
            query = query.order_by(Note.is_pinned.desc(), Note.updated_at.desc(), Note.id.desc())
            # JSON tag membership differs across SQLite and PostgreSQL.
            required = {tag.casefold() for tag in tags}
            filtered = bool(required or term)
            count = 0 if filtered else query.count()
            rows = query.yield_per(100) if filtered else query.limit(10)
            lines = []
            for note in rows:
                labels = {tag.casefold() for tag in note.tags or []}
                if not required.issubset(labels):
                    continue
                text = note_text(note.content)
                if term and term not in " ".join([note.title.casefold(), text.casefold(), *labels]):
                    continue
                if filtered:
                    count += 1
                if len(lines) < 10:
                    preview = text[:80] + ("…" if len(text) > 80 else "")
                    prefix = "📌 " if note.is_pinned else ""
                    lines.append(f"{prefix}{note.title}" + (f" – {preview}" if text != note.title else ""))
            heading = "Archivierte Notizen" if archived else "Deine Notizen"
            if count > len(lines):
                heading += f" (erste {len(lines)} von {count})"
            result = "\n".join([heading, *lines]) if lines else "Keine Notizen gefunden."
            return dict(success=True, action="list_notes", count=count, message="📝 " + result)
        except Exception as e:
            logger.error(f"Failed to list notes: {e}")
            return {
                'success': False,
                'action': 'list_notes',
                'error': str(e),
                'message': f"❌ Fehler beim Laden der Notizen: {str(e)}"
            }
