"""Cases 11 and 05. A hint is neither a mailbox result nor a rating."""
import pytest

from liara_engine.actions.local_reply import local_reply
from liara_engine.memory.mood_system import MoodSystem
from liara_engine.nlp.sentiment_analyzer import get_sentiment_analyzer


@pytest.mark.parametrize("message", [
    "Hihi, du hast Post", "Du hast Post!", "😂 Du hast neue Post 📬", "Hast du Post?",
    "Hast du Post bekommen?", "Du hast Post, schau bitte nach!", "Schau ins Postfach.",
    "Bitte prüfe dein Postfach", "Hihi 😉 du hast Post! 😂", "Schau mal in dein Postfach nach!",
])
def test_mail_notice_has_no_invented_result(message):
    reply = local_reply(message)
    assert reply.intent == "mail_hint"
    assert reply.text == "Ich kann hier kein Postfach abrufen. Welche Nachricht meinst du?"


@pytest.mark.parametrize("message", [
    "Ich habe Post.", "Du hast Post verschickt.", "Er sagte: „Du hast Post“",
    "Schreibe eine Szene, in der du Post hast.", "Notiz: Du hast Post", "Aufgabe: Prüfe mein Postfach",
    "Du hast Post. Was ist 2+2?", "Jaja, alles bestens. Zeig mir meine Aufgaben.",
    "„Jaja, alles bestens.“", "Notiz: Jaja, alles bestens.", "Alles bestens!", "Ja, alles gut!",
    "Schau nach", "Schau mal nach, wie spät es ist.", "Jaja, alles bestens, wirklich!",
])
def test_no_takeover_on_other_intents(message):
    assert local_reply(message) is None


def test_mail_followup_expires_on_topic_change_and_requires_assistant_role():
    reply = local_reply("Du hast Post")
    previous = {"role": "assistant", "content": reply.text}
    followup = local_reply("Schau nach", history=[previous])
    assert followup.intent == "mail_hint"
    assert local_reply("Schau nach", history=[dict(previous, content=followup.text)]) == followup
    assert local_reply("Schau nach", history=[previous, {"role": "assistant", "content": "Welcher Test?"}]) is None
    assert local_reply("Schau nach", history=[dict(previous, role="user")]) is None


@pytest.mark.parametrize("message,signal", [
    ("Jaja, alles bestens.", "ambiguous_feedback"), ("Ja, ja … alles gut 🙄", "ambiguous_feedback"),
    ("Hihi, du hast Post 😂", "mail_hint"),
])
def test_draft_and_chat_agree(message, signal):
    analyzer = get_sentiment_analyzer()
    draft = analyzer.analyze_sentiment(message)
    assert (draft["signal"], draft["category"], draft["score"]) == (signal, "neutral", 0)
    kind = MoodSystem.detect_interaction_type(message)
    assert kind.value == local_reply(message).intent == signal
    for start in ("neutral", "playful", "calm"):
        plan = MoodSystem.response_snapshot({"mood": start}, kind)
        assert plan["mood"] == "neutral"
        assert plan["modifier"] == analyzer.get_response_modifier(draft)


@pytest.mark.parametrize("context,fragment", [
    ([], "Passt es"), (["Der Build ist fehlgeschlagen."], "Problem inzwischen gelöst"),
    (["Der Build war erfolgreich."], "Alles klar"),
    (["Der Server ist ausgefallen.", "Entwarnung, der Server läuft wieder."], "Alles klar"),
    (["Der Server ist ausgefallen.", "Wie spät ist es?"], "Passt es"),
    (["Der Build war erfolgreich?"], "Passt es"),
    (["„Der Build ist fehlgeschlagen.“"], "Passt es"),
])
def test_ambiguous_feedback_uses_only_recent_status(context, fragment):
    history = [{"role": "assistant", "content": item} for item in context]
    reply = local_reply("Jaja, alles bestens.", history=history)
    assert fragment in reply.text
