"""Resolve clock requests without executing arbitrary model-supplied format strings."""
import re
from datetime import datetime

import pytz

from services.prompt_builder import MONTHS_DE, WEEKDAYS_DE, build_temporal_context

DEFAULT_ZONE = "Europe/Berlin"
_CLOCK_QUESTION = re.compile(
    r"\b(?:wie spät (?:ist|haben)|wie\s*viel uhr (?:ist|haben)|what time is|aktuelle uhrzeit)\b", re.I
)
_LOCAL = re.compile(
    r"\b(?:bei mir|meiner zeitzone|meine ortszeit)\b|"
    r"^(?:wie spät|wie\s*viel uhr) (?:ist es|haben wir)(?: gerade| jetzt)?[?!. ]*$", re.I
)


def is_clock_question(message: str) -> bool:
    return bool(_CLOCK_QUESTION.search(message))


def temporal_prompt(message: str, tools_enabled: bool = True) -> str:
    """Keep the server's wall clock out of answers about a user's local time."""
    if tools_enabled and is_clock_question(message):
        return (
            "Für die aktuelle Uhrzeit nutze get_current_time, falls noch kein Ergebnis vorliegt. "
            "Ohne Ortsangabe lass timezone weg. Verwende ausschließlich formatted und timezone "
            "aus dem Ergebnis. Bei 'nur die Uhrzeit' gib formatted ohne Zusatz oder Markdown aus."
        )
    return f"Aktuelle Zeit: {build_temporal_context()}"


# Only these fixed templates reach strftime. The public tool schema stays full/date/time.
_LAYOUTS = {
    "HH:mm:ss": ("time", "%H:%M:%S"),
    "HH:mm": ("time", "%H:%M"),
    "hh:mm:ss A": ("time", "%I:%M:%S %p"),
    "hh:mm A": ("time", "%I:%M %p"),
    "YYYY-MM-DD": ("date", "%Y-%m-%d"),
    "DD.MM.YYYY": ("date", "%d.%m.%Y"),
    "YYYY-MM-DD HH:mm:ss": ("full", "%Y-%m-%d %H:%M:%S"),
    "DD.MM.YYYY HH:mm:ss": ("full", "%d.%m.%Y %H:%M:%S"),
}
_FORMATS = {key: pair for name, pair in _LAYOUTS.items() for key in (name, pair[1])}
_PATTERN = re.compile(r"(?<![\w%])(?:" + "|".join(map(re.escape, sorted(_FORMATS, key=len, reverse=True))) + r")(?![\w:])")
_MODE = re.compile(r"\b(?:format|format_type|ausgabeformat)\s*[=:]?\s*[\x60'\"]?(full|date|time)\b", re.I)
_HOURS = re.compile(r"\b(12|24)\s*[- ]?\s*(?:h\b|stunden|hour)", re.I)
_SECONDS = re.compile(r"\b(mit|ohne|with|without) (?:seconds|sekunden)\b", re.I)
_ZONE = re.compile(r"(?<![\w/])(?:[A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+|UTC|GMT)(?![\w/+:-])", re.I)
_CITIES = {zone.rsplit("/", 1)[1].replace("_", " ").casefold(): zone
           for zone in pytz.common_timezones if "/" in zone and not zone.startswith(("US/", "Canada/"))}
_CITIES.update({"tokio": "Asia/Tokyo", "wien": "Europe/Vienna", "zürich": "Europe/Zurich"})
_CITY = re.compile(
    r"(?:\b(?:in|für|und|oder|for|and|or|zeitzone|timezone)\s*[:=]?\s+|,\s*)("
    + "|".join(map(re.escape, sorted(_CITIES, key=len, reverse=True))) + r")\b(?!/)", re.I,
)


def canonical_format(value: str) -> str:
    value = value.strip()
    return _FORMATS[value][0] if value in _FORMATS else value.lower()


