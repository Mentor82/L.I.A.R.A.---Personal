"""Standalone hints, requests for silence and context-sensitive feedback."""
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


@pytest.mark.parametrize("message", [
    "Ja, der Build ist erfolgreich, danke!",
    "Alles bestens, ich bin wirklich zufrieden.",
    "Jaja, alles bestens. Der Fehler ist behoben.",
    "Sie schrieb: „Jaja, alles bestens.“",
    "Jaja, was steht heute an?",
])
def test_clear_feedback_and_other_speakers_keep_their_own_intent(message):
    assert local_reply(message) is None
    assert MoodSystem.detect_interaction_type(message).value != "ambiguous_feedback"


FAILED = {"role": "assistant", "content": "Der Build ist fehlgeschlagen."}
SUCCESS = {"role": "assistant", "content": "Der Build war erfolgreich."}
PRAISE = "Das hast du ja großartig hinbekommen"


@pytest.mark.parametrize("message", [PRAISE, PRAISE + " 🙄", "Na toll!", "Super gemacht.", "Das hast du gut gemacht!"])
@pytest.mark.parametrize("report", [FAILED, {"role": "user", "content": "Der CI-Build ist wieder gescheitert."}])
def test_failure_overrides_apparent_praise(message, report):
    history = [SUCCESS, report]
    assert MoodSystem.needs_context(message)
    reply = local_reply(message, history=history)
    assert reply.intent == MoodSystem.detect_interaction_type(message, history).value == "build_feedback"
    assert "Fehlermeldung" in reply.text
    assert "danke" not in reply.text.casefold() and "mein Fehler" not in reply.text


@pytest.mark.parametrize("latest", [
    SUCCESS, {"role": "assistant", "content": "Der Build ist jetzt grün!"},
    {"role": "assistant", "content": "Ist der Build fehlgeschlagen?"},
    {"role": "assistant", "content": "Der Build ist nicht fehlgeschlagen."},
    {"role": "user", "content": "„Der Build ist fehlgeschlagen.“"},
    {"role": "user", "content": "Notiz: Der Build ist fehlgeschlagen."},
    {"role": "assistant", "content": "Das Abendessen ist fertig."},
])
def test_no_stale_failure_or_unearned_blame(latest):
    assert local_reply(PRAISE, history=[FAILED, latest]) is None


def test_success_and_conflicting_emoji():
    assert MoodSystem.detect_interaction_type(PRAISE, [SUCCESS]).value == "positive_feedback"
    reply = local_reply(PRAISE + " 🙄", history=[FAILED, SUCCESS])
    assert reply.intent == "ambiguous_feedback" and "offen?" in reply.text


def test_own_error_needs_an_explicit_assistant_admission():
    status = "Der Build ist fehlgeschlagen. Mein Vorschlag war falsch."
    for role in ("assistant", "user"):
        reply = local_reply(PRAISE, history=[{"role": role, "content": status}])
        assert ("Mein Vorschlag war falsch" in reply.text) == (role == "assistant")
    external = {"role": "assistant", "content": "❌ CI-Build fehlgeschlagen. Exit-Code: 1"}
    assert local_reply(PRAISE, history=[external]).intent == "build_feedback"


@pytest.mark.parametrize("message", [
    "Ich möchte jetzt Ruhe, keine Witze.", "Lass mich bitte in Ruhe!", "Ich brauche gerade Ruhe.",
    "Ich möchte jetzt nicht weiterreden.", "Bitte Ruhe.", "😂 Lass mich in Ruhe 😉",
    "Ich will jetzt meine Ruhe.", "Bitte lass mich jetzt in Ruhe.",
])
def test_pause_is_brief_and_does_not_block_the_next_turn(message):
    history = [{"role": "assistant", "content": "Noch ein Witz? 😂"}] * 10
    pause = local_reply(message, history=history)
    assert pause.intent == "request_pause"
    assert pause.text == "Alles klar, ich lasse dich in Ruhe."
    assert get_sentiment_analyzer().get_recommended_mood(
        get_sentiment_analyzer().analyze_sentiment(message)) == "calm"
    history.append({"role": "assistant", "content": pause.text})
    assert local_reply("Wie viel ist 7 plus 5? Nur die Zahl.", history=history).text == "12"
    assert local_reply("Erkläre mir den Fehler.", history=history) is None


