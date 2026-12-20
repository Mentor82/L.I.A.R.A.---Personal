"""Explicit note commands shared by both chat endpoints."""
import re

_CREATE = re.compile(
    r"^(?:bitte\s+)?(?:"
    r"(?:erstelle?|mache?|schreibe?|speichere?|lege?)\s+(?:mir\s+)?(?:bitte\s+)?"
    r"(?:eine\s+)?(?:neue\s+)?(?:angepinnte\s+)?notiz\b(?:\s+an\b(?=\s*[:„\"]|$))?|"
    r"(?:create|add|write|save)\s+(?:a\s+)?(?:new\s+)?note\b|"
    r"neue\s+(?:notiz|erinnerung)\b|(?:notiz|note)\s*(?=:)|"
    r"notiere?\b(?:\s+(?:mir|dir)\b)?|merke?\s+(?:dir|es)\b(?:,?\s+dass\b)?|"
    r"schreibe?\s+(?:mir\s+)?auf\b|create\s+(?:a\s+)?reminder\b)", re.I)
REMINDER = re.compile(r"^(?:bitte\s+)?(?:erinnere?\s+mich(?:\s+an)?|remind\s+me(?:\s+to)?)\b", re.I)
_LIST = re.compile(
    r"^(?:bitte\s+)?(?:(?:zeige?|liste|öffne|suche?|finde?|welche|was für|show|list|search)"
    r"\s+(?:(?:mir|in|bitte|alle|die|meine[nr]?|my|all|archivierten?|angepinnten?|aktiven?)\s+)*"
    r"(?:notizen|notes|erinnerungen)\b|meine\s+notizen[.!?]?$|"
    r"notizen\s+(?:anzeigen|auflisten|übersicht)\b)", re.I)
_TAGS = re.compile(r"(?<!\S)(?:#[^\W\d][\w-]*[ \t,]*)+[.!]?$")
_CATEGORY = re.compile(r"(?:^|[\s,;])(?:in\s+(?:der\s+)?)?(?:kategorie|category)\s*:\s*([^\n]+)$", re.I)
_TITLE = re.compile(r'^(?:(?:mit\s+(?:dem\s+)?)?(?:titel|title)\s*:?\s*)?(?:"([^"]+)"|„([^“]+)“|«([^»]+)»|“([^”]+)”|»([^«]+)«|\x27([^\x27]+)\x27)', re.I)


def note_intent(message):
    text = message.strip()
    if _LIST.match(text) and not re.search(r"\bnicht (?:anzeigen|auflisten)\b", text, re.I):
        return "list_notes"
    match = _CREATE.match(text) or REMINDER.match(text)
    if match:
        tail = text[match.end():].strip()
        if re.match(r"^(?:bitte\s+)?(?:nicht|keine?|never|don't)\b", tail, re.I) or tail == "?":
            return None
        if not tail.startswith(":") and re.search(r"\b(?:doch nicht|nicht (?:erstellen|anlegen|speichern))\b", tail, re.I):
            return None
        return "create_note"
    return None


def split_metadata(text):
    tags = []
    # Accept both "#tag Kategorie: X" and "Kategorie: X #tag".
    category = _CATEGORY.search(text)
    if category and "#" not in category[1]:
        text = text[:category.start()].rstrip()
    else:
        category = None
    suffix = _TAGS.search(text)
    if suffix:
        seen = set()
        for tag in re.findall(r"#([\w-]+)", suffix.group()):
            if tag.casefold() not in seen:
                tags.append(tag)
                seen.add(tag.casefold())
        text = text[:suffix.start()].rstrip()
    if category:
        return text, category[1].strip(), tags
    category = _CATEGORY.search(text)
    if category:
        return text[:category.start()].rstrip(), category[1].strip(), tags
    return text, None, tags


def note_details(message):
    text = message.strip()
    command = _CREATE.match(text) or REMINDER.match(text)
    body = text[command.end():].strip() if command else text
    body, category, tags = split_metadata(body.removeprefix(":").strip())
    title = _TITLE.match(body)
    if title:
        name = next(group for group in title.groups() if group).strip()
        body = re.sub(r"^(?:\s*[:,–-]\s*)?(?:(?:mit\s+(?:dem\s+)?)?(?:inhalt|content)\s*:\s*)?",
                      "", body[title.end():].strip(), flags=re.I).strip() or name
    else:
        name = body.partition("\n")[0][:80].strip()
    if not name or not body:
        return {"clarification": "Was soll ich in der Notiz festhalten?"}
    if len(name) > 255 or len(category or "") > 100:
        return {"clarification": "Bitte kürze den Titel auf 255 und die Kategorie auf 100 Zeichen."}
    if not category:
        for folder, pattern in (("meetings", "meeting|besprechung|call|protokoll"),
                                ("ideas", "idee|idea|brainstorm"), ("shopping", "einkauf|shopping"),
                                ("health", "arzt|doctor|health|gesundheit")):
            if re.search(r"\b(?:" + pattern + ")", name + " " + body, re.I):
                category = folder
                break
    return dict(title=name, content=body, tags=tags, category=category,
                is_pinned=bool(command and "angepinnte" in command.group().lower()))
