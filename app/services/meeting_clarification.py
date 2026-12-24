"""Answer a bare clock + meeting request without guessing a personal location."""
import re

from services.linep_provider import get_linep_provider, linep_enabled, LinepUnavailableError

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from core.database import SessionLocal
from liara_engine.actions.local_reply import LocalReply
from services.clock_request import clock_parameters, read_clock


_CLOCK = r"(?:(?:die )?aktuelle uhrzeit|(?:wie spät|wie ?viel uhr) (?:ist es|haben wir)(?: gerade| jetzt)?)(?: bei mir)?"
_PLACE = r"(?:(?:wo|was) ist (?:unser|mein) treffpunkt|(?:unser|mein)(?:en)? treffpunkt|wo treffen wir uns)"
_JOIN = r"(?:[.,;?!] *(?:(?:und(?: dazu)?|dazu|sowie|außerdem) )?| (?:und(?: dazu)?|dazu|sowie|außerdem) )"
_REQUEST = re.compile(
    rf"(?:bitte )?(?:{_CLOCK}{_JOIN}{_PLACE}|{_PLACE}{_JOIN}{_CLOCK})(?: bitte)?[.!?]*"
)


def needs_meeting_clarification(message):
    # Match the entire request. Never swallow a supplied location, quoted text,
    # an explicit lookup, a proposal, a historical question or a third task.
    return len(message) <= 256 and bool(_REQUEST.fullmatch(" ".join(message.casefold().split())))


# Only let a question about the missing event through. No names, locations,
# additional assertions, links, numbers or tool syntax from the model.
_QUESTION_WORDS = frozenset("""
für um bei zu an auf von nach aus mit welches welche welcher welchen welchem was
termin verabredung treffen veranstaltung vereinbarung treffpunkt den das der die dem
ein eine einer einen einem unser unsere unseren unserer unserm meinem deine deinen dein
du dir mir mich wir uns ich dich es genau konkret bitte kurz noch etwas näher genauer
meinst beziehst bezieht sich geht handelt möchtest wissen
kannst könntest sagen nennen beschreiben verraten geben klären betrifft
suchst brauchst fragst ist gemeint erfahren hätte gerne mehr details
""".split())


def valid_question(value):
    if len(value) > 160 or not re.fullmatch(r"[a-zA-ZäöüÄÖÜß ,]+[?]", value):
        return False
    words = set(value[:-1].casefold().replace(",", " ").split())
    return (words <= _QUESTION_WORDS and bool(words & {"welche", "welcher", "welches", "welchem", "welchen"})
            and bool(words & {"verabredung", "treffen", "termin", "veranstaltung", "vereinbarung"}))


def meeting_reply(message, user_id, preferences, model):
    question = "Für welche Verabredung möchtest du den Treffpunkt wissen?"
    source = "local"
    if linep_enabled() and model.startswith("task:"):
        try:
            candidate = get_linep_provider().chat_sync(model, [
                {"role": "system", "content": (
                    "Die Uhrzeit wird separat angezeigt. Verabredung und Treffpunkt sind unbekannt. "
                    "Formuliere als einzige Ausgabe eine kurze deutsche Rückfrage in Du-Form, "
                    "welche Verabredung gemeint ist. Keine Ortsangaben, Beispiele oder weiteren Aussagen."
                )},
                {"role": "user", "content": message},
            ], max_tokens=256, temperature=0.2)
            if valid_question(candidate):
                question, source = candidate, model
        except LinepUnavailableError:
            pass
    # The generic tool executor also searches memory for capability denials.
    # Only the clock and its consented time zone are relevant here.
    params = clock_parameters({"format": "time"}, message, preferences or "")
    clock = "Ich konnte die aktuelle Uhrzeit gerade nicht ermitteln."
    try:
        if user_id and "timezone" not in params:
            with SessionLocal() as db:
                zone = db.execute(text("""
                    SELECT timezone FROM user_location_preferences
                    WHERE user_id = :uid AND consent_given = true
                """), {"uid": user_id}).scalar()
            if zone:
                params["timezone"] = zone
        data = read_clock(params)
        if "formatted" in data:
            clock = f"Es ist {data['formatted']} ({data['timezone']})."
    except (SQLAlchemyError, ValueError, TypeError):
        # Never ask the model for the time or expose the failing preference.
        pass
    return LocalReply("meeting_clarification", clock + "\n\n" + question), source
