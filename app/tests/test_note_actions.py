"""Personal note command and persistence regressions."""
import asyncio
import sys
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.models.base_models import Note
from api.schemas.note_schemas import NoteCreate, NoteUpdate
from liara_engine.actions.intent_detector import IntentDetector

detector = IntentDetector()


@pytest.mark.parametrize("text", [
    "Wie erstelle ich eine Notiz?", "Erstelle keine Notiz", "Bitte keine neue Notiz",
    "Erstelle eine Notiz?", "Erstelle ein Notebook", "Meine Notizen sind weg",
    "Erinnere mich nicht morgen", "Erstelle eine Notiz doch nicht", "Notiere nicht diesen Text", "Was bedeutet Notiz?", "Ich merke dir das an",
])
def test_no_note(text):
    assert detector.detect(text) is None


@pytest.mark.parametrize("text,body", [
    ("Notiz: Milch", "Milch"), ("Merke dir, dass es regnet", "es regnet"),
    ("Notier dir: C# und Issue #42", "C# und Issue #42"),
    ("Erinnere mich an den Anruf", "den Anruf"),
    ("Schreib mir auf: Wie spät ist es?", "Wie spät ist es?"),
    ("Lege eine Notiz an: Liste", "Liste"),
    ('Create a note "Title": body', "body"),
])
def test_body(text, body):
    assert detector.detect(text) == "create_note"
    assert detector.extract_note_details(text)["content"] == body


def test_metadata():
    text = "Erstelle eine angepinnte Notiz „Meeting morgen“: 14:30\nC# #42 Kategorie: Arbeit/Projekt X #Test #test #Büro"
    assert detector.detect(text) == "create_note"
    assert detector.extract_note_details(text) == {
        "title": "Meeting morgen", "content": "14:30\nC# #42",
        "category": "Arbeit/Projekt X", "tags": ["Test", "Büro"], "is_pinned": True,
    }


@pytest.mark.parametrize("data", [dict(title=" "), dict(content="<p>&nbsp;<br></p>")])
def test_validation(data):
    with pytest.raises(ValidationError):
        NoteCreate(**({"title": "Test", "content": "Text"} | data))
    with pytest.raises(ValidationError):
        NoteUpdate(**data)
    with pytest.raises(ValidationError):
        NoteUpdate(tags=None)
    assert NoteUpdate(category=None).model_dump(exclude_unset=True) == {"category": None}


def test_chat_round_trip():
    with patch.dict(sys.modules, {"services.memory_integration": MagicMock()}):
        from liara_engine.actions import action_executor
        engine = create_engine("sqlite://")
        Note.__table__.create(engine)
        with Session(engine) as db, patch.object(action_executor, "store_in_4d_memory"):
            executor = action_executor.ActionExecutor(db)

            def create(text):
                return asyncio.run(executor.execute_create_note(
                    dict(detector.extract_note_details(text), user_id=7, session_id=3)))

            def show(text):
                assert detector.detect(text) == "list_notes"
                return asyncio.run(executor.execute_list_notes(7, text))

            assert create("Neue Notiz: #Test")["needs_clarification"]
            assert db.query(Note).count() == 0
            saved = create('Erstelle eine angepinnte Notiz "Test": A < B\n<script> Kategorie: A/B #Test #Tag')
            note = db.get(Note, saved["note_id"])
            assert note.session_id == 3 and note.content == "A &lt; B<br>&lt;script&gt;"
            db.add_all(Note(title=str(i), content="<p>Hallo</p>", user_id=7) for i in range(11))
            db.add(Note(title="Fremd", content="Hallo", user_id=8))
            db.add(Note(title="Archiv", content="Hallo", user_id=7, is_archived=True))
            db.commit()
            result = show("Zeig mir meine Notizen")
            assert result["count"] == 12 and len(result["message"].splitlines()) == 11
            assert result["message"].splitlines()[1].startswith("📌 Test")
            assert "<p>" not in result["message"]
            assert show("Welche Notizen habe ich im Archiv?")["count"] == 1
            assert show("Zeige meine angepinnten Notizen")["count"] == 1
            assert show("Zeige meine Notizen #tag")["count"] == 1
            assert show("Zeige meine Notizen Kategorie: A")["count"] == 1
            assert show("Suche in meinen Notizen nach Hallo")["count"] == 11
            assert show("Suche in meinen Notizen nach Fremd")["count"] == 0
        engine.dispose()


def test_tag_query():
    from api.models.note_filters import has_note_tag
    engine = create_engine("sqlite://")
    Note.__table__.create(engine)
    with Session(engine) as db:
        db.add_all(Note(title="T", user_id=1, content="A", tags=tags)
                   for tags in (["A", "B"], ["AB"], ["B"], []))
        assert db.query(Note).filter(has_note_tag(db, "#b")).count() == 2
    engine.dispose()


def test_tags_before_category():
    data = detector.extract_note_details("Notiz: 'Titel': Inhalt #Team Kategorie: Büro")
    assert data["title"] == "Titel" and data["content"] == "Inhalt"
    assert data["tags"] == ["Team"] and data["category"] == "Büro"


@pytest.mark.parametrize("message", [
    "Erstelle eine Notiz zu einem Bild", "Zeig mir meine Notizen",
    "Erstelle keine Notiz", "Wie erstelle ich eine Notiz?",
    "Notiz: Zeichne eine Katze", "Erstelle eine Aufgabe: Foto bearbeiten",
])
def test_no_image_for_productivity(message):
    assert not detector.is_image_request(message, detector.detect(message))


def test_explicit_picture():
    message = "Erstelle ein Bild von einem Baum"
    assert detector.is_image_request(message, detector.detect(message))
