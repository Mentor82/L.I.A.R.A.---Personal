"""Short reactions to LIARA's previous reply, scoped to the current chat."""
import re
from dataclasses import dataclass

from .sentiment_analyzer import speaker_text


HISTORY_LIMIT = 6
_ADDRESS = r"(?:du spinnst|spinnst du|du bist (?:ja )?verrückt)"
TEASING = re.compile(rf"\b{_ADDRESS}\b", re.I)
_REACTION = re.compile(rf"[😂😄😉🤣😅🤭\s]*{_ADDRESS}[😂😄😉🤣😅🤭\s!?.,…️]*", re.I)
_RESOLVED = (
    r"(?:alle (?:daten|dateien|notizen|einträge) sind|alles ist) wieder da"
    r"|(?:jetzt|inzwischen|mittlerweile) (?:sind alle (?:daten|dateien)|ist alles) wieder da"
    r"|(?:alle (?:daten|dateien)|alles) (?:sind|ist|wurden?) wiederhergestellt"
    r"|(?:es gab |es gibt )?kein(?:en)? datenverlust"
)
_ONLY_JOKING = r"(?:das |es )?war (?:doch )?nur (?:ein )?(?:scherz|witz|spaß)[,!.\s]+"
_CORRECTION = re.compile(
    rf"(?P<address>{_REACTION.pattern})?(?P<joke>{_ONLY_JOKING})?"
    rf"(?:{_RESOLVED})[!.\s😂😄😉🤣😅🤭]*", re.I
)
_CRITICISM = re.compile(
    rf"(?:{_REACTION.pattern})?dein (?:backup[- ]?tipp|vorschlag zum backup) "
    r"(?:hilft (?:mir )?nicht|(?:ist|war) (?:falsch|daneben)|passt nicht)[!.\s😂😄😉🤣😅🤭]*", re.I
)
_CAUSE = r"(?:wegen des datenverluste?s|über den datenverlust)"
_FEELING = r"(?:(?:wirklich|echt|sehr) )?(?:frustriert|genervt|sauer|verärgert)"
_FRUSTRATION = re.compile(rf"ich bin (?:{_CAUSE} {_FEELING}|{_FEELING} {_CAUSE})[.!😡😠🤬\s]*", re.I)
_LOSS = re.compile(
    r"\bdatenverlust(?:e?s)?\b|\b(?:daten|dateien|notizen|einträge)\b.{0,45}"
    r"\b(?:verloren|verschwunden|gelöscht|weg|fehlen)\b|\bfehlen (?:noch )?(?:daten|dateien)\b"
    r"|\b(?:eine )?datei fehlt\b|\b(?:nicht alle|keine) dateien (?:sind )?(?:wieder |mehr )?da\b"
)
_NO_LOSS = re.compile(
    rf"\b(?:{_RESOLVED}|ohne datenverlust|keine (?:daten|dateien|notizen|einträge) (?:verloren|verschwunden|gelöscht)"
    r"|nicht (?:verloren|verschwunden|gelöscht|weg))\b"
)
_BACKUP = re.compile(r"\b(?:backups?|backup[- ]?protokoll\w*|sicherung\w*|datensicherung\w*)\b")
_ADVICE = re.compile(r"\b(?:prüf\w*|überprüf\w*|kontrollier\w*|schau\w*|sieh|empfehl\w*|vorschlag)\b")
_RELATED = re.compile(r"\b(?:protokoll\w*|datei\w*|daten|wiederherstell\w*|fehlt|fehlen|logdatei\w*)\b")
_JOKE = re.compile(r"\b(?:witz|witze|scherz|wortspiel|pointe|gewitzelt|gescherzt)\b")


@dataclass(frozen=True)
class Reaction:
    interaction: str
    reply: str | None = None


def bare_reaction(message: str) -> bool:
    return bool(_REACTION.fullmatch(message))


_LEVITY = re.compile(
    r"[😂🤣😉😊😄😅😆😁🤭😜]|du spinnst|\b(?:ha(?:ha)+|he(?:he)+|hi(?:hi)+|lol|witz\w*|scherz\w*)\b",
    re.I,
)
_RECOVERY_TOPIC = re.compile(
    r"\b(?:datei(?:en)?|daten|dokumente?|backups?|sicherung\w*|wiederherstell\w*)\b", re.I
)


def incident_question(answer: str) -> bool:
    """The question itself must address the loss, not an earlier sentence."""
    if _LEVITY.search(answer):
        return False
    return any(_RECOVERY_TOPIC.search(question)
               for question in re.findall(r"[^.!?…\n]+\?", answer))


def loss_report(text: str) -> bool | None:
    """A later loss in the same statement overrides an earlier all-clear."""
    for clause in reversed(re.split(r"[,;.!]|\b(?:aber|doch|allerdings)\b", text)):
        if re.search(r"\b(?:wenn|falls|ob)\b|^\s*(?:sind alle|ist alles)\b", clause) or "?" in clause:
            continue
        if _NO_LOSS.search(clause) and "nicht alle" not in clause:
            return False
        if _LOSS.search(clause):
            return True
    return None


def reaction(message: str, history=None) -> Reaction | None:
    """Only take over complete reactions. Keep requests with extra text intact."""
    message = " ".join(message.split())
    if _FRUSTRATION.fullmatch(message):
        return Reaction(
            "incident_context",
            "Das ist ärgerlich. Was fehlt dir nach dem Datenverlust noch?",
        )
    if _CRITICISM.fullmatch(message):
        return Reaction(
            "negative_feedback",
            "Mit meinem Backup-Tipp lag ich daneben. Was habe ich bei deinem Problem übersehen?",
        )
    if correction := _CORRECTION.fullmatch(message):
        if correction["joke"]:
            return Reaction("playful_reply", "Da hab ich den Scherz wohl zu ernst genommen. 😄")
        if correction["address"]:
            return Reaction("neutral", "Danke für die Klarstellung. Dann lasse ich das Thema erst mal ruhen.")
    if not bare_reaction(message):
        return None

    advice = joke = loss = False
    for entry in reversed((history or [])[-HISTORY_LIMIT:]):
        role = entry.get("role")
        if role not in {"assistant", "user"}:
            continue
        previous = speaker_text((entry.get("content") or "")[:2000]).casefold()
        report = loss_report(previous)
        if report is False:
            if role == "user":
                loss = False
                break
            # An assistant's assumption is not the user's all-clear.
            continue
        backup = _BACKUP.search(previous)
        if role == "assistant" and backup and _ADVICE.search(previous):
            advice = True
        if report:
            # A recent user correction takes precedence over an assistant recap.
            loss = True
            if role == "user":
                break
            continue
        if _JOKE.search(previous) and not re.search(r"\b(?:kein|keine|ohne) (?:witz|witze|scherz)\b", previous):
            joke = True
            # A joke by the assistant cannot dismiss a user's preceding loss report.
            if role == "user":
                break
        elif not backup and not _RELATED.search(previous):
            break
    if loss:
        if advice:
            return Reaction(
                "backup_feedback",
                "Vielleicht lag ich mit meinem Backup-Tipp daneben. "
                "Meinst du meinen Vorschlag oder die Situation mit den fehlenden Daten?",
            )
        return Reaction("incident_context")
    if joke:
        return Reaction("playful_reply")
    return Reaction("neutral", "Wie meinst du das gerade?")
