"""German calendar expressions in the local time used by CalendarView."""
from datetime import datetime, timedelta
import re

WEEKDAYS = ("montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag")
DAY = r"\b(" + "|".join(WEEKDAYS) + r")\b"
DATE = r"\b(\d{1,2})\.(\d{1,2})\.(?:(\d{4})\b|(?!\d))"
CLOCK = r"(\d+)(?::(\d+))?"
RANGE = rf"\b(?:von\s+)?{CLOCK}\s*(?:uhr\s*)?bis\s+{CLOCK}\s*(?:uhr\b)?"
TIME = rf"\bum\s+{CLOCK}\b|(?<![\d:])(\d+):(\d+)\b|\b(\d+)\s*(?:uhr|h)\b"
DURATION = re.compile(
    r"\b(?:für\s+|dauer:?\s*)?(\d+)\s*(stunden?|std|minuten?|min)\b"
    r"(?:\s+(?:und\s+)?(\d+)\s*(?:minuten?|min)\b)?"
)


def without_schedule(message: str) -> str:
    """Remove scheduling expressions before deriving an unquoted title."""
    for pattern in (DATE, RANGE, TIME, DURATION.pattern, DAY,
                    r"\b(?:heute|übermorgen|morgen|nächste[nsrm]?(?:\s+woche)?)\b"):
        message = re.sub(pattern, " ", message, flags=re.IGNORECASE)
    message = " ".join(message.split()).strip(" .,")
    return re.sub(r"(?:\s+(?:am|für|um|von|ab|uhr|an|in|ein))+$", "", message, flags=re.IGNORECASE)


def _day(text, now):
    if len(set(re.findall(DAY, text))) > 1 or len(re.findall(DATE, text)) > 1:
        raise ValueError("Multiple dates")
    weekday = re.search(DAY, text)
    target = WEEKDAYS.index(weekday[1]) if weekday else None
    explicit = re.search(DATE, text)
    if explicit:
        day, month, year = explicit.groups()
        date = now.replace(year=int(year or now.year), month=int(month), day=int(day))
        if not year and date.date() < now.date():
            date = date.replace(year=now.year + 1)
        if target is not None and date.weekday() != target:
            raise ValueError("Conflicting weekday")
        return date
    if re.search(r"\bheute\b", text):
        return now
    if re.search(r"\bübermorgen\b", text):
        return now + timedelta(days=2)
    if target is not None:
        delta = target - now.weekday()
        if re.search(r"\bnächste[nsrm]?\s+(?:woche|" + DAY + ")", text):
            delta += 7
        else:
            delta %= 7
        return now + timedelta(days=delta)
    if re.search(r"\bmorgen\b", text):
        return now + timedelta(days=1)
    if re.search(r"\bnächste\s+woche\b", text):
        return now + timedelta(days=7)
    return now


def _at(day, hour, minute):
    if minute is not None and len(minute) != 2:
        raise ValueError("Invalid minute")
    return day.replace(hour=int(hour), minute=int(minute or 0), second=0, microsecond=0)


def parse_event_time(message: str, now: datetime):
    text = re.sub(r'"[^"]*"', " ", message.lower())
    relative = re.search(r"\bin\s+(\d+)\s*(stunden?|std|minuten?|min)\b", text)
    if relative:
        amount = int(relative[1]) * (1 if relative[2].startswith("min") else 60)
        if not amount:
            raise ValueError("Invalid offset")
        text = text[:relative.start()] + text[relative.end():]
    if re.search(r"\b\d{1,2}\.\d{1,2}\.\d{1,3}\b", text):
        raise ValueError("Ambiguous year")
    if re.search(r"\b(?:heute|morgen|übermorgen)\s+(?:oder|und)\s+(?:heute|morgen|übermorgen)\b", text):
        raise ValueError("Multiple days")
    day = _day(text, now)
    interval = re.search(RANGE, text)
    duration = DURATION.search(text)
    if relative and (interval or re.search(TIME, text) or day != now):
        raise ValueError("Conflicting times")
    if interval:
        start = _at(day, interval[1], interval[2])
        end = _at(day, interval[3], interval[4])
        if end < start:
            end += timedelta(days=1)
        if end == start or duration or re.search(TIME, text[interval.end():]):
            raise ValueError("Ambiguous interval")
        return start, end

    clock = re.search(TIME, text)
    start = _at(day, "9", None)
    if relative:
        start = now.replace(second=0, microsecond=0) + timedelta(minutes=amount)
    if clock:
        if re.search(TIME, text[clock.end():]):
            raise ValueError("Multiple times")
        hour, minute, plain, minutes, full = clock.groups()
        start = _at(day, hour or plain or full, minute or minutes)
    length = 60
    if duration:
        if duration.start() and text[duration.start() - 1] in ",.-":
            raise ValueError("Invalid duration")
        amount, unit, extra = duration.groups()
        length = int(amount) * (1 if unit.startswith("min") else 60) + int(extra or 0)
        if length <= 0:
            raise ValueError("Invalid duration")
    return start, start + timedelta(minutes=length)
