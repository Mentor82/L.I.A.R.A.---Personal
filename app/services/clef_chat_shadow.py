"""Local rehearsal for ordinary chats. No provider, prompt or retrieval access."""
import logging
import re
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.config import settings
from services.clef_shadow import classify_reply, eligible
from services.recall_shadow import decide

logger = logging.getLogger(__name__)

_PAST_CUE = re.compile(
    r"\b(?:damals|früher|letztes mal|vereinbart|beschlossen|entschieden|besprochen|"
    r"(?:unser|unseren|unserem) treffpunkt|erinnerst du dich)\b", re.I
)


@dataclass(frozen=True)
class ChatSignal:
    """Only locally derived categories. No inference or permission to look up data."""
    reason: str
    evidence: str
    candidate: str


def _owned_tail(db, user_id, session_id):
    # Isolate SQL failures from the request transaction. Never add to the prompt.
    with Session(bind=db.get_bind()) as reader:
        rows = reader.execute(text('''
            SELECT m.id, m.role, substr(m.content, 1, 4097) AS content
            FROM chat_sessions s LEFT JOIN chat_messages m ON m.session_id = s.id
            WHERE s.id = :sid AND s.user_id = :uid
            ORDER BY m.timestamp DESC, m.id DESC LIMIT 2
        '''), {"sid": session_id, "uid": user_id}).all()
    if not rows:
        return None
    return [dict(role=m.role, content=m.content) for m in reversed(rows) if m.id is not None]


def message_snapshot(message, *, db, user_id, session_id, memory_enabled, plain, history):
    """Read once before persistence. Only the two local observers see this snapshot."""
    try:
        if not (settings.recall_shadow_enabled and settings.clef_shadow_enabled
                and settings.clef_chat_shadow_enabled and memory_enabled is True and plain is True
                and user_id and session_id):
            return None
        hint = decide(message, history=[], memory_enabled=True, session_verified=None)
        if hint.reason != "mixed_clock" and not (
            hint.reason == "prior_context" and message.rstrip().endswith("?")
        ):
            return None
        return history[-2:] if history else _owned_tail(db, user_id, session_id)
    except Exception:
        return None


def _signal(message, history):
    if history is None:
        return None
    tail = history[-2:]
    if any(turn.get("role") not in ("user", "assistant")
           or not isinstance(turn.get("content"), str)
           or len(turn["content"]) > 4096 for turn in tail):
        return None
    if tail and tail[-1]["role"] != "assistant":
        return None
    decision = decide(message, history=tail, memory_enabled=True, session_verified=True)
    if not eligible(decision):
        return None
    if decision.reason == "mixed_clock":
        # A second request after a clock question need not concern the past.
        if not _PAST_CUE.search(" ".join(message.split())):
            return ChatSignal("mixed_clock", "unclear", "abstain")
        return ChatSignal("mixed_clock", "unverified", "check_history")
    evidence = classify_reply(message, tail[-1]["content"])
    candidate = "check_history" if evidence == "assistant_only" else "abstain"
    return ChatSignal("repeated_question", evidence, candidate)


def compare_recordings():
    """Offline comparison, strictly on the fixed synthetic catalogue."""
    from services.clef_fixtures import CASES
    from services.clef_shadow import baseline, replay

    for name, case in CASES.items():
        history = None if case.history is None else [
            {"role": role, "content": value} for role, value in case.history
        ]
        signal = _signal(case.message, history)
        yield name, signal, replay(case, baseline(case))


def observe_chat(message, *, memory_enabled, plain, history, session_verified=False, route="stream"):
    """Use only the verified pre-turn snapshot, never the active request session."""
    try:
        if not (settings.recall_shadow_enabled and settings.clef_shadow_enabled
                and settings.clef_chat_shadow_enabled and memory_enabled is True and plain is True
                and session_verified is True):
            return
        signal = _signal(message, history)
        if signal:
            logger.info("clef_chat_shadow v=1 route=%s reason=%s evidence=%s candidate=%s advisor=not_called",
                        "message" if route == "message" else "stream", signal.reason,
                        signal.evidence, signal.candidate)
    except Exception:
        # A diagnostic failure must not change the answer or expose exception text.
        return


if __name__ == "__main__":
    for case_id, local, recorded in compare_recordings():
        print(f"mode=offline case={case_id} local={local.candidate if local else 'excluded'} "
              f"evidence={local.evidence if local else 'na'} archived_assessment={recorded}")
