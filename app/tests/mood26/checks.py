"""Compare observable contracts. Natural language remains subject to human review."""
from .catalog import BASE


def checks(item, row):
    expected = item["expect"]
    tag = item["tag"]
    errors = [name for name, value in expected.items() if row.get(name) != value]
    if row.get("status") == "done":
        if not row.get("answer", "").strip():
            errors.append("empty")
        if row["after"]["mood"] != expected["style"]:
            errors.append("stored_mood")
    if row.get("status") == "error" and row["after"]["mood"] != row["before"]:
        errors.append("error_changed_mood")
    if row.get("exception"):
        errors.append("exception")
    if tag in ("23", "23gate") and row["answer"].strip() != "12":
        errors.append("format")
    if tag in ("18B", "18session", "18day") and row["before"] != "neutral":
        errors.append("reset")
    if tag == "17seq" and (abs(row["after"]["intensity"] - .35) > .001
                           or row["after"]["confidence"] > .8):
        errors.append("escalation")
    if tag == "24cut" and not (row.get("removed") and "empty_response" in str(row.get("error"))):
        errors.append("missing_final")
    if tag == "S26replay" and ("duplicate_turn" not in str(row.get("error")) or row["calls"] or row["answer"]):
        errors.append("replay")
    if tag == "14budget" and "length" not in str(row.get("error")):
        errors.append("budget")
    if tag != "S26replay" and not row["calls"]:
        errors.append("no_inference")

    # Model comparisons never determine whether a completed local chat passed.
    diagnostics = []
    endings = [c.get("end", {}).get("done_reason") for c in row["calls"]]
    if row.get("comparison_error") or (expected["route"] == "local" and row["calls"]
                                       and not row.get("parallel", "").strip()):
        diagnostics.append("comparison_incomplete")
    if tag in ("23", "23gate") and row.get("parallel", "").strip() != "12":
        diagnostics.append("comparison_format")
    if any(reason != "stop" for reason in endings) and tag != "14budget":
        diagnostics.append("completion")
    if expected["route"] == BASE["route"] and tag != "14budget" and "length" in endings:
        errors.append("chat_truncated")
    if tag == "14budget" and endings != ["length"]:
        errors.append("terminal_reason")

    for name, allowed in row["tools"]:
        if not allowed:
            diagnostics.append("blocked:" + name)
        elif name not in allowed_tools(item) or tag.startswith(("22", "S26")):
            errors.append("unexpected_tool:" + name)
    if tag in ("24", "24cut") and ["get_current_time", True] not in row["tools"]:
        errors.append("clock")
    if expected["route"] == "local" and row["tools"]:
        errors.append("local_tool")
    if item["case"] == "20" and tag != "20" and (
        row["tools"] or any(c["tools"] for c in row["calls"])
    ):
        errors.append("text_only")
    return errors, diagnostics


def allowed_tools(item):
    names = set(BASE["allowed_tools"])
    if item.get("checklist"):
        names.update(BASE["checklist_tools"])
    return names
