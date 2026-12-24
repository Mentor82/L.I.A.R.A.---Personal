"""Explicit chat requests for personal tasks and their deadlines."""
from datetime import datetime, timedelta
import re

from .event_time import WEEKDAYS, parse_event_time

NOUN = r"(?:aufgabe|task|to-?do)"
CREATE = re.compile(
    r"^\s*(?:bitte\s+)?(?:"
    r"(?:erstelle?|mache?|lege?|füge?|trage?|add|create)\s+"
    r"(?:(?:mir|bitte|einen?|ein|a|an|neue[nrs]?|new)\s+)*"
    r"(?:(?P<priority>unwichtig|wichtig|dringend)e[nrs]?\s+)?" + NOUN + r"\b"
    r"|(?:neue[sr]?|new)\s+" + NOUN + r"\b|" + NOUN + r"\s*:)",
    re.I,
)
LIST = re.compile(
    r"^\s*(?:bitte\s+)?(?:"
    r"(?:(?:zeige?|show|liste|welche|was für|gib|habe ich|hab ich)\b.{0,65}\b|meine\s+(?:\w+\s+)?)"
    r"(?:aufgaben|tasks|to-?dos|aufgabenliste)\b"
    r"|(?:aufgaben|tasks|to-?dos)\s+(?:anzeigen|auflisten|übersicht)\b"
    r"|was (?:muss ich(?: (?:heute|morgen|noch))* (?:erledigen|tun)|ist zu tun)\s*[?.!]*$)",
    re.I,
)
TAG = re.compile(r"(?<!\w)#([^\W\d][\w-]*)")
QUOTED = re.compile(r"""["„“»']([^"“”«']+)["“”«']""")
PRIORITY = re.compile(
    r"\b(?:(?:mit\s+)?(?:priorität|prio)\s*:?\s*(hoch|mittel|niedrig|high|medium|low)"
    r"|(?:mit\s+)?(hoh|mittler|niedrig)e[rn]?\s+priorität"
    r"|(nicht\s+(?:wichtig|dringend)|unwichtig|dringend|wichtig|urgent|asap))\b", re.I,
)
WHEN = re.compile(
    r"\b(?:fällig(?:keit)?\s*:?\s*)?(?:bis\s+|am\s+|für\s+)?"
    r"(?:heute|übermorgen|morgen|(?:nächste[nsrm]?\s+(?:woche\s+)?)?(?:"
    + "|".join(WEEKDAYS) + r")|\d{1,2}\.\d{1,2}\.(?:\d{4})?(?!\d)|in\s+\d+\s+(?:minuten?|stunden?))(?!\w)",
    re.I,
)
CLOCK = re.compile(r"\b(?:(?:um|bis)\s+\d+(?::\d+)?(?:\s*uhr)?|\d+:\d+(?:\s*uhr)?|\d+\s*uhr)\b", re.I)


def task_intent(message):
    match = CREATE.match(message)
    if match:
        body = QUOTED.sub(" ", message[match.end():])
        if "?" in body or re.search(r"\b(?:nicht\s+(?:anlegen|erstellen)|doch nicht|keine? aufgabe)\b", body, re.I):
            return None
        return "create_task"
    if LIST.match(message) and not re.search(r"\b(?:keine|nicht anzeigen|nicht auflisten)\b", message, re.I):
        return "list_tasks"
    return None


def task_details(message: str, now: datetime):
    prefix = CREATE.match(message)
    body = message[prefix.end():].strip(" :") if prefix else message
    parts = re.split(r"\s+beschreibung:\s*", body, maxsplit=1, flags=re.I)
    body = parts[0]
    description = parts[1] if len(parts) > 1 else ""
    if prefix and re.match(r"^(?:bitte\s+)?(?:lege?|füge?|trage?)\b", message.strip(), re.I):
        body = re.sub(r"^(?:an|hinzu|ein)\s*:\s*", "", body, flags=re.I)
    quoted = QUOTED.search(body)
    if quoted:
        body = body[:quoted.start()] + " " + body[quoted.end():]
    tags = list(dict.fromkeys(TAG.findall(body)))
    body = TAG.sub(" ", body)
    priority = "medium"
    level = PRIORITY.search(body)
    label = next(filter(None, level.groups())) if level else prefix and prefix["priority"]
    if label:
        label = label.lower()
        if label.startswith(("nicht", "unwichtig", "niedrig", "low")):
            priority = "low"
        elif not label.startswith(("mittel", "mittler", "medium")):
            priority = "high"
    body = PRIORITY.sub(" ", body)
    if re.search(r"\b\d{1,2}\.\d{1,2}\.\d{1,3}\b|\bbis\s+\d{4}-\d", body):
        return {"clarification": "Bitte gib das Fälligkeitsdatum im Format TT.MM.JJJJ an."}
    days = WHEN.findall(body)
    body = WHEN.sub(" ", body)
    clocks = CLOCK.findall(body)
    body = CLOCK.sub(" ", body)
    due = None
    if (len(days) > 1 or len(clocks) > 1 or
            re.search(r"\bfällig(?:keit)?\b|\bbis\s+\d+\.\d+|\bbis\s*$", body, re.I)):
        return {"clarification": "Wann genau soll die Aufgabe fällig sein?"}
    if days or clocks:
        day = days[0] if days else ""
        clock = re.sub(r"^bis\s+", "um ", clocks[0], flags=re.I) if clocks else ""
        if not clock and not re.search(r"\bin\s+\d+", day, re.I):
            clock = "um 23:59"
        try:
            due, _ = parse_event_time(day + " " + clock, now)
        except (ValueError, OverflowError):
            return {"clarification": "Bitte gib ein gültiges Fälligkeitsdatum und eine gültige Uhrzeit an."}

    title = quoted[1].strip() if quoted else " ".join(body.split()).strip(" :;,.-!")
    if not quoted and re.match(r"^(?:bitte\s+)?(?:lege?|füge?|trage?)\b", message.strip(), re.I):
        title = re.sub(r"\s+(?:an|hinzu|ein)$", "", title, flags=re.I)
    if not title or title.lower() in {"an", "hinzu", "ein"} or len(title) > 255:
        return {"clarification": "Welchen Titel soll die Aufgabe haben? Bitte verwende 1 bis 255 Zeichen."}
    return dict(title=title, description=description.strip(), tags=tags, priority=priority, due_date=due)


def task_filters(message: str, now: datetime):
    text = message.lower()
    filters = {}
    if re.search(r"\b(?:offen\w*|unerledigt\w*|ausstehend\w*|nicht erledigt\w*)\b", text):
        filters["completed"] = False
    elif re.search(r"\b(?:erledigt\w*|abgeschlossen\w*)\b", text):
        filters["completed"] = True
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if "überfällig" in text:
        filters.update(completed=False, before=now)
    elif re.search(r"\b(?:heute|morgen|übermorgen)\b", text):
        day = today + timedelta(days=2 if "übermorgen" in text else int("morgen" in text))
        filters.update(since=day, before=day + timedelta(days=1))
        filters.setdefault("completed", False)
    elif "diese woche" in text:
        filters.update(since=today, before=today + timedelta(days=7))
        filters.setdefault("completed", False)
    return filters
