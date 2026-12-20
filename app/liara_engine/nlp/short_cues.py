"""Standalone conversational cues. Never infer a mailbox result from a hint."""
import re


CUE_HINTS = {
    "mail_hint": "Frage nach der gemeinten Nachricht. Behaupte keinen Postfachzugriff.",
    "ambiguous_feedback": "Halte die Bedeutung offen. Unterstelle weder Lob noch Ironie.",
}
MAIL_REPLY = "Ich kann hier kein Postfach abrufen. Welche Nachricht meinst du?"
MAIL_FOLLOWUP = "Ich kann das Postfach hier nicht öffnen. Du kannst mir den relevanten Ausschnitt zeigen."
_EMOJI = "😂😄😉🤣😅😊🤭😆📬📩📨✉️"
_CHECK = r"(?:bitte )?(?:schau(?:e)?|guck|sieh) (?:bitte |mal |kurz |doch )*nach"
_MAIL = re.compile(
    rf"[{_EMOJI} ]*(?:(?:hihi|hehe|haha|hey|liara)[,!. {_EMOJI}]+)?"
    r"(?:(?:du hast|hast du) (?:neue |wieder |gerade )?post(?: bekommen)?"
    r"|(?:bitte )?(?:prüfe?|checke?|öffne) (?:bitte |mal )*(?:dein |mein |das )?postfach"
    r"|(?:schau(?:e)?|sieh) (?:bitte |mal )*(?:in (?:dein|mein|das)|ins) postfach(?: nach)?)"
    rf"(?:[,!?. ]+{_CHECK})?[.!?,… {_EMOJI}]*", re.I
)
_FOLLOWUP = re.compile(rf"{_CHECK}[.!? {_EMOJI}]*", re.I)
_AMBIGUOUS = re.compile(
    r"ja[, …-]*ja[,!… .-]+alles (?:bestens|gut)[.!?… 🙄😅😉🙂😊😂😏🤦️]*", re.I
)


def short_cue(message: str, history=None) -> str | None:
    # Match the original turn, without stripping quoted examples or task payloads.
    text = " ".join(message.split())
    if _MAIL.fullmatch(text):
        return "mail_hint"
    if _AMBIGUOUS.fullmatch(text):
        return "ambiguous_feedback"
    if _FOLLOWUP.fullmatch(text) and history:
        previous = history[-1]
        if previous.get("role") == "assistant" and previous.get("content") in (MAIL_REPLY, MAIL_FOLLOWUP):
            return "mail_hint"
    return None


def needs_cue_context(message: str) -> bool:
    text = " ".join(message.split())
    return bool(_AMBIGUOUS.fullmatch(text) or _FOLLOWUP.fullmatch(text))


def cue_reply(kind: str, message: str, history=None) -> str:
    if kind == "mail_hint":
        if _FOLLOWUP.fullmatch(" ".join(message.split())):
            return MAIL_FOLLOWUP
        return MAIL_REPLY

    # Only use a clear status in the immediately preceding turn. Don't revive
    # an old incident after a topic change or turn an ambiguous cue into praise.
    previous = history[-1] if history else {}
    if previous.get("role") in ("user", "assistant"):
        status = " ".join((previous.get("content") or "").casefold().split()).rstrip(".!")
        if re.fullmatch(r"(?:der )?build ist fehlgeschlagen|(?:der )?server ist ausgefallen", status):
            return "Ist das Problem inzwischen gelöst oder sollen wir noch einmal nachsehen?"
        if not re.search(r"[🙄🤦😏]", message) and re.fullmatch(
            r"(?:entwarnung[,!:. ]+)?(?:(?:der )?build (?:war|ist) erfolgreich|(?:der )?server läuft wieder|"
            r"alles (?:ist )?wieder gut|das problem ist gelöst|alle dateien sind wieder da)",
            status,
        ):
            return "Alles klar. Falls doch noch etwas offen ist, sag gern Bescheid."
    return "Passt es für dich so, oder ist noch etwas offen?"
