"""Calendar regression tests with fixed dates and an isolated SQLite database."""
import asyncio
from datetime import datetime
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.models.base_models import CalendarEvent, UserRole
from liara_engine.actions.intent_detector import IntentDetector


def details(text):
    with patch("liara_engine.actions.intent_detector.datetime") as clock:
        clock.now.return_value = datetime(2026, 12, 16, 12)
        return IntentDetector().extract_event_details(text)


@pytest.mark.parametrize("text, start, end", [
    ("Termin nächste Woche Montag um 10 Uhr für 30 Minuten", "21T10:00", "21T10:30"),
    ("Meeting Freitag um 14:30 für 2 Stunden", "18T14:30", "18T16:30"),
    ("Erinnere mich nächsten Mittwoch um 11", "23T11:00", "23T12:00"),
    ("Termin heute Morgen um 9", "16T09:00", "16T10:00"),
    ("Erinnere mich in 30 Minuten an den Anruf", "16T12:30", "16T13:30"),
    ("Termin Raum 12", "16T09:00", "16T10:00"),
    ("Termin morgen im Raum 12 um 11 Uhr", "17T11:00", "17T12:00"),
    ("Termin übermorgen um 23 Uhr für 1 Stunde und 30 Minuten", "18T23:00", "19T00:30"),
    ("Termin am 24.12.2026 von 22:30 bis 01:00", "24T22:30", "25T01:00"),
    ("Besprechung am 20.12. von 10 bis 12 Uhr", "20T10:00", "20T12:00"),
    ('Termin "Freitag" morgen um 10 Uhr', "17T10:00", "17T11:00"),
])
def test_event_time(text, start, end):
    result = details(text)
    assert result["start_time"] == "2026-12-" + start + ":00"
    assert result["end_time"] == "2026-12-" + end + ":00"


def test_timed_reminder_is_an_event():
    detector = IntentDetector()
    assert detector.detect("Erinnere mich in 30 Minuten an den Anruf") == "create_event"
    assert detector.detect("Erinnere mich an den Anruf") == "create_note"


def test_title_and_location_ignore_schedule():
    assert details("Meeting mit Thomas am Donnerstag um 14:30 Uhr")["title"] == "Thomas"
    assert details("Termin morgen um 10 Uhr für 30 Minuten")["title"] == "Termin"
    assert details("Termin nächste Woche Montag um 10 Uhr")["location"] is None
    assert details("Termin morgen um 10 Uhr in Raum 12")["location"] == "Raum 12"


@pytest.fixture(scope="module")
def calendar_modules():
    with patch.dict(sys.modules, {"core.dependencies": MagicMock(),
                                  "services.memory_integration": MagicMock()}):
        from api.routers import calendar_router
        from liara_engine.actions import action_executor
        yield calendar_router, action_executor


@pytest.fixture
def calendar(calendar_modules):
    router, actions = calendar_modules
    engine = create_engine("sqlite://")
    CalendarEvent.__table__.create(engine)
    with Session(engine) as db, patch.object(actions, "store_in_4d_memory"):
        yield router, actions.ActionExecutor(db), db
    engine.dispose()


@pytest.mark.parametrize("when", [
    "heute oder morgen", "Montag oder Dienstag", "um 14:75", "um 24 Uhr", "um 9 für 0 Minuten", "am 31.02.2027",
    "von 10 bis 10 Uhr", "um 10 oder um 11", "am Montag 24.12.2026",
])
def test_invalid_time_asks_before_writing(calendar, when):
    _, executor, db = calendar
    result = asyncio.run(executor.execute_create_event(details("Termin " + when), user_id=7))
    assert not result["success"] and result["needs_clarification"]
    assert db.query(CalendarEvent).count() == 0


def test_event_roundtrip(calendar):
    _, executor, db = calendar
    data = details('Erstelle einen Termin "Planung" nächste Woche Montag um 10 für 30 Minuten')
    result = asyncio.run(executor.execute_create_event(data, user_id=7))
    assert result["success"]
    event = db.query(CalendarEvent).one()
    assert (event.user_id, event.title) == (7, "Planung")
    assert event.start_time == datetime(2026, 12, 21, 10)
    assert event.end_time == datetime(2026, 12, 21, 10, 30)


def test_overlapping_workday(calendar):
    router, _, db = calendar
    user = SimpleNamespace(id=7, role=UserRole.USER)

    def add(day, start, end_day, end, owner=7):
        db.add(CalendarEvent(user_id=owner, title="Test", start_time=datetime(2026, 12, day, start),
                             end_time=datetime(2026, 12, end_day, end)))

    def slots():
        return router.get_free_slots("2026-12-16", "09:00", "18:00", 30, db, user)

    add(15, 23, 16, 10)
    add(16, 9, 16, 11)
    add(16, 17, 16, 19)
    add(16, 11, 16, 16, owner=8)
    assert slots()["free_slots"] == [{"start": "11:00", "end": "17:00", "duration_minutes": 360}]
    add(16, 0, 17, 0)
    assert slots()["total_free_minutes"] == 0
    with pytest.raises(HTTPException) as error:
        router.get_free_slots("2026-12-16", "18:00", "09:00", 30, db, user)
    assert error.value.status_code == 400
