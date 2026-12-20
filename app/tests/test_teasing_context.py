"""Contextual chat replies across both transports."""
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import USER, store  # noqa: F401
from api.models.mood_state import MoodHistoryEntry
from api.routers import chat, chat_streaming as router
from liara_engine.actions.local_reply import local_reply
from liara_engine.memory.mood_system import MoodSystem
from liara_engine.nlp.short_cues import MAIL_REPLY
from services.chat_stream import generator_stage as gen, persistence_stage as storage, prompt_stage


def user(message):
    return {"role": "user", "content": message}


def assistant(message):
    return {"role": "assistant", "content": message}


LOSS = user("Nach dem Datenverlust fehlen Dateien.")
TIP = assistant("Prüfe bitte das Backup-Protokoll.")
THREAD = [LOSS, TIP, user("Im Protokoll steht nichts."), assistant("Was steht in der Logdatei?")]


@pytest.mark.parametrize("history,kind", [
    ([LOSS, TIP], "backup_feedback"),
    (THREAD, "backup_feedback"),
    ([LOSS, user("Ich prüfe das Backup.")], "incident_context"),
    ([LOSS, assistant("Das war ein Scherz 😂")], "incident_context"),
    ([assistant("Das war ein Scherz 😂")], "playful_reply"),
    ([LOSS, TIP, user("Alle Dateien sind wieder da.")], "neutral"),
    ([LOSS, TIP, user("Alle Dateien sind wieder da."), assistant("Es gab Datenverlust.")], "neutral"),
    ([LOSS, TIP, assistant("Sind alle Dateien wieder da?")], "backup_feedback"),
    ([LOSS, TIP, assistant("Alle Dateien sind wieder da.")], "backup_feedback"),
    ([LOSS, user("Alle Dateien sind wieder da, aber eine Datei fehlt."), TIP], "backup_feedback"),
    ([user("Es gab Datenverlust, aber jetzt sind alle Dateien wieder da."), TIP], "neutral"),
    ([user("Kein Datenverlust."), TIP], "neutral"),
    ([user("„Es gab Datenverlust.“"), TIP], "neutral"),
    ([LOSS, TIP, user("Wie spät ist es?"), assistant("Zwölf Uhr.")], "neutral"),
    ([LOSS, TIP] + [assistant("Was steht im Protokoll?")] * 5, "neutral"),
    ([], "neutral"),
])
@pytest.mark.parametrize("message", ["Du spinnst 😂", "Du spinnst"])
def test_context(message, history, kind):
    assert MoodSystem.detect_interaction_type(message, history).value == kind
    if kind == "backup_feedback":
        reply = local_reply(message, history=history)
        assert reply.intent == kind and "mein" in reply.text.lower()
        assert "Vorschlag" in reply.text and reply.text.count("?") == 1
        assert "frustriert" not in reply.text


