"""Deterministic regression checks, with no network or model dependency."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.models import base_models  # noqa: F401 - register user FK
from api.models.mood_state import MoodHistoryEntry, UserMoodState
from liara_engine.actions.local_reply import local_reply
from liara_engine.memory import mood_system as mood
from liara_engine.nlp.task_continuation import continuation

from .catalog import BASE, CASES, expand, key, prepare, read, remember, verify_inputs

DIALOGUES = read("dialogues.json")


def test_frozen_inventory():
    assert [case["id"] for case in CASES] == [f"{i:02}" for i in range(1, 25)] + ["S25", "S26"]
    assert BASE["starts"] == ["neutral", "playful", "calm"]
    assert set(BASE["review"]) == {c["id"] for c in CASES if c["criterion"] and c["probes"]}
    verify_inputs()
    turns = [t for c in CASES for s in BASE["starts"] for t in expand(c, s)]
    assert len(set(map(key, turns))) == len(turns) == 291
    assert sum(bool(t.get("extra")) for t in turns) == BASE["extra"] == 12
    assert set(DIALOGUES) == {key(t) for t in turns if t["tag"] in ("10pre", "16pre")}
    assert {t["tag"] for t in turns if t["case"] == "20"} == set(BASE["contrast20"].values())


@pytest.fixture
def isolated_state(monkeypatch):
    engine = create_engine("sqlite://")
    for table in (UserMoodState, MoodHistoryEntry):
        table.__table__.create(engine)
    monkeypatch.setattr(mood, "SessionLocal", sessionmaker(engine))
    yield
    engine.dispose()


@pytest.mark.parametrize("start", BASE["starts"])
@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case(isolated_state, case, start):
    seen, history = set(), []
    for item in expand(case, start):
        system, context, kind, strength, before, plan = prepare(item, seen, history)
        expected = item["expect"]
        tag, message = item["tag"], item["message"]
        direct = local_reply(message, history=context)
        assert kind.value == expected["kind"], key(item)
        assert plan["mood"] == expected["style"], key(item)
        assert ("local" if direct else "task:tool") == expected["route"], key(item)
        if direct:
            assert direct.text.strip()
        if tag in ("23", "23gate"):
            assert direct.text == "12"
        if tag in ("18B", "18session", "18day"):
            assert before["mood"] == "neutral"
        if tag == "17seq":
            assert plan["intensity"] == pytest.approx(.35) and plan["confidence"] <= .8
        if tag in ("10", "16"):
            assert len(context) == 2 * (item["turn"] - 1)
        if case["id"] == "20":
            policy = continuation(message, context)
            assert policy and policy.text_only == (tag != "20"), key(item)

        count = system.count_history()
        # 24cut fails before a mood write. The generator test covers this error path.
        if tag != "24cut":
            system.update_mood(kind, strength, turn_key=f"message:{item['turn']}")
            assert system.last_update_applied == bool(expected["delta"]), key(item)
        assert system.count_history() - count == expected["delta"], key(item)
        target = plan["mood"] if expected["delta"] else before["mood"]
        assert system.get_snapshot()["mood"] == target, key(item)
        remember(item, history, DIALOGUES.get(key(item)))
