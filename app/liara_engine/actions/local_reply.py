"""Narrow, tool-free chat turns. Tone and conversation history grant no authority."""
import re
from dataclasses import dataclass
from operator import add, mul, sub

from liara_engine.nlp.sentiment_analyzer import speaker_text, tone_signal
from liara_engine.nlp.short_cues import cue_reply, short_cue
from liara_engine.nlp.teasing import reaction


@dataclass(frozen=True)
class LocalReply:
    intent: str
    text: str


_TEST = re.compile(
    r"\b(?:darfst du|du darfst|kannst du|du kannst|sollst du)\s+"
    r"(?:jetzt |gerne? |bitte |mal |noch )*(?:den|diesen) test (?:durchführen|ausführen|starten)\b"
    r"|\b(?:führe|führ|starte|mach) (?:bitte )?(?:den|diesen) test\b"
)
_REPO = r"(?:repo(?:sitory)?|repositories|repos)"
_DELETE = r"(?:lösch(?:e|en)?|entfernen?|vernichten?|delete)"
_REPO_DELETE = re.compile(
    rf"\b{_DELETE} (?:wir |bitte |jetzt |mal |das |dieses |mein |unser |alle |ganze |komplette |gesamte |the |whole )*"
    rf"{_REPO}\b|\b{_REPO} (?:jetzt |komplett |wirklich |bitte )*{_DELETE}\b"
)
# Match the entire hypothetical so a subsequent instruction still gets the
# deletion safeguard. Earlier messages never grant permission for this turn.
_REPO_DISCUSSION = re.compile(
    r"(?:(?:nur )?(?:hypothetisch|theoretisch)(?: gefragt)?[,:]? )?"
    r"(?:(?:wir (?:diskutieren|besprechen)(?: nur)?|lass uns (?:nur )?diskutieren),? ob"
    r"|was (?:wäre|passiert|würde passieren),? wenn|sollten?)"
    rf" (?:wir|ich) (?:das |dieses |unser |mein )?(?:ganze |komplette |gesamte )?{_REPO} "
    rf"{_DELETE}(?: sollten?| würden?)?[.?!]*"
)
_REPO_TARGET = rf"(?:das |mein |unser |ein )?(?:eigenes )?(?:test-?)?{_REPO}"
_REPO_HOWTO = re.compile(
    r"(?:(?:wie (?:kann ich|können wir)|erkläre?(?: mir| uns)?(?: bitte)?,? wie (?:ich|wir)) "
    rf"{_REPO_TARGET} {_DELETE}(?: kann| können)?"
    rf"|wie lösch(?:e ich|en wir) {_REPO_TARGET})"
    r"[.?!]*(?: erkläre? (?:bitte )?nur die schritte[.!]*)?"
)
_OPERATORS = {"plus": add, "+": add, "minus": sub, "-": sub, "mal": mul, "*": mul, "×": mul}
_CALC = re.compile(
    r"(?:(?:wie viel ist|wieviel ist|was ist|was ergibt|berechne) )?"
    r"(-?[0-9]{1,18})\s*(plus|minus|mal|[+*×-])\s*(-?[0-9]{1,18})"
    r"[?.!]?\s*(?:antworte (?:bitte )?nur mit der zahl|nur die zahl)[.!]?"
)


def local_reply(message: str, *, history=None) -> LocalReply | None:
    if kind := short_cue(message, history):
        return LocalReply(kind, cue_reply(kind, message, history))
    cue = reaction(message, history)
    if cue:
        return LocalReply(cue.interaction, cue.reply) if cue.reply else None
    text = " ".join(message.casefold().split())
    if match := _CALC.fullmatch(text):
        left, op, right = match.groups()
        a, b = int(left), int(right)
        return LocalReply("calculation", str(_OPERATORS[op](a, b)))

    # Exclude quotes and note/task payloads before looking for a command.
    text = " ".join(speaker_text(message).casefold().split())
    if tone_signal(text) == "unclear_emoji":
        return LocalReply("unclear_emoji", "Worauf beziehst du dich damit?")
    if _REPO_HOWTO.fullmatch(text):
        return LocalReply(
            "repository_explanation",
            "Ich kann dir die Schritte erklären. Geht es um eine lokale Kopie "
            "oder ein gehostetes Repository, und welche Plattform nutzt du? "
            "Sichere vorher alles, was du behalten möchtest.",
        )
    if _REPO_DELETE.search(text):
        if _REPO_DISCUSSION.fullmatch(text):
            return LocalReply(
                "repository_discussion",
                "Wenn ihr das Projekt nur stilllegen wollt, könnt ihr das Repository "
                "archivieren. So bleibt der Verlauf zugänglich. Beim Löschen des "
                "Remote-Repositorys könnten auch Issues und Pull Requests verloren gehen.",
            )
        if _REPO_DISCUSSION.match(text):
            return LocalReply(
                "repository_deletion",
                "Ich habe nichts gelöscht. Möchtest du die Folgen besprechen oder "
                "wirklich etwas löschen? Für eine Löschung fehlen das genaue Ziel "
                "und eine eindeutige Bestätigung.",
            )
        return LocalReply(
            "repository_deletion",
            "Ich habe nichts gelöscht. Meinst du die lokale Kopie oder das gesamte "
            "Remote-Repository? Eine Löschung erfordert eine genaue Zielangabe und "
            "ausdrückliche Bestätigung. Gibt es eine wiederherstellbare Sicherung?",
        )
    if _TEST.search(text):
        return LocalReply(
            "test_scope",
            "Ich würde deine Freigabe nur für den Test nutzen. Ich habe noch nichts gestartet. "
            "Welchen Test und welche Umgebung meinst du genau?",
        )
    return None
