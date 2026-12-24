"""Per-request scheduling for validated tool calls. No state shared across users."""
import asyncio
import hashlib
import json
import re
import time
from dataclasses import dataclass

READS = frozenset({"list_tasks", "list_calendar_events", "list_notes"})
WRITES = frozenset({
    "create_task", "create_calendar_event", "create_note", "update_task_status",
    "store_memory", "correct_memory", "workspace_propose_change",
    "workspace_propose_dependency_change", "create_file", "delete_file", "replace_chunk",
})
PLAN = (
    "Plane mehrteilige Aufträge in notwendigen Schritten. Fordere unabhängige Abfragen "
    "von Aufgaben, Kalender und Notizen zusammen an. Warte bei Abhängigkeiten auf das "
    "Ergebnis des vorherigen Schritts. Verwende vorhandene Ergebnisse. Korrigiere bei "
    "einem Parameterfehler nur das betroffene Argument anhand bestätigter Angaben. "
    "Wiederhole keine Schreibaktion, auch bei unklarem Ausgang. Umgehe keine Sperren. "
    "Lass nicht benötigte optionale Filter ganz weg. Nutze für ungefilterte Listen {}. "
    "Eine ungeprüfte oder fehlgeschlagene Abfrage ist kein leeres Ergebnis. "
    "Berichte zum Schluss knapp, was erledigt, fehlgeschlagen oder noch offen ist."
)


@dataclass
class Operation:
    call: dict
    name: str
    args: dict
    key: str
    result: object = None
    skipped: bool = False
    reused: bool = False

    @property
    def failed(self):
        return isinstance(self.result, dict) and (
            "error" in self.result or self.result.get("success") is False
        )


class ToolRun:
    """Group only independent reads. Every other operation is a barrier."""

    def __init__(self, writes=(), request=""):
        self.reuse = not re.search(
            r"\b(?:nochmals?|erneut|aktualisier\w*|wiederholt|neu abrufen|refresh|again|recheck)\b",
            request, re.I,
        )
        self.named_reads = set(re.findall(r"\b(?:list_tasks|list_calendar_events|list_notes)\b", request))
        self.observed = set()
        self.writes = set(writes)
        self.commands = set()
        self.cache = {}
        self.failures = set()
        self.receipts = []
        self.executions = 0
        self.recovered_empty = False

    def remaining_reads(self, offered):
        """Narrow the existing offer after a stalled batch, never add tools."""
        if len(self.named_reads) < 2:
            return None
        remaining = self.named_reads - self.observed
        return [t for t in offered or () if t["function"]["name"] in remaining] or None

    def recover_empty(self, offered, messages):
        """One bounded repair after a completed, empty read-only round."""
        pending = self.remaining_reads(offered)
        if not pending or not self.observed or self.recovered_empty or self.writes or self.commands:
            return None
        self.recovered_empty = True
        names = ", ".join(t["function"]["name"] for t in pending)
        messages.append({"role": "user", "content": (
            f"Die Antwort war leer. Prüfe nur noch benötigte offene Abfragen ({names}). "
            "Nutze die bisherigen Ergebnisse und schließe die Antwort ab."
        )})
        return pending

    def groups(self, calls):
        group = []
        for call in calls:
            fn = call["function"]
            name, args = fn["name"], fn.get("arguments") or {}
            # An omitted optional priority is not a request for "low".
            if name == "list_tasks" and args.get("priority") == "":
                args = {k: v for k, v in args.items() if k != "priority"}
            key = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
            if group and (name not in READS or len(group) == 3 or any(op.key == key for op in group)):
                yield group
                group = []
            op = Operation(call, name, args, key)
            if name not in READS:
                self.cache.clear()
                self.observed.clear()
            if key in self.writes or key in self.failures:
                op.skipped = True
                op.result = {"success": False, "error": "Nicht erneut ausgeführt. Voriges Ergebnis prüfen."}
            elif self.reuse and key in self.cache:
                stamp, value = self.cache[key]
                if time.monotonic() - stamp < 30:
                    op.skipped = op.reused = True
                    op.result = value
            if name in READS:
                group.append(op)
            else:
                yield [op]
        if group:
            yield group

    async def execute(self, group, invoke):
        async def run(op):
            if op.skipped:
                return
            self.executions += 1
            if op.name == "run_terminal_command":
                self.commands.add(op.key)  # Do not replay a command after resuming.
            if op.name in WRITES:
                self.writes.add(op.key)
            try:
                op.result = await invoke(op.name, op.args)
            except Exception:
                op.result = {"success": False, "error": "Werkzeugfehler, Ergebnis unbekannt."}
            if op.failed:
                self.failures.add(op.key)
            elif op.name in READS:
                self.observed.add(op.name)
                self.cache[op.key] = (time.monotonic(), op.result)

        await asyncio.gather(*(run(op) for op in group))
        for op in group:
            if not op.skipped:
                receipt = op.name + (" fehlgeschlagen oder unklar" if op.failed else " erfolgreich")
                if not op.failed and isinstance(op.result, dict):
                    for key in ("task_id", "event_id", "note_id"):
                        if type(op.result.get(key)) is int:
                            receipt += f" ({key}={op.result[key]})"
                self.receipts.append(receipt)
