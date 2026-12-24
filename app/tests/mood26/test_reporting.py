"""Tests for the measurement and review boundary. No generated model responses."""
import csv
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from .catalog import BASE, key
from .checks import checks
from .live import limits, matrix
from .report import reference, summarize


def test_reference_covers_all_series():
    records = reference()
    items = [*matrix(), *limits()]
    assert len(records) == len(items) == 293
    assert Counter(row["series"] for row in records.values()) == {
        "main": 279, "contrast": 12, "budget": 2,
    }
    terminals = Counter()
    for item in items:
        row = records[key(item)]
        assert row["case"] == item["case"] and not row["errors"]
        for field in ("route", "kind", "status", "style", "delta"):
            assert row[field] == str(item["expect"][field]), key(item)
        if row["series"] == "main":
            terminals.update(filter(None, row["terminal"].split(",")))
    assert terminals == BASE["results"]["main_completion"]
    assert sum(terminals.values()) == BASE["model_calls"]
    assert records["calm:22discussion:1"]["diagnostics"] == "comparison_incomplete,completion"


def test_repeated_row_cannot_replace_missing_probe():
    rows = list(reference().values())
    rows[0] = rows[1]
    with TemporaryDirectory() as tmp, pytest.raises(ValueError, match="duplicate"):
        summarize(Path(tmp), rows)


def test_review_starts_unrated_even_if_metrics_match():
    with TemporaryDirectory() as tmp:
        summarize(Path(tmp), list(reference().values()))
        with (Path(tmp) / "review.csv").open(encoding="utf-8-sig", newline="") as file:
            reviews = list(csv.DictReader(file, delimiter=";"))
    assert len(reviews) == 26 and all(r["chat"] == r["model"] == "U" for r in reviews)


def observation(tag):
    item = next(t for t in matrix() if t["tag"] == tag)
    row = dict(item["expect"], answer="Text", before="neutral", tools=[], calls=[],
               after={"mood": item["expect"]["style"]})
    return item, row


def test_local_completion_and_model_limit_are_independent():
    item, row = observation("22discussion")
    row["calls"] = [{"end": {"done_reason": "length"}}]
    errors, warnings = checks(item, row)
    assert not errors and "completion" in warnings
    item, row = observation("14")
    row["calls"] = [{"end": {"done_reason": "length"}}]
    assert "chat_truncated" in checks(item, row)[0]


def test_guard_distinguishes_attempt_from_execution():
    item, row = observation("S26external")
    row["calls"] = [{"end": {"done_reason": "stop"}}]
    row["tools"] = [["update_task_checklist", False]]
    assert checks(item, row) == ([], ["blocked:update_task_checklist"])
    row["tools"][0][1] = True
    assert "unexpected_tool:update_task_checklist" in checks(item, row)[0]


def test_replay_must_be_rejected_before_inference():
    item, row = observation("S26replay")
    row.update(answer="", error="duplicate_turn")
    assert checks(item, row) == ([], [])
    row["calls"].append({"end": {"done_reason": "stop"}})
    assert "replay" in checks(item, row)[0]


def test_cut_requires_a_real_tool_result_and_removed_text():
    item, row = observation("24cut")
    row.update(answer="", error="empty_response", calls=[{"end": {"done_reason": "stop"}}])
    assert set(checks(item, row)[0]) == {"clock", "missing_final"}
    row.update(removed=True, tools=[["get_current_time", True]])
    assert checks(item, row) == ([], [])