def _requested_format(message: str, preferences: str, model: str) -> str:
    mode = _MODE.search(message)
    if mode and mode[1].lower() != "time":
        return mode[1].lower()
    explicit = _PATTERN.search(message)
    if explicit:
        return explicit[0]
    if re.search(r"\b(?:nur (?:das )?datum|welches datum|datum ohne uhrzeit)\b", message, re.I):
        return "date"
    if re.search(r"\b(?:datum und uhrzeit|uhrzeit und datum)\b", message, re.I):
        return "full"

    seconds = _SECONDS.search(message)
    hours = _HOURS.search(message)
    clock = re.search(r"\b(?:wie spät|wie viel uhr|wieviel uhr|uhrzeit|what time)\b", message, re.I)
    if not (mode or clock or seconds or hours or canonical_format(model) == "time"):
        return model
    preferred = _PATTERN.search(preferences)
    if preferred and canonical_format(preferred[0]) == "time":
        model = preferred[0]
    hours = hours or _HOURS.search(preferences)
    seconds = seconds or _SECONDS.search(preferences)
    template = _FORMATS.get(model, ("time", "%H:%M:%S"))[1]
    twelve = hours[1] == "12" if hours else "%I" in template
    precise = seconds[1].lower() in ("mit", "with") if seconds else "%S" in template
    return ("%I" if twelve else "%H") + ":%M" + (":%S" if precise else "") + (" %p" if twelve else "")


def _zones(text: str) -> set[str]:
    zones = set()
    for match in _ZONE.finditer(text):
        try:
            zones.add(pytz.timezone(match[0]).zone)
        except pytz.UnknownTimeZoneError:
            continue
    for match in _CITY.finditer(text):
        zone = _CITIES.get(match[1].casefold())
        if zone:
            zones.add(zone)
    return zones


def clock_parameters(params: dict, message: str, preferences: str) -> dict:
    """Preserve the model's target for multi-zone questions and other named places."""
    result = dict(params)
    result["format"] = _requested_format(message, preferences, params.get("format", "full").strip())
    targets = _zones(message)
    if len(targets) == 1:
        result["timezone"] = next(iter(targets))
    elif not targets and (not params.get("timezone") or params["timezone"] == DEFAULT_ZONE
                          or (_LOCAL.search(message.strip()) and params["timezone"] in pytz.all_timezones_set)):
        # A city mentioned in an unrelated instruction is not a timezone setting.
        preferred = _zones(" ".join(
            line for line in re.split(r"[.\n;]", preferences)
            if re.search(r"\b(?:zeitzone|timezone|time zone|ortszeit|uhrzeit|zeitangaben)\b", line, re.I)
        ))
        if len(preferred) == 1:
            result["timezone"] = next(iter(preferred))
        else:
            result.pop("timezone", None)
    return result


def read_clock(params: dict) -> dict:
    zone = params.get("timezone", DEFAULT_ZONE)
    try:
        now = datetime.now(pytz.timezone(zone))
    except pytz.UnknownTimeZoneError:
        return {"error": f"Unknown timezone: {zone}", "available_timezones": pytz.common_timezones[:10]}
    layout = params.get("format", "full").strip()
    mode = canonical_format(layout)
    weekday = WEEKDAYS_DE[now.weekday()]
    date = now.strftime("%d.%m.%Y")
    time = now.strftime("%H:%M:%S")
    result = {"timestamp": now.isoformat(), "timezone": zone}
    if layout in _FORMATS:
        result["formatted"] = now.strftime(_FORMATS[layout][1])
    elif mode == "date":
        result["formatted"] = date
    elif mode == "time":
        result["formatted"] = time
    elif mode == "full":
        result["formatted"] = f"{weekday}, {now.day:02d}. {MONTHS_DE[now.month]} {now.year}, {time} Uhr"
    else:
        return {"error": "Unsupported clock format"}
    if mode == "full":
        result.update(date=date, time=time, weekday=weekday)
    return result