@pytest.mark.parametrize("message", [
    "Du spinnst 😂 Wie spät ist es?",
    "Du spinnst 😂 Bitte prüfe jetzt das Backup.",
    "Du spinnst 😂 Alle Dateien sind wieder da, aber eine Datei fehlt.",
    "Du spinnst 😂 Sind alle Dateien wieder da?",
    "Ich bin wegen des Datenverlusts wirklich frustriert. Hilf mir beim Wiederherstellen!",
    "Du spinnst 😂 Das war nur ein Scherz, alle Dateien sind wieder da. Prüfe das Backup.",
    "Notiz: Du spinnst 😂",
    "Sie sagte „Du spinnst 😂“",
])
def test_no_canned_reply_for_other_intents(message):
    assert local_reply(message, history=THREAD) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("message,expected,kind,fragment", [
    ("Das hast du ja großartig hinbekommen", "focused", "build_feedback", "Build ist fehlgeschlagen"),
    ("Das hast du ja großartig hinbekommen 🙄", "focused", "build_feedback", "Build ist fehlgeschlagen"),
    ("Er sagte: „Ich bin wütend.“", "neutral", "reported_emotion", "dass er wütend"),
    ("Du bist doch bestimmt traurig, oder?", "neutral", "assistant_feelings", "keine eigenen Gefühle"),
    ("Ich möchte jetzt Ruhe, keine Witze.", "calm", "request_pause", "lasse dich in Ruhe"),
    ("Das ist nicht schlecht", "neutral", "qualified_feedback", "gefällt dir daran"),
    ("Nicht, dass ich begeistert wäre", "neutral", "qualified_feedback", "daran ändern"),
    ("Hihi, du hast Post", "neutral", "mail_hint", "kein Postfach"),
    ("Hast du Post?", "neutral", "mail_hint", "kein Postfach"),
    ("Schau mal nach!", "neutral", "mail_hint", "nicht öffnen"),
    ("Jaja, alles bestens.", "neutral", "ambiguous_feedback", "inzwischen gelöst"),
    ("Jaja, alles bestens. 🙄", "neutral", "ambiguous_feedback", "noch etwas offen"),
    ("Du spinnst 😂", "calm", "backup_feedback", "Vorschlag"),
    ("Du spinnst", "calm", "backup_feedback", "Vorschlag"),
    ("Du spinnst 😂 Das war nur ein Scherz, alle Dateien sind wieder da.",
     "playful", "playful_reply", "Scherz"),
    ("Das war nur ein Scherz, alle Dateien sind wieder da.", "playful", "playful_reply", "Scherz"),
    ("Du spinnst 😂 Alle Dateien sind wieder da.", "neutral", "neutral", "Klarstellung"),
    ("Du spinnst 😂 Dein Backup-Tipp hilft mir nicht.", "calm", "negative_feedback", "lag ich daneben"),
    ("Ich bin wegen des Datenverlusts wirklich frustriert.", "calm", "incident_context", "Was fehlt"),
])
async def test_context_and_persistence_across_routes(store, stream, message, expected, kind, fragment):
    history = {
        "Das hast du ja großartig hinbekommen": [assistant("Der Build ist fehlgeschlagen.")],
        "Das hast du ja großartig hinbekommen 🙄": [assistant("Der Build ist fehlgeschlagen.")],
        "Ich möchte jetzt Ruhe, keine Witze.": [user("😂"), assistant("Ein Witz! 😂")] * 10,
        "Schau mal nach!": [user("Du hast Post"), assistant(MAIL_REPLY)],
        "Jaja, alles bestens.": [assistant("Der Build ist fehlgeschlagen.")],
        "Jaja, alles bestens. 🙄": [assistant("Der Build war erfolgreich.")],
    }.get(message, THREAD)
    store.execute(text("""INSERT INTO chat_messages(session_id, user_id, role, content, timestamp)
                          VALUES (42, 1, :role, :content, CURRENT_TIMESTAMP)"""), history)
    store.commit()
    kwargs = dict(message=message, session_id=42, turn_id=uuid4())
    with (
        patch.object(gen, "load_canonical_history", prompt_stage.load_canonical_history),
        patch.object(gen, "SessionLocal", storage.SessionLocal),
        patch.object(gen, "get_linep_provider") as model,
        patch.object(gen, "get_tool_executor") as executor,
        patch.object(router, "get_neo4j_service") as feedback,
        patch.object(chat, "_execute_tool_call_if_needed") as tools,
        patch("liara_engine.nlp.ollama_client.ask_liara") as normal_model,
    ):
        if stream:
            req = router.StreamChatRequest(**kwargs)
            with contextmanager(router.reserve_stream_turn)(req, USER, store):
                response = await router.stream_chat(req, USER, store)
                events = decode([line async for line in response.body_iterator])
            assert [e["type"] for e in events] == ["metadata", "content", "done", "persisted"]
            assert events[0]["mood"] == expected and not events[2]["action_executed"]
            answer = events[1]["text"]
        else:
            result = await chat.chat_with_liara(chat.ChatRequest(**kwargs), USER, store)
            assert result.mood == expected and result.intent == kind
            answer = result.response
        for service in (model, executor, feedback, tools, normal_model):
            service.assert_not_called()
    assert fragment in answer and "wiederhergestellt" not in answer
    assert store.query(MoodHistoryEntry).one().interaction_type == kind
    assert store.execute(text("SELECT content FROM chat_messages ORDER BY id")).scalars().all() == [
        *(row["content"] for row in history), message, answer]
