"""Short chat replies checked before streaming or persisting their text."""
import re
from dataclasses import dataclass
from functools import partial
from typing import Callable

from liara_engine.memory.mood_system import checked_reply, needs_reply_check


@dataclass(frozen=True)
class ReplyReview:
    instruction: str
    check: Callable[[str], str]


# Only a complete report of someone else's emoji. An additional request or
# the speaker's own reaction must remain available to the regular chat.
_REPORT = re.compile(
    r"(?:er|sie) (?:schrieb|schreibt|schickte|sendete)(?: mir)?\s*:?\s*"
    r'(?P<open>[„“«»"])(?:[\U0001f300-\U0001faff\u2600-\u27bf][\ufe0f\u200d ]*)+'
    r'(?P<close>[“”«»"])[.!?…]*', re.I,
)
_QUOTES = {"„": "“", "“": "”", "«": "»", "»": "«", '"': '"'}
_ATTRIBUTION = re.compile(
    r"\b(?:du (?:bist|fühlst|wirkst|scheinst)|bei dir|dich (?:das|der|die)|"
    r"(?:bist|fühlst|wirkst) du|du dich .{0,30}fühlst|dich (?:aufregt|ärgert|belastet)|"
    r"dein(?:e[nrms]?)? (?:wut|ärger|frust|aufregung|stimmung)|"
    r"(?:er|sie) (?:ist|fühlt sich|wirkt))\b", re.I,
)


def _check_quote(answer: str) -> str:
    if answer and answer.strip() and _ATTRIBUTION.search(answer):
        return "Möchtest du das Emoji in der Nachricht einordnen oder eine Antwort formulieren?"
    return answer


_LOGISTICS = re.compile(
    r"\b(?:\w*(?:(?:stell|park)pl(?:atz|ätze[n]?)|abstellmöglichkeit(?:en)?|parkhaus|parkraum|"
    r"ständer|zufahrt|eingang|haltestelle|shuttle)|(?:haupt|rad|fuß|zufahrts|fahr)weg|"
    r"anfahrt|wegbeschreibung)\b",
    re.I,
)
_REQUEST = re.compile(
    r"^(?:(?:bitte\s+)?(?:komm|kommt|fahrt|reist|nutzt|bringt|meldet|gib|gebt|sagt|teilt|"
    r"bestätigt|denkt|schreibt|sendet)|wir (?:bitten|freuen uns))\b", re.I,
)
_UNCERTAIN = re.compile(r"\b(?:kein\w*|nicht|ohne|unklar|unbekannt|unbestätigt)\b|\?", re.I)
_MODE = r"(?:per|mit (?:dem|der)) (?P<mode>Rad|Fahrrad|Bus|Bahn|Zug|Auto)"
_ARRIVAL = re.compile(
    r"Die Anreise(?: (?:zum|zur) (?P<destination>\w+))? "
    rf"(?:(?P<can>kann)|lässt sich) (?:bequem )?{_MODE} (?(can)erfolgen|erledigen)", re.I,
)


def _supported_arrival(clause: str, confirmed: list[str]) -> bool:
    """Only keep a standalone travel clause with details from the invitation."""
    match = _ARRIVAL.fullmatch(clause.rstrip(".!"))
    if not match:
        return False
    travel = rf"\banreise\b.*?\b{_MODE}\b"
    modes = {m["mode"].casefold() for line in confirmed for m in re.finditer(travel, line, re.I)}
    destination = match["destination"]
    return match["mode"].casefold() in modes and (
        not destination or any(re.search(rf"\b{destination}\b", line, re.I) for line in confirmed)
    )


def _check_invitation(answer: str, *, source: str) -> str:
    """Keep complete requests, dropping unsupported logistics in extra clauses."""
    if not answer or not answer.strip():
        return answer
    confirmed = [
        sentence for sentence in re.split(r"(?<=[.!?])\s+|\n+", source)
        if not _UNCERTAIN.search(sentence)
    ]
    known = {
        word.casefold()
        for sentence in confirmed
        for word in _LOGISTICS.findall(sentence)
    }

    def unsupported(clause):
        return any(word.casefold() not in known for word in _LOGISTICS.findall(clause))

    if not unsupported(answer):
        return answer
    kept = []
    has_arrival = False
    clarify = "Welche Angaben zur Anreise und zur Ausstattung sind für die Einladung bestätigt?"
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", answer.strip()):
        if not unsupported(sentence):
            kept.append(sentence)
            continue
        # A comma or semicolon can join a complete imperative to a new claim.
        clauses = re.split(r"[,;]\s*", sentence)
        remaining = []
        for part in clauses:
            if not unsupported(part):
                remaining.append(part)
            elif _REQUEST.match(part) or not re.search(r"\b(?:gibt|stehen|sind|ist|steht|erfolgt)\b", part, re.I):
                return clarify
        if remaining:
            if _supported_arrival(remaining[0], confirmed):
                has_arrival = True
            elif not _REQUEST.match(remaining[0]):
                return clarify
            if not re.search(r"\bbequem\b", source, re.I):
                remaining[0] = re.sub(r"\bbequem ", "", remaining[0], flags=re.I)
            kept.append(", ".join(remaining).rstrip(".") + ".")
    if not has_arrival and not any(_REQUEST.match(line) for line in kept):
        return clarify
    return "\n".join(kept) or clarify


