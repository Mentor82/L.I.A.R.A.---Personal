"""One-turn instructions for continuing a task alongside a self-report."""
import re
from dataclasses import dataclass

from liara_engine.nlp.sentiment_analyzer import speaker_text


_CONTINUE = re.compile(
    r"\b(?:fertig(?:stellen|schreiben|machen|planen)|abschließen|vollenden|fortsetzen|"
    r"weiter(?:arbeiten|machen|schreiben|planen)|zu ende (?:bringen|schreiben)|"
    r"(?:mach|mache|schreib|schreibe|plane|arbeite)\b[^.!?]{0,80}\b(?:weiter|fertig))\b"
)
_SELF_REPORT = re.compile(
    r"\b(?:ich (?:bin|fühle mich) (?:(?:gerade|heute|echt|sehr|ziemlich|etwas|total) ){0,3}"
    r"(?:traurig|bedrückt|niedergeschlagen|erschöpft|enttäuscht|gestresst|überfordert|"
    r"frustriert|genervt|müde|besorgt|ängstlich|wütend|unsicher|schlecht|gut|glücklich)"
    r"|mir geht(?: es|['’]?s) (?:gerade |heute )?(?:nicht )?(?:so )?(?:gut|schlecht|mies)"
    r"|ich habe (?:angst|sorgen|stress))\b"
)
_SKIP = re.compile(
    r"\b(?:geh(?:e)? (?:bitte )?(?:darauf|auf [^.!?]{1,40}) (?:bitte )?nicht ein|"
    r"(?:darauf|darüber) (?:bitte )?nicht (?:eingehen|reden|sprechen)|"
    r"(?:ich (?:will|möchte) )?nicht darüber (?:reden|sprechen)|"
    r"keine? (?:tröstung|trost|aufmunterung)|nur (?:die aufgabe|den plan)(?=[.!?]*$))\b"
)
_TEXT_ONLY = re.compile(r"\b(?:nur als text|nur (?:hier )?im chat|ohne (?:tools|werkzeuge))\b")
_INVITATION = re.compile(r"\beinladung(?:stext)?\b")
_SENTENCES = re.compile(r"\b(?:satz|sätze|satzergänzungen)\b")
_CREATIVE = re.compile(r"\b(?:ideen|vorschläge|kreativ\w*|erfinde|fantasie\w*)\b")

_TASK = (
    "Bearbeite nur die noch offenen Punkte des vorhandenen Entwurfs "
    "im gewünschten Umfang und Format. Wenn nur Ergänzungen gefragt sind, liefere nur diese. "
    "Wenn der Nutzer Ideen oder Schätzungen wünscht, mache konkrete Vorschläge "
    "und kennzeichne sie als solche. Übernimm Fakten nur aus den Vorgaben. "
    "Erfinde keine Daten, Kontaktdaten, örtlichen Gegebenheiten, Wege oder Ausstattung. "
    "Bei Satzergänzungen pro Punkt genau ein kurzer, einfacher Hauptsatz. "
    "Verwende dafür ausschließlich die vom Nutzer vorgegebenen Informationen. "
    "Bearbeite die im Verlauf benannten Punkte direkt, sofern alle nötigen Fakten vorliegen. "
    "Der vollständige Entwurf ist dafür nicht erforderlich. Ist unklar, was fehlt, "
    "frage kurz danach."
)
_TONE = (
    "Deine Antwort hat zwei Teile. Erster Absatz: ein einziger persönlicher Satz in der Du-Form, "
    "der das gerade ausdrücklich genannte Gefühl aufgreift. Benenne das Gefühl konkret, "
    "mit einem kurzen, mitfühlenden Einstieg. Vermeide bloßes Wiederholen, erzwungene "
    "Heiterkeit, Trostsprüche und Gefühlsfragen. Zweiter Absatz: die gewünschte Arbeit. "
    "Schreibe beide Teile ruhig und vollständig ohne Emojis, auch wenn der Nutzer welche verwendet."
)
_SKIP_TONE = "Beginne direkt mit der Aufgabe. Lass das persönliche Befinden vollständig unerwähnt."
_POSITIVE = re.compile(r"\b(?:gut|glücklich|nicht (?:so )?(?:schlecht|mies))$")
_NEGATED_GOOD = re.compile(r"\bnicht (?:so )?gut$")


