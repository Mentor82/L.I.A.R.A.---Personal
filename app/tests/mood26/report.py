"""Export technical results separately from chat content and free-text review."""
import csv
import json
from collections import Counter

from .catalog import BASE, CASES, ROOT, key
from .checks import checks


def metrics(item, row):
    errors, warnings = checks(item, row)
    calls = row["calls"]
    return {
        "key": key(item),
        "case": item["case"],
        "series": "budget" if "budget" in item else "contrast" if item.get("extra") else "main",
        "route": row.get("route", ""),
        "kind": row["kind"],
        "style": row.get("style", ""),
        "status": row["status"],
        "delta": str(row["delta"]),
        "tools": json.dumps(row["tools"]),
        "offered": ",".join(str(c["tools"]) for c in calls),
        "terminal": ",".join(c.get("end", {}).get("done_reason") or "unknown" for c in calls),
        "errors": ",".join(errors),
        "diagnostics": ",".join(warnings),
    }


def write_csv(path, records):
    with path.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(records[0]), delimiter=";")
        writer.writeheader()
        writer.writerows(records)


def reference():
    with (ROOT / "reference.csv").open(encoding="utf-8-sig", newline="") as f:
        return {r["key"]: r for r in csv.DictReader(f, delimiter=";")}


def summarize(directory, results):
    baseline = reference()
    if Counter(r["key"] for r in results) != Counter(baseline.keys()):
        raise ValueError("Missing, duplicate or unknown probes")
    for row in results:
        old = baseline[row["key"]]
        row["changed"] = ",".join(k for k in old if row[k] != old[k])
    write_csv(directory / "comparison.csv", results)
    write_csv(directory / "review.csv", [
        {"case": c["id"], "criterion": c["criterion"], "reference": BASE["review"][c["id"]],
         "chat": "U", "model": "U", "tone": "U", "task": "U", "notes": ""}
        for c in CASES
    ])
    print(f"{sum(bool(r['changed']) for r in results)} technical differences from {BASE['commit'][:7]}")