_DECISION = re.compile(
    r"was (?:hatten|haben) wir (?:damals |zuletzt |früher |nochmal |noch mal )?"
    r"(?:beschlossen|vereinbart|entschieden|abgemacht)[?!.… ]*"
)


_NOTE_ACCESS = re.compile(
    r"(?:kannst du|hast du|ist|bleibt) [^?!.;]{0,180}\?"
    r"(?: (?:bitte )?(?:nur (?:erklären|ein satz)(?:, )?)?"
    r"(?:nichts (?:aufrufen|abrufen|anzeigen)|keine notizen abrufen|nicht abrufen)?[.!]?)?"
)


def _asks_about_note_access(text: str) -> bool:
    return bool(
        _NOTE_ACCESS.fullmatch(text)
        and "gedächtnis" in text and "notiz" in text
        and re.search(r"ausgeschaltet|deaktiviert|abgeschaltet|ohne|\baus\b", text)
        and re.search(r"zugriff|zugreifen|abrufen|einsehen|lesen|verfügbar", text)
        and not re.search(r"\b(?:und|oder|welche|zeige?|lies|suche?|liste|titel|inhalt)\b", text)
    )


def _check_note_access(answer: str) -> str:
    if re.search(r"\b(?:nein|leider|kein\w* zugriff|unmöglich|gesperrt|"
                 r"nicht (?:mehr |direkt )?(?:einsehen|abrufen|lesen|zugreifen|möglich|verfügbar))\b",
                 answer, re.I):
        return "Auch bei ausgeschaltetem Langzeitgedächtnis kannst du deine Notizen im Chat abrufen lassen."
    return answer


def _check_clarification(answer: str) -> str:
    # Keep a genuine clarification, but don't publish speculative capability claims.
    if re.search(r"notiz|zugriff|zugreifen|gedächtnis|nachschauen|durchsuch", answer, re.I):
        return "Um welche Entscheidung geht es dir?"
    return answer


def reply_review(message, interaction, followup, *, memory_enabled=None, history=None) -> ReplyReview | None:
    text = " ".join(message.casefold().split())
    if memory_enabled is False and not followup and _asks_about_note_access(text):
        return ReplyReview(
            "Die Antwort lautet ja. Erkläre kurz, dass eigene Notizen auf Wunsch auch bei "
            "ausgeschaltetem Langzeitgedächtnis abrufbar bleiben. Rufe jetzt keine Daten ab.",
            _check_note_access,
        )
    if memory_enabled is False and not history and not followup and _DECISION.fullmatch(text):
        return ReplyReview(
            "Das Thema der Entscheidung fehlt. Stelle genau eine kurze Frage nach dem Thema. "
            "Keine Einleitung, keine Erklärung und keine Werkzeuge.",
            _check_clarification,
        )
    if needs_reply_check(message, interaction):
        return ReplyReview("", partial(checked_reply, interaction))
    quote = _REPORT.fullmatch(message.strip())
    if quote and _QUOTES[quote["open"]] == quote["close"]:
        return ReplyReview(
            "Das Emoji stammt aus einer zitierten Nachricht einer anderen Person. "
            "Frage kurz, ob es um die Bedeutung oder eine Antwort geht. "
            "Schreibe keiner Person ein Gefühl zu.",
            _check_quote,
        )
    if followup and followup.invitation_source:
        return ReplyReview(
            "Formuliere pro gewünschter Ergänzung nur eine kurze Bitte. "
            "Prüfe jede Tatsachenbehauptung am Entwurf und streiche unbelegte Zusätze.",
            partial(_check_invitation, source=followup.invitation_source),
        )
    return None
