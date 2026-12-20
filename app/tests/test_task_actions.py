"""Personal chat task recognition and database round trips."""
import asyncio
from datetime import datetime
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.models.base_models import Task, UserRole
from api.schemas.task_schemas import TaskCreate, TaskUpdate, TaskResponse
from liara_engine.actions.intent_detector import IntentDetector
from liara_engine.actions.task_intent import task_details, task_intent

NOW = datetime(2026, 12, 16, 11, 0)


@pytest.mark.parametrize("message", [
    "Wie erstelle ich eine Aufgabe?", "Erstelle keine Aufgabe", "Bitte keine neue Aufgabe",
    "Erstelle eine Aufgabe nicht anlegen", "Was muss ich beachten?", "Ich muss noch einkaufen",
    "Die neue Aufgabe ist schwer", "Ich will machen, was ich will", "update_task_checklist",
    "Erstelle eine Aufgabenbeschreibung", "Erstelle eine Aufgabe?", "Meine Aufgabenstellung",
])
def test_not_a_task_request(message):
    assert IntentDetector().detect(message) is None


@pytest.mark.parametrize("message,title,priority,due", [
    ("Erstelle eine Aufgabe: Milch kaufen bis morgen um 18 Uhr #Einkaufen", "Milch kaufen", "medium", "17T18:00"),
    ('Erstelle Aufgabe "Meeting vorbereiten" bis morgen', "Meeting vorbereiten", "medium", "17T23:59"),
    ("Erstelle eine unwichtige Aufgabe: Blumen kaufen", "Blumen kaufen", "low", None),
    ("Lege eine Aufgabe an: Buch lesen bis Freitag", "Buch lesen", "medium", "18T23:59"),
    ("Neue Aufgabe: Papier kaufen - unwichtig", "Papier kaufen", "low", None),
    ("To-do: Einkaufen am 20.12.2026 um 15:45 mit hoher Priorität", "Einkaufen", "high", "20T15:45"),
    ("Erstelle eine dringende Aufgabe „Morgen planen“ bis nächste Woche Montag", "Morgen planen", "high", "21T23:59"),
    ("Aufgabe: Ofen ausstellen in 30 Minuten", "Ofen ausstellen", "medium", "16T11:30"),
    ("Bitte erstelle mir eine Aufgabe: Brief schreiben bis 14 Uhr", "Brief schreiben", "medium", "16T14:00"),
    ("Neue Aufgabe: Schlüssel suchen #privat #privat", "Schlüssel suchen", "medium", None),
])
def test_task_requests(message, title, priority, due):
    assert task_intent(message) == IntentDetector().detect(message) == "create_task"
    result = task_details(message, NOW)
    assert result["title"] == title
    assert result["priority"] == priority
    assert result["due_date"] == (datetime.fromisoformat("2026-12-" + due) if due else None)


@pytest.fixture(scope="module")
def modules():
    with patch.dict(sys.modules, {"core.dependencies": MagicMock(),
                                  "services.memory_integration": MagicMock()}):
        from api.routers import tasks_router
        from liara_engine.actions import action_executor
        yield tasks_router, action_executor


@pytest.fixture
def tasks(modules):
    router, actions = modules
    engine = create_engine("sqlite://")
    Task.__table__.create(engine)
    with Session(engine) as db, patch.object(actions, "store_in_4d_memory"):
        yield router, actions.ActionExecutor(db), db
    engine.dispose()


@pytest.mark.parametrize("text", [
    "Erstelle eine Aufgabe", "Aufgabe: Test bis morgen um 14:75", "Aufgabe: Test bis 31.02.2027",
    "Neue Aufgabe: bis morgen", "To-do: Test bis Montag oder Dienstag", "Aufgabe: A bis 13.04.27",
])
def test_clarify_invalid_requests(tasks, text):
    _, executor, db = tasks
    result = asyncio.run(executor.execute_create_task(task_details(text, NOW), user_id=7))
    assert result["needs_clarification"] and not result["success"]
    assert db.query(Task).count() == 0


def test_task_roundtrip_and_list_filters(tasks):
    router, executor, db = tasks
    user = SimpleNamespace(id=7, role=UserRole.USER)
    text = 'Erstelle eine Aufgabe "Bericht senden" bis morgen um 12:15 #Arbeit #post #post'
    with patch("liara_engine.actions.intent_detector.datetime") as clock:
        clock.now.return_value = NOW
        details = IntentDetector().extract_task_details(text)
    result = asyncio.run(executor.execute_create_task(dict(details, user_id=user.id)))
    assert result["success"] and "17.12.2026 um 12:15" in result["message"]
    row = db.query(Task).one()
    assert TaskResponse.model_validate(row).tags == ["Arbeit", "post"]
    assert row.user_id == 7 and row.due_date == datetime(2026, 12, 17, 12, 15)
    db.add(Task(user_id=8, title="Andere Person", due_date=row.due_date))
    db.add_all(Task(user_id=7, title=f"Eintrag {i}", completed=True) for i in range(25))
    db.commit()

    def ask(message):
        assert IntentDetector().detect(message) == "list_tasks"
        with patch("liara_engine.actions.action_executor.datetime") as clock:
            clock.now.return_value = NOW
            return asyncio.run(executor.execute_list_tasks(7, message))

    assert ask("Zeige meine Aufgaben")["count"] == 26
    assert ask("Welche Aufgaben sind erledigt?")["count"] == 25
    assert ask("Was muss ich heute erledigen?")["count"] == 0
    assert ask("Welche Aufgaben sind morgen fällig?")["count"] == 1
    assert ask("Zeig mir meine offenen Aufgaben")["count"] == 1
    router.complete_task(row.id, db, user)
    assert ask("Zeige alle offenen Aufgaben")["count"] == 0
    router.uncomplete_task(row.id, db, user)
    router.update_task(row.id, TaskUpdate(due_date=None, title="  Versand  "), db, user)
    assert row.due_date is None and row.title == "Versand"
    router.delete_task(row.id, db, user)
    assert ask("Welche Aufgaben sind offen?")["count"] == 0


@pytest.mark.parametrize("schema", [TaskCreate, TaskUpdate])
def test_blank_title(schema):
    with pytest.raises(ValidationError):
        schema(title="   ")


def test_description_and_issue_number():
    details = task_details("Neue Aufgabe: Issue #32 prüfen #Arbeit Beschreibung: Bericht bis Freitag lesen", NOW)
    assert details["title"] == "Issue #32 prüfen"
    assert details["tags"] == ["Arbeit"]
    assert details["description"] == "Bericht bis Freitag lesen"
    assert details["due_date"] is None


def test_tool_rejects_bad_deadline_before_write():
    from services.productivity_tools import _execute_create_task
    factory = MagicMock()
    result = _execute_create_task(7, {"title": "Test", "due_date": "2027-02-31"}, factory)
    assert "error" in result
    factory.assert_not_called()


def test_daily_priority_and_overdue(tasks):
    router, _, db = tasks
    user = SimpleNamespace(id=7, role=UserRole.USER)
    for priority in ["medium", "low", "high"]:
        db.add(Task(user_id=7, title=priority, priority=priority, due_date=datetime(2020, 1, 1)))
    db.commit()
    rows = router.get_daily_tasks(db, user)["tasks"]
    assert [row.priority for row in rows] == ["high", "medium", "low"]