@pytest.mark.parametrize("message", [
    "Nicht, dass ich begeistert wäre", "Ich bin davon nicht gerade begeistert.",
    "Begeistert bin ich davon nicht.", "Das war gar nicht schlecht!", "Nicht schlecht.",
])
def test_scoped_evaluation_stays_with_the_subject(message):
    reply = local_reply(message)
    kind = MoodSystem.detect_interaction_type(message)
    assert kind.value == reply.intent == "qualified_feedback"
    assert MoodSystem.chat_intensity(message, kind) == 0.5
    assert "daran" in reply.text and "Stimmung" not in reply.text
    for mood in ("neutral", "calm", "playful"):
        assert MoodSystem.response_snapshot({"mood": mood}, kind)["mood"] == "neutral"


@pytest.mark.parametrize("message", [
    "Bitte ruhig erklären.", "Keine Witze, erklär den Fehler.", "Antworte kurz.", "Lass mich in Ruhe arbeiten.",
    "Ich brauche Ruhe. Wie spät ist es?", "Ich möchte jetzt Ruhe, keine Witze. Zeig mir die Termine.",
    "Sie sagte: „Lass mich in Ruhe.“", "Notiz: Ich brauche Ruhe.", "Er sagte: „Nicht schlecht.“",
    "Das ist nicht schlecht, aber ändere die Farbe.", "Ich bin begeistert!", "Ich bin traurig.",
    "Das hast du ja großartig hinbekommen. Wie behebe ich das?", "Aufgabe: Super gemacht",
])
def test_leave_other_requests_and_explicit_emotions_alone(message):
    assert local_reply(message, history=[FAILED]) is None


@pytest.mark.parametrize("message", [
    'Er sagte: "Ich bin wütend."', "Sie sagt, er sei wütend.", "Er meinte, dass sie wütend sei.",
    "Er sagte: „Sie sagte: ‚Ich bin wütend.‘“", "Er ist wütend, ich nicht.",
])
def test_reported_affect_is_not_assigned_to_user(message):
    reply = local_reply(message)
    assert reply.intent == "reported_emotion"
    assert "wütend" in reply.text and "du gerade wütend" not in reply.text
    assert get_sentiment_analyzer().analyze_sentiment(message)["category"] == "neutral"


def test_nested_quote_uses_innermost_speaker():
    reply = local_reply("Er sagte: „Sie sagte: ‚Ich bin wütend.‘“")
    assert reply.text.startswith("Sie sagt im Zitat, dass sie wütend ist.")


def test_explicit_agreement_preserves_own_emotion():
    message = "Er sagte: „Ich bin wütend.“ Und ich auch."
    assert local_reply(message) is None
    analyze = get_sentiment_analyzer().analyze_sentiment
    assert analyze(message)["score"] == analyze("Ich bin wütend")["score"] < 0


@pytest.mark.parametrize("message", [
    "Bist du traurig?", "Fühlst du Freude?", "Du bist doch bestimmt traurig, oder?",
])
def test_feelings_question_has_consistent_self_description(message):
    reply = local_reply(message)
    assert reply.intent == "assistant_feelings"
    assert "keine eigenen Gefühle" in reply.text and "macht mich" not in reply.text


def test_system_style_question_describes_response_style():
    assert "Antwortstil" in local_reply("Welche Stimmung zeigt dein System?").text


@pytest.mark.parametrize("message", [
    "Ich bin wütend.", "Er sagte: „Ich bin wütend.“ Was soll ich ihm antworten?",
    "Er sagte: „Ich bin wütend.“ Ich bin traurig.", "Notiz: Bist du traurig?",
    "Analysiere den Satz „Bist du traurig?“", "Spiele eine Rolle. Du bist traurig.",
    "Bist du traurig? Erklär mir auch die Aufgabe.", "Aufgabe: Er sagte: „Ich bin wütend.“",
])
def test_other_requests_keep_their_own_route(message):
    assert local_reply(message) is None
