"""Conservative checks shared by streaming and non-streaming chat."""
import json
import re


_REPEAT_REQUEST = re.compile(
    r"\b(?:wiederhol\w*|mehrmals|erneut|nochmal\w*|zweimal|dreimal|doppelt|repeat\w*|twice|"
    r"gedicht|lied|refrain|dialog|zitat|wörtlich|wortgetreu|transkript|beispiel|code)\b|\d+\s*(?:x|mal)\b", re.I
)
_UNIT = re.compile(r"^\s*([^\n.!?\x60<>*#|]{5,150}[.!?])")
_ONLY = r"\b(?:nur|ausschließlich|lediglich|only)\s+(?:noch\s+)?(?:die |das |der |the )?"
_JSON = re.compile(_ONLY + r"(?:als )?(?:gültiges |valid )?json\b", re.I)
_NUMBER = re.compile(_ONLY + r"(?:eine zahl|zahl|ergebnis als zahl|number)\b", re.I)
_CLOCK_ONLY = re.compile(_ONLY + r"(?:(?:aktuelle|heutige)s? )?(?:uhrzeit|datum|zeit|time|date|hh:mm|%H:%M)\b", re.I)
_CLOCK = re.compile(r"\b(?:get_current_time|wie spät|wie\s*viel uhr|uhrzeit|what time|heutige[s]? datum)\b", re.I)
_TIME = re.compile(r"(?<!\d)\d{1,2}\s*:\s*\d\d(?:\s*:\s*\d\d)?(?:\s*[AP]M)?(?!\d)", re.I)
_COMPLEX = re.compile(r"\b(?:morgen|gestern|in \d+ minuten|später|früher|beispiel|erkläre|vergleiche|rechne|termin|wecker|zeitspanne|tabelle|code|json)\b", re.I)


def _echo(text: str) -> tuple[str, bool]:
    """Return a single sentence and whether the rest could still be copies."""
    if len(text) > 1024:
        return "", False
    match = _UNIT.match(text)
    if not match:
        return "", False
    unit = match[1]
    rest = text[match.end():].lstrip()
    if not rest:
        return "", match.end() < len(text)
    while rest.startswith(unit):
        rest = rest[len(unit):].lstrip()
        if not rest:
            return text[:match.end()], True
    return "", unit.startswith(rest)


class AnswerQuality:
    def __init__(self, message: str):
        self.message = message
        self.json_only = bool(_JSON.search(message))
        self.number_only = bool(_NUMBER.search(message))
        self.check_echo = not (_REPEAT_REQUEST.search(message) or self.json_only)
        self.clock_only = bool(_CLOCK_ONLY.search(message))
        self.clock = None
        self.calls = 0

    def observe(self, name: str, result: dict):
        self.calls += 1
        self.clock = None
        if not result.get("success"):
            return
        if (self.calls == 1 and name == "get_current_time"
                and (self.clock_only or _CLOCK.search(self.message))
                and not _COMPLEX.search(self.message)):
            data = result.get("result")
            if isinstance(data, dict) and isinstance(data.get("formatted"), str):
                self.clock = data["formatted"]

    def hold(self, text: str) -> bool:
        if self.json_only:
            return len(text) <= 8192 and (not text.strip() or text.lstrip().startswith("`"))
        if self.clock or self.number_only:
            return len(text) <= 1024
        return self.check_echo and _echo(text)[1]

    def finish(self, text: str) -> str:
        if self.json_only and len(text) <= 8192:
            fenced = re.fullmatch(r"\s*\x60{3}(?:json)?\s*(.*?)\s*\x60{3}\s*", text, re.S | re.I)
            if fenced:
                try:
                    json.loads(fenced[1])
                except (ValueError, RecursionError):
                    return text
                return fenced[1]
            return text
        if self.number_only and len(text) <= 1024:
            number = re.fullmatch(r"\s*(\*\*|\x60)?([+-]?\d+(?:[.,]\d+)?)(?(1)\1)\s*", text)
            if number:
                return number[2]
        if self.check_echo:
            text = _echo(text)[0] or text
        if self.clock and text.strip() and len(text) <= 500:
            if self.clock_only and not re.search(r"\b(?:danach|anschließend|zusätzlich|außerdem|sowie|und|and)\b", self.message, re.I):
                return self.clock
            times = list(_TIME.finditer(text))
            expected = _TIME.fullmatch(self.clock)
            if expected and len(times) == 1 and not re.search(r"[\x60]{3}|https?://", text):
                match = times[0]
                if re.search(r"\b(?:termin|wecker|beginnt|endet|morgen|gestern|abfahrt)\b", text, re.I):
                    return text
                if (_TIME.fullmatch(text.strip(" \n*.")) or
                        re.search(r"\b(?:ist|uhrzeit|aktuell|gerade|zeit|time|now|is)\b", text[:match.start()], re.I)):
                    text = text[:match.start()] + self.clock + text[match.end():]
        return text
