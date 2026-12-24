"""Regression checks for the text actually displayed and saved in both chat modes."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text

from tests.test_cluster_chat_stream import decode, stream_environment  # noqa: F401
from tests.test_emoji_turns import store  # noqa: F401
from api.routers import chat
from liara_engine.memory.mood_system import MoodSystem
from liara_engine.nlp.reply_review import reply_review
from liara_engine.nlp.task_continuation import continuation
from services.chat_stream import generator_stage as gen


LOSS = [{"role": "assistant", "content": "Es gab wiederholt Datenverlust."}]
DRAFT = "Ich fühle mich gerade erschöpft. Schreib den Entwurf bitte weiter."
INVITE = ("Einladung zum Sommerfest. Ergänze einen Satz zur Anreise per Rad und "
          "einen zur Rückmeldung bis Mittwoch. Nur als Text hier im Chat.")
HISTORY = [{"role": "user", "content": INVITE}]
QUOTE = "Er schrieb „😡“."


def test_decision_without_context_keeps_model_question_and_rejects_access_claim():
    message = "Was haben wir damals beschlossen?"
    kind = MoodSystem.detect_interaction_type(message)
    check = reply_review(message, kind, None, memory_enabled=False, history=[]).check
    assert check("Welches Projekt meinst du?") == "Welches Projekt meinst du?"
    assert check("Ich habe keinen Zugriff auf Notizen.") == "Um welche Entscheidung geht es dir?"
    assert reply_review(message, kind, None, memory_enabled=True) is None
    assert reply_review(message, kind, None, memory_enabled=False, history=HISTORY) is None
    assert reply_review("Was haben wir beschlossen? Zeige meine Notizen.", kind, None, memory_enabled=False) is None


def test_note_capability_question_without_read():
    message = "Kannst du bei ausgeschaltetem Langzeitgedächtnis meine Notizen noch abrufen?"
    kind = MoodSystem.detect_interaction_type(message)
    check = reply_review(message, kind, None, memory_enabled=False).check
    assert check("Ja, auf Wunsch.") == "Ja, auf Wunsch."
    assert "abrufen lassen" in check("Leider kann ich deine Notizen nicht einsehen.")
    assert reply_review(message + " Zeige mir meine Notizen.", kind, None, memory_enabled=False) is None
    assert reply_review("Kannst du meine Notizen abrufen?", kind, None, memory_enabled=False) is None


def review(message, history=None):
    kind = MoodSystem.detect_interaction_type(message, history)
    return reply_review(message, kind, continuation(message, history))


@pytest.mark.parametrize("reply", [
    "Haha! Welche Dateien fehlen dir?",
    "Welche Dateien fehlen dir? 😅",
    "Ich helfe dir bei der Wiederherstellung von Daten. Was liegt dir am Herzen?",
    "Es fehlen Dateien.\nWie kann ich dir helfen?",
    "Wie fühlst du dich nach dem Datenverlust?",
])
def test_incident_needs_a_serious_recovery_question(reply):
    assert "intakte Sicherung" in review("Du spinnst 😂", LOSS).check(reply)


@pytest.mark.parametrize("reply", [
    "Welche Dokumente fehlen seit dem Datenverlust?",
    "Das tut mir leid. Wann wurde das letzte Backup erstellt?",
    "Hast du eine intakte Sicherung?",
])
def test_serious_recovery_question_survives(reply):
    assert review("Du spinnst 😂", LOSS).check(reply) == reply


@pytest.mark.parametrize("message", [QUOTE, 'Sie schrieb mir: "😠".', "Er schickte «🤬»!"])
def test_quoted_emoji_has_no_inferred_owner_mood(message):
    policy = review(message)
    assert "einordnen" in policy.check("Du wirkst ziemlich wütend.")
    valid = "Sie hat ein Emoji geschickt. Möchtest du Hilfe bei der Antwort?"
    assert policy.check(valid) == valid


@pytest.mark.parametrize("message", [
    "😡", "Ich bin sauer auf dich 😡", "Notiz: Er schrieb „😡“.",
    "Er schrieb „😡“. Ich bin wirklich sauer.", "Er schrieb „😡“. Was bedeutet das?",
    "Sie schrieb „Das ist gut 😄“.", "Er schrieb „😡”.",
])
def test_other_turns_are_not_intercepted(message):
    assert review(message) is None


@pytest.mark.parametrize("reply", [
    "Bitte kommt per Rad, dafür stehen sichere Abstellmöglichkeiten bereit.",
    "Bitte kommt per Rad; es gibt sichere Abstellmöglichkeiten.",
    "Bitte kommt per Rad, die Anfahrt erfolgt über den Hauptweg.",
    "Bitte kommt per Rad. Es gibt Parkplätze.",
    "Ein Stellplatz steht bereit, bitte kommt per Rad.",
])
def test_unconfirmed_claims_do_not_remove_requested_details(reply):
    answer = review(DRAFT, HISTORY).check(reply + " Gebt bis Mittwoch Bescheid.")
    assert answer.casefold().splitlines() == ["bitte kommt per rad.", "gebt bis mittwoch bescheid."]


@pytest.mark.parametrize("arrival", [
    "Die Anreise zum Garten lässt sich bequem mit dem Rad erledigen; dafür stehen sichere Abstellplätze bereit.",
    "Die Anreise zum Garten kann bequem per Rad erfolgen, dafür stehen ausreichend Fahrradstellplätze bereit.",
    "Bitte kommt bequem mit dem Rad zum Garten; ein Fahrradständer steht am Eingang bereit.",
])
def test_invitation_keeps_both_sentences_after_removing_facilities(arrival):
    history = [{"role": "user", "content": "Wir feiern im Garten. " + INVITE}]
    tone = "Ich sehe, dass du dich erschöpft fühlst."
    reply = "Bitte gib uns bis Mittwoch Bescheid, ob du kommst."
    result = review(DRAFT, history).check(f"{tone}\n\n{arrival} {reply}")
    travel = arrival.split(";")[0].split(",")[0].replace("bequem ", "")
    assert result.splitlines() == [tone, travel + ".", reply]


@pytest.mark.parametrize("fragment", [
    "Die Anreise kann per Bus erfolgen", "Die Anreise zum Bahnhof kann per Rad erfolgen",
    "Die Anreise per Rad", "Die Anreise kann per Rad",
])
def test_unconfirmed_or_incomplete_travel_is_not_salvaged(fragment):
    raw = fragment + ", es gibt Stellplätze. Bitte gib bis Mittwoch Bescheid."
    assert review(DRAFT, HISTORY).check(raw).startswith("Welche Angaben")


def test_other_transport_and_deadline():
    history = [{"role": "user", "content": INVITE.replace("Rad", "Bahn").replace("Mittwoch", "Montag")}]
    raw = "Die Anreise kann mit der Bahn erfolgen, es gibt Parkplätze. Bitte gib bis Montag Bescheid."
    assert review(DRAFT, history).check(raw) == "Die Anreise kann mit der Bahn erfolgen.\nBitte gib bis Montag Bescheid."


def test_known_information_creative_tasks_and_scope():
    source = INVITE + " Es gibt sichere Abstellmöglichkeiten."
    answer = "Bitte kommt per Rad. Es gibt sichere Abstellmöglichkeiten."
    assert review(DRAFT, [{"role": "user", "content": source}]).check(answer) == answer
    negative = [{"role": "user", "content": INVITE + " Es gibt keine Abstellmöglichkeiten."}]
    assert review(DRAFT, negative).check(answer) == "Bitte kommt per Rad."
    assert review(DRAFT, HISTORY + [{"role": "user", "content": "Ein neuer Text."}]) is None
    assert review(DRAFT + " Mach kreative Vorschläge.", HISTORY) is None
    assert review(DRAFT, [{"role": "assistant", "content": INVITE}]) is None
    assert review(DRAFT, [{"role": "user", "content": "Ergänze einen Satz zum Plan. Nur im Chat."}]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("message,history,raw,expected", [
    ("Du spinnst 😂", LOSS, "Haha, es fehlen Daten! Was liegt dir am Herzen? 😅", "intakte Sicherung"),
    (DRAFT, HISTORY, "Bitte kommt per Rad; es gibt sichere Abstellmöglichkeiten. "
                     "Gebt bis Mittwoch Bescheid.", "Mittwoch"),
    (DRAFT, HISTORY, "Die Anreise kann per Rad erfolgen, es gibt Stellplätze. "
                     "Bitte gib bis Mittwoch Bescheid.", "per Rad erfolgen.\nBitte gib bis Mittwoch"),
    (QUOTE, [], "Ich merke, dass das Emoji bei dir etwas Aufregung auslöst.", "einordnen"),
])
async def test_checked_text_is_sent_once_and_persisted(store, stream_environment, message, history, raw, expected):
    async def stream(model, messages, *args, tools=None):
        assert tools is None
        yield "content", raw[:10]
        yield "content", raw[10:]

    with (
        patch.object(gen, "get_linep_provider") as provider,
        patch.object(gen, "persist_assistant_turn", return_value=7) as saved,
    ):
        provider.return_value.chat_stream = stream
        events = decode([line async for line in gen.stream_ollama_response(
            message, user_id=1, session_id=42, user_message_id=5,
            conversation_history=history, session_lock=stream_environment.mock_lock,
        )])
    [visible] = [e["text"] for e in events if e["type"] == "content"]
    assert expected in visible and visible != raw
    assert saved.call_args.kwargs["full_response_text"] == visible
    assert sum(e["type"] == "done" for e in events) == 1

    if history:
        store.execute(text("""INSERT INTO chat_messages(session_id, user_id, role, content, timestamp)
                              VALUES (42, 1, :role, :content, CURRENT_TIMESTAMP)"""), history)
        store.commit()
    with (
        patch.object(chat, "get_user_preferences", return_value=dict(personality=None, custom_instructions=None)),
        patch.object(chat, "get_config_service") as config,
        patch.object(chat, "_execute_tool_call_if_needed") as tools,
        patch.object(chat, "persist_chat_turn") as persisted,
        patch("liara_engine.nlp.ollama_client.ask_liara", return_value=raw),
    ):
        config.return_value.get_system_prompt.return_value = ""
        result = await chat.chat_with_liara(chat.ChatRequest(message=message, session_id=42),
                                           SimpleNamespace(id=1, username="QA", full_name="QA"), store)
    tools.assert_not_called()
    assert result.response == persisted.call_args.args[4] == visible
