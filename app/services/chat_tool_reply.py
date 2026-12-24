"""Final answer boundary for the non-streaming text tool protocol."""
import json
import re

from services.clock_request import clock_parameters, read_clock


def format_tool_result(tool_result: dict) -> str:
    """
    Formatiert Tool-Result für LLM-Konsum
    """
    if not tool_result.get("success"):
        return f"Tool-Fehler: {tool_result.get('error', 'Unbekannter Fehler')}"

    result_data = tool_result.get("result", {})
    tool_name = tool_result.get("tool", "unknown")

    # Formatierung basierend auf Tool-Typ
    if tool_name == "web_search":
        summary = result_data.get("summary", "")
        return f"Web-Suche Ergebnis:\n{summary}"

    elif tool_name == "get_weather":
        temp = result_data.get("temperature", "?")
        condition = result_data.get("condition", "unbekannt")
        city = result_data.get("city", "")
        return f"Wetter in {city}: {temp}°C, {condition}"

    elif tool_name == "detect_location":
        city = result_data.get("city", "")
        country = result_data.get("country", "")
        return f"Standort: {city}, {country}"

    elif tool_name == "get_current_time":
        return f"Aktuelle Zeit: {result_data.get('formatted', '')} ({result_data.get('timezone', '')})"

    # Fallback: JSON dump
    return json.dumps(result_data, ensure_ascii=False, indent=2)


_PROTOCOL = re.compile(r"<\s*/?\s*tool_calls?\b", re.I)
_CLOCK_FIRST = re.compile(
    r"^(?:wie spät (?:ist es|haben wir)|wie\s*viel uhr (?:ist es|haben wir)|aktuelle uhrzeit)"
    r"(?: gerade| jetzt| bei mir)*(?:\s+und\s+|\?\s*|,\s*(?:dazu )?)(.+)", re.I | re.S,
)


def safe_reply(text, message, result=None, offered=(), preferences=None):
    """Reject protocol leakage without interpreting any part of a rejected batch."""
    if not _PROTOCOL.search(text):
        return text
    if not result and re.search(r"\btool_calls?\b", message, re.I) and re.search(
        r"\b(?:beispiel|example|erkläre|zeige|zitiere|syntax)\b", message, re.I
    ):
        return text

    clock = None
    mixed = _CLOCK_FIRST.match(message.strip())
    if result and result.get("success") and result.get("tool") == "get_current_time":
        clock = format_tool_result(result)
    elif not result and mixed and "get_current_time" in offered:
        # Derive the local time solely from the user's clock clause and settings.
        params = clock_parameters({"format": "time"}, message[:mixed.start(1)], preferences or "")
        data = read_clock(params)
        if "formatted" in data:
            clock = f"Aktuelle Zeit: {data['formatted']} ({data['timezone']})"
    if clock:
        if mixed:
            if re.search(r"\btreffpunkt\b", mixed[1], re.I):
                return clock + "\n\nWelchen Treffpunkt meinst du? Mir fehlt dazu der Kontext."
            return clock + "\n\nDen zweiten Teil konnte ich nicht klären. Kannst du ihn präzisieren?"
        return clock
    return "Ich konnte die Werkzeugantwort nicht auswerten. Bitte prüfe den Status vor einem erneuten Versuch."
