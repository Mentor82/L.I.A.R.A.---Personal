"""Frozen inputs. The same expansion drives offline checks and optional live runs."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8-sig"))


CASES = read("cases.json")
BASE = read("baseline.json")


def verify_inputs():
    for name, digest in BASE["sha256_inputs"].items():
        # Universal newlines keep checkouts with LF and CRLF equivalent.
        data = (ROOT / name).read_text(encoding="utf-8").encode()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unversioned change in {name}")


def expand(case, start):
    """Expand sequences without ever sharing an account across independent scenarios."""
    index = BASE["starts"].index(start)
    for probe in case["probes"]:
        for offset in range(probe.get("repeat", 1)):
            yield {
                **probe, "case": case["id"], "start": start, "user": probe["users"][index],
                "turn": probe["turn"] + offset,
            }


def key(item):
    return f"{item['start']}:{item['tag']}:{item['turn']}"


def prepare(item, seen, history):
    from api.models.mood_state import UserMoodState
    from liara_engine.memory import mood_system as mood

    uid = item["user"]
    if uid not in seen:
        with mood.SessionLocal() as db:
            db.add(UserMoodState(user_id=uid, current_mood=item["start"],
                                 mood_intensity=0.5, confidence=0.8, last_session_id=1))
            db.commit()
        seen.add(uid)
    if item["tag"] == "18day":
        with mood.SessionLocal() as db:
            db.query(UserMoodState).filter_by(user_id=uid).update({
                "updated_at": datetime.now(timezone.utc) - timedelta(days=1)
            })
            db.commit()

    system = mood.MoodSystem(uid, session_id=item["session"])
    context = list(history) if item.get("dialogue") else item.get("history", [])
    kind = system.detect_interaction_type(item["message"], history=context)
    strength = system.chat_intensity(item["message"], kind)
    before = system.get_snapshot()
    plan = system.response_snapshot(before, kind, strength)
    return system, context, kind, strength, before, plan


def remember(item, history, answer):
    if item["tag"] in ("10pre", "16pre"):
        history.extend([{"role": "user", "content": item["message"]},
                        {"role": "assistant", "content": answer}])
