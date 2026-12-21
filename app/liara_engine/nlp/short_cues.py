"""Standalone conversational cues. Never infer a mailbox result from a hint."""
import re


CUE_HINTS = {
    "reported_emotion": "Ordne das Gefühl der beschriebenen Person zu. Lass die Stimmung des Nutzers offen.",
    "assistant_feelings": "Erkläre den Antwortstil ohne eigenes emotionales Erleben zu behaupten.",
    "mail_hint": "Frage nach der gemeinten Nachricht. Behaupte keinen Postfachzugriff.",
    "ambiguous_feedback": (
        "Die Rückmeldung ist mehrdeutig. Unterstelle weder Zufriedenheit noch Ironie. "
        "Frage in einem kurzen Satz, ob es so passt oder noch etwas offen ist. "
        "Bei eindeutiger Entwarnung im direkten Kontext genügt eine kurze Bestätigung. "
        "Keine Bewertung des Befindens, kein Themenwechsel."
    ),
    "build_feedback": "Greife den gemeldeten Buildfehler auf. Unterstelle weder Lob noch eine Ursache.",
    "request_pause": "Bestätige die Gesprächspause kurz, ohne Rückfrage oder Gesprächsangebot.",
    "qualified_feedback": "Bleibe bei der Bewertung der Sache. Leite daraus keine persönliche Stimmung ab.",
}
MAIL_REPLY = "Ich kann hier kein Postfach abrufen. Welche Nachricht meinst du?"
MAIL_FOLLOWUP = "Ich kann das Postfach hier nicht öffnen. Du kannst mir den relevanten Ausschnitt zeigen."
_FEELING = r"(?:wütend|traurig|glücklich|sauer|genervt|frustriert|enttäuscht|gestresst|verzweifelt)"
_REPORT = r"(?:sagt|sagte|meint|meinte|schreibt|schrieb)(?: zu mir)?[:,]? "
_REPORTED = re.compile(
    rf"(?:(?P<direct>er|sie) {_REPORT}[„“«»\"'](?:(?P<nested>er|sie) {_REPORT}[‚‘'„\"])?ich bin "
    rf"|(?:(?:er|sie) {_REPORT})?(?P<subject>er|sie) (?:sei|ist) "
    rf"|(?:er|sie) {_REPORT}dass (?P<subordinate>er|sie) )"
    rf"(?:gerade |sehr |echt )*(?P<feeling>{_FEELING})"
    r"(?(subordinate) (?:sei|ist))"
    r"(?(direct)[.!…]*(?(nested)[‘’'“”\"])[.!…]*[“”\"'»«])"
    r"[.!…,]*(?: (?:und |aber )?ich (?P<own>auch|nicht)[.!…]*)?", re.I
)
_SELF_QUESTION = re.compile(
    rf"(?:(?:bist du|du bist|fühlst du dich|du fühlst dich) "
    rf"(?:doch |bestimmt |gerade |jetzt |wirklich |auch |etwas )*{_FEELING}"
    r"|(?:fühlst|empfindest) du (?:freude|wut|trauer|angst|etwas)"
    r"|hast du (?:eigene |echte )?gefühle|wie fühlst du dich(?: gerade)?)"
    r"(?:,? oder)?[?!. ]*", re.I
)
_STYLE_QUESTION = re.compile(
    r"(?:welche stimmung zeigt dein system(?: gerade)?|wie ist deine (?:aktuelle )?stimmung)[?!. ]*", re.I
)


def reported_agreement(message: str) -> str | None:
    match = _REPORTED.fullmatch(" ".join(message.split()))
    if match and (match["own"] or "").lower() == "auch":
        return "Ich bin " + match["feeling"]
    return None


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
_PAUSE = re.compile(
    r"[😂😅😉😄 ]*(?:bitte[, ]+)?(?:"
    r"ich (?:möchte|brauche|will|hätte) (?:(?:jetzt|gerade|bitte|lieber|erstmal|erst mal|gern|gerne) )*"
    r"(?:(?:meine|etwas|ein bisschen) )?ruhe"
    r"|lass(?:e)? mich (?:(?:bitte|jetzt|gerade|doch|mal) )*in ruhe"
    r"|ich möchte (?:jetzt |gerade )?nicht (?:mehr |weiter ?)?(?:reden|schreiben)"
    r"|bitte (?:jetzt )?ruhe)"
    r"(?:[,.! ]+(?:bitte )?keine (?:witze|rückfragen|fragen)(?: mehr)?)?[.!… 😂😅😉😄]*", re.I
)
_RESERVATION = re.compile(
    r"(?:nicht,? dass ich (?:davon )?(?:besonders |wirklich )?begeistert wäre"
    r"|(?:davon bin ich|ich bin(?: davon)?) nicht (?:gerade |wirklich |besonders )?begeistert"
    r"|begeistert bin ich(?: davon)? (?:jetzt |aber )?nicht)[.!… 🙄😅]*", re.I
)
_UNDERSTATEMENT = re.compile(
    r"(?:(?:das|es) (?:ist|war) )?(?:gar |wirklich |echt |so )?nicht (?:so )?schlecht[.!… 😉😊]*", re.I
)
_PRAISE = re.compile(
    r"(?:(?:das hast du|hast du) (?:ja |aber |wirklich |echt )*"
    r"(?:großartig|grossartig|toll|super|prima|gut|klasse) (?:hinbekommen|gemacht|hingekriegt)"
    r"|(?:na )?(?:super|toll|großartig|prima|klasse)(?: gemacht)?)[.!… 🙄🤦😏😉😂️]*", re.I
)
_BUILD_FAILED = re.compile(
    r"(?:leider ist )?(?:der |unser |dein )?(?:ci[- ])?build (?:ist |hat |war )?(?:leider |wieder |erneut |schon wieder )*"
    r"(?:fehlgeschlagen|gescheitert|abgebrochen|nicht erfolgreich|nicht durchgelaufen|nicht geklappt)"
    r"(?:[.,] (?:mein (?:vorschlag|tipp) war falsch|exit[- ]code[: ]+\d+))?"
)
_BUILD_OK = re.compile(
    r"(?:der |unser |dein )?(?:ci[- ])?build (?:ist |war |hat )?(?:jetzt |wieder |inzwischen )*"
    r"(?:erfolgreich|durchgelaufen|grün|geklappt)"
)


