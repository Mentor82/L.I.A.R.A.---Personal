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
    r"^(?:(?:bitte\s+)?(?:kommt|fahrt|reist|nutzt|bringt|meldet|gebt|sagt|teilt|"
    r"bestätigt|denkt|schreibt|sendet)|wir (?:bitten|freuen uns))\b", re.I,
)
_UNCERTAIN = re.compile(r"\b(?:kein\w*|nicht|ohne|unklar|unbekannt|unbestätigt)\b|\?", re.I)


def _check_invitation(answer: str, *, source: str) -> str:
    """Keep complete requests, dropping unsupported logistics in extra clauses."""
    if not answer or not answer.strip():
        return answer
    known = {
        word.casefold()
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", source)
        if not _UNCERTAIN.search(sentence)
        for word in _LOGISTICS.findall(sentence)
    }

    def unsupported(clause):
        return any(word.casefold() not in known for word in _LOGISTICS.findall(clause))

    if not unsupported(answer):
        return answer
    kept = []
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
            if not _REQUEST.match(remaining[0]):
                return clarify
            kept.append(", ".join(remaining).rstrip(".") + ".")
    if not any(_REQUEST.match(line) for line in kept):
        return clarify
    return "\n".join(kept) or clarify


def reply_review(message, interaction, followup) -> ReplyReview | None:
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