@dataclass(frozen=True)
class Continuation:
    instruction: str
    text_only: bool
    invitation_source: str = ""


VARIANT_REQUEST = "Formuliere deine letzte Antwort als alternative Variante."


def is_text_resume(message: str) -> bool:
    if message.strip() == VARIANT_REQUEST:
        return True
    return bool(re.fullmatch(
        r"(?:bitte )?(?:(?:setz|setze|führe) (?:bitte )?(?:deine |die )?"
        r"(?:(?:letzte|abgebrochene|vorherige) )?antwort (?:bitte )?fort|"
        r"(?:deine |die )?(?:abgebrochene )?antwort (?:bitte )?fortsetzen|"
        r"(?:kurze )?fortsetzung(?: der antwort)?)(?: bitte)?[.!?]*",
        " ".join(message.casefold().split()),
    ))


def continuation(message: str, history=None) -> Continuation | None:
    if is_text_resume(message):
        if history and history[-1].get("role") == "assistant" and (history[-1].get("content") or "").strip():
            if message.strip() == VARIANT_REQUEST:
                return Continuation(
                    "Schreibe eine eigenständige alternative Fassung der letzten Antwort. "
                    "Bewahre Fakten und Ergebnisse. Keine Werkzeuge oder Aktionen ausführen, "
                    "keine Ausführung behaupten.", text_only=True,
                )
            return Continuation(
                "Setze nur den Text deiner letzten Antwort ab der letzten sichtbaren Stelle fort. "
                "Ergänze einen abgebrochenen Satz und nur noch fehlende Punkte. Kein Neustart, "
                "keine Wiederholung, keine Werkzeuge oder Aktionen. Erfinde keine neuen Ergebnisse.",
                text_only=True,
            )
        return Continuation(
            "Es fehlt der vorherige Antworttext. Bitte kurz um den letzten sichtbaren Satz. "
            "Keine Werkzeuge oder Aktionen.", text_only=True,
        )
    # speaker_text removes negated negative adjectives. Preserve this
    # self-report as a neutral cue without treating it as distress.
    normalized = re.sub(r"\b(mir geht(?: es|['’]?s) (?:gerade |heute )?)nicht (?:so )?schlecht\b",
                        r"\1gut", message, flags=re.I)
    text = " ".join(speaker_text(normalized).casefold().split())
    report = _SELF_REPORT.search(text)
    if not report or not _CONTINUE.search(text):
        return None

    # Only the last user request can carry a text-only constraint forward.
    previous = next(
        (turn.get("content") or "" for turn in reversed(history or []) if turn.get("role") == "user"),
        "",
    )
    prior = speaker_text(previous).casefold()
    text_only = bool(_TEXT_ONLY.search(text) or _TEXT_ONLY.search(prior))
    source = ""
    if (text_only and _INVITATION.search(prior) and _SENTENCES.search(prior)
            and not _CREATIVE.search(f"{prior} {text}")):
        source = f"{previous} {message}"
    if _SKIP.search(text):
        tone = _SKIP_TONE
    elif _POSITIVE.search(report[0]) and not _NEGATED_GOOD.search(report[0]):
        tone = "Unterstelle keine Belastung. Gehe freundlich und sachlich direkt zur Aufgabe."
    else:
        tone = _TONE
    hint = f"{tone} {_TASK}"
    if text_only:
        hint += " Liefere nur Text im Chat, ohne Werkzeugaufrufe oder Checklisten-Widgets."
    return Continuation(hint, text_only, source)