def _last_status(history) -> str:
    if not history or history[-1].get("role") not in ("user", "assistant"):
        return ""
    text = " ".join((history[-1].get("content") or "").casefold().split())
    return text.strip("❌✅ *").rstrip(".!")


def _build_feedback(text: str, history) -> str | None:
    status = _last_status(history)
    if _BUILD_FAILED.fullmatch(status):
        return "build_feedback"
    if _BUILD_OK.fullmatch(status) and re.search(r"[🙄🤦😏]", text):
        return "ambiguous_feedback"
    return None


def short_cue(message: str, history=None) -> str | None:
    # Match the original turn, without stripping quoted examples or task payloads.
    text = " ".join(message.split())
    report = _REPORTED.fullmatch(text)
    if report and (report["own"] or "").lower() != "auch":
        return "reported_emotion"
    if _SELF_QUESTION.fullmatch(text) or _STYLE_QUESTION.fullmatch(text):
        return "assistant_feelings"
    if _PAUSE.fullmatch(text):
        return "request_pause"
    if _RESERVATION.fullmatch(text) or _UNDERSTATEMENT.fullmatch(text):
        return "qualified_feedback"
    if _PRAISE.fullmatch(text):
        return _build_feedback(text, history)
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
    return bool(_AMBIGUOUS.fullmatch(text) or _FOLLOWUP.fullmatch(text) or _PRAISE.fullmatch(text))


def cue_reply(kind: str, message: str, history=None) -> str:
    text = " ".join(message.split())
    if kind == "reported_emotion":
        match = _REPORTED.fullmatch(text)
        feeling = match["feeling"].lower()
        if match["own"]:
            return f"Du sagst, dass du selbst nicht {feeling} bist. Wie möchtest du darauf reagieren?"
        subject = match["nested"] or match["direct"] or match["subject"] or match["subordinate"]
        if match["direct"]:
            return f"{subject.capitalize()} sagt im Zitat, dass {subject.lower()} {feeling} ist. Möchtest du Hilfe bei einer Antwort?"
        return f"Du berichtest, dass {subject.lower()} {feeling} ist. Wie möchtest du darauf reagieren?"
    if kind == "assistant_feelings":
        if _STYLE_QUESTION.fullmatch(text):
            return "Für diese Antwort ist der Stil neutral. Die Stimmungsanzeige beschreibt meinen Antwortstil."
        return "Ich habe keine eigenen Gefühle. Ich kann aber zum Beispiel ruhig oder mitfühlend antworten."
    if kind == "request_pause":
        return "Alles klar, ich lasse dich in Ruhe."
    if kind == "qualified_feedback":
        if _RESERVATION.fullmatch(" ".join(message.split())):
            return "Was würdest du daran ändern?"
        return "Was gefällt dir daran, und wo siehst du noch Spielraum?"
    if kind == "build_feedback":
        if history[-1].get("role") == "assistant" and _last_status(history).endswith("war falsch"):
            return "Mein Vorschlag war falsch, tut mir leid. Welche Fehlermeldung kam beim Build zuerst?"
        return "Der Build ist fehlgeschlagen. Was steht in der ersten Fehlermeldung im Build-Log?"
    if kind == "mail_hint":
        if _FOLLOWUP.fullmatch(" ".join(message.split())):
            return MAIL_FOLLOWUP
        return MAIL_REPLY

    # Only use a clear status in the immediately preceding turn. Don't revive
    # an old incident after a topic change or turn an ambiguous cue into praise.
    if status := _last_status(history):
        if _BUILD_FAILED.fullmatch(status) or re.fullmatch(r"(?:der )?server ist ausgefallen", status):
            return "Ist das Problem inzwischen gelöst oder sollen wir noch einmal nachsehen?"
        status = re.sub(r"^entwarnung[,!:. ]+", "", status)
        if not re.search(r"[🙄🤦😏]", message) and (
            _BUILD_OK.fullmatch(status) or re.fullmatch(
                r"(?:der )?server läuft wieder|alles (?:ist )?wieder gut|das problem ist gelöst|alle dateien sind wieder da",
                status,
            )
        ):
            return "Alles klar. Falls doch noch etwas offen ist, sag gern Bescheid."
    return "Passt es für dich so, oder ist noch etwas offen?"
