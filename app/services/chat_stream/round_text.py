"""Render tool rounds once without changing the model's conversation history."""
import re

from services.answer_quality import AnswerQuality

# Delay only a possible checklist in the first round. A tool event may arrive
# after the model has already sent the corresponding Markdown.
_CHECKBOX_START = re.compile(r"(?m)^[ \t]*[-*+][ \t]*(?:\[|$)")
_ITEM = re.compile(r"^[ \t]{0,3}(?:[-*+]|\d+[.)])\s+(?:\[([ xX])\]\s+)?(.+?)\s*$")
_INTRO = re.compile(
    r"(?:#{1,6}\s*)?(?:hier (?:ist|sind|kommt) .{0,55})?(?:checkliste|schritte|aufgabenliste)\s*:?", re.I
)


def _matches(items, tasks) -> bool:
    if len(items) != len(tasks):
        return False
    for (mark, label), task in zip(items, tasks):
        if label.strip() != task.get("label"):
            return False
        if mark is None:
            if len(items) == 1:
                return False
        elif (mark != " ") != task.get("done"):
            return False
    return True


def _next_fence(line: str, fence: str | None) -> str | None:
    if fence:
        marker = line.strip()
        if len(marker) >= len(fence) and not marker.rstrip(fence[0]):
            return None
        return fence
    match = re.match(r"^ {0,3}(~{3,}|\x60{3,})", line)
    return match[1] if match else None


def _without_checklist(text: str, tasks: list[dict], prefix: str) -> str:
    """Drop a matching list as a unit. Preserve examples, changes and partial lists."""
    lines = text.splitlines(keepends=True)
    kept = []
    fence = None
    for line in prefix.splitlines():
        fence = _next_fence(line, fence)
    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _next_fence(line, fence)
        if fence or not _ITEM.match(line):
            kept.append(line)
            i += 1
            continue
        start = i
        items = []
        while i < len(lines):
            if match := _ITEM.match(lines[i]):
                items.append(match.groups())
            elif lines[i].strip():
                break
            i += 1
        if not _matches(items, tasks):
            kept.extend(lines[start:i])
            continue

        while kept and not kept[-1].strip():
            kept.pop()
        if kept and _INTRO.fullmatch(kept[-1].strip().strip("*")):
            kept.pop()
        if kept and i < len(lines) and kept[-1].strip():
            kept.append("\n")
    return "".join(kept)


def _join_round(previous: str, current: str, *, final: bool) -> str | None:
    """Wait only while new text could repeat a complete sentence or paragraph."""
    prior = previous.strip()
    if not prior:
        return current
    new = current.lstrip()
    if not new:
        return "" if final else None
    starts = [0] + [m.end() for m in re.finditer(r"(?<=[.!?:])\s+|\n+", prior)]
    for start in starts:
        tail = prior[start:]
        if not final and tail.startswith(new):
            return None
        if new.rstrip() == tail:
            return "" if final else None
        # A partial word, a changed result or a shared phrase is not an echo.
        if new.startswith(tail) and new[len(tail)].isspace():
            if tail.endswith((".", "!", "?", ":")) or new[len(tail)] in "\r\n":
                new = new[len(tail):].lstrip()
                break
    trailing = len(previous) - len(previous.rstrip("\n"))
    return "\n" * max(0, 2 - trailing) + new


class RoundText:
    """Keep the original turn for tool history and emit only displayable deltas."""

    def __init__(self, previous: str, quality: AnswerQuality | None = None):
        self.previous = previous
        self.quality = quality
        self.raw = ""
        self.sent = 0
        self.buffering = False

    def feed(self, part: str, tasks: list[dict] | None) -> str:
        self.raw += part
        if self.quality and self.quality.hold(self.raw):
            return ""
        if self.buffering or tasks:
            self.buffering = True
            return ""

        # A tool may arrive after Markdown. Keep a possible checkbox line
        # until we know if a separate checklist was actually displayed.
        start = self.raw.rfind("\n", 0, self.sent) + 1
        match = _CHECKBOX_START.search(self.raw, start)
        end = len(self.raw)
        if match:
            end = max(self.sent, match.start())
            self.buffering = "[" in self.raw[match.start():match.end()]
        delta = self.raw[self.sent:end]
        if not self.sent:
            delta = _join_round(self.previous, delta, final=False)
            if delta is None:
                return ""
        self.sent = end
        return delta

    def finish(self, tasks: list[dict] | None, *, terminal=True) -> str:
        checked = self.quality.finish(self.raw) if terminal and self.quality else self.raw
        pending = checked[self.sent:]
        if not pending:
            return ""
        if tasks:
            pending = _without_checklist(pending, tasks, self.raw[:self.sent])
        if self.sent:
            return pending
        return _join_round(self.previous, pending, final=True) or ""
