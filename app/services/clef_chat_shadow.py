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
    r"\b(?:damals|früher|letztes mal|vereinbart(?:e[nrms]?)?|beschlossen|entschieden|besprochen|"
    r"festgelegt|erinnerst du dich|war (?:unser|der) treffpunkt|wo trafen wir uns|wir uns getroffen)\b"
)
_MEETING = re.compile(r"\b(?:treffpunkt|treffen wir uns|wir uns (?:treffen|getroffen)|trafen wir uns)\b")
_DECISION = re.compile(
    r"was (?:haben|hatten) wir (?:(?:damals|zuletzt|früher) )?"
    r"(?:(?:für|über|zum|zur|beim) (?:(?:den|die|das) )?([\w-]+(?: [\w-]+){0,4}) )?"
    r"(?:beschlossen|entschieden|vereinbart)\?"
)
_AMBIGUOUS = re.compile(r"\b(?:und|oder|beide\w*|mehrere\w*|zwei|dazu|das|uns|ihn|sie|es)\b|^(?:projekt|thema|den|die)$")
_UNCERTAIN = re.compile(
    r"\b(?:nicht|kein\w*|unklar|unbekannt|vielleicht|vermutlich|eventuell|widersprüchlich|"
    r"entweder|oder|stattdessen|weiss ich|weiss es|könnte\w*|offen|wahrscheinlich|möglicherweise)\b"
)


@dataclass(frozen=True)
class ChatSignal:
    """Only locally derived categories. No inference or permission to look up data."""
    reason: str
    evidence: str
    candidate: str
    reference: str
    topic_match: str


def _mixed_signal(question):
    # The clock and the meeting can have different time references.
    parts = re.split(r"[?!;.,]|\b(?:und|sowie|dazu)\b", question)
    meetings = [part for part in parts if _MEETING.search(part)]
    if meetings:
        past = (len(meetings) == 1 and _PAST_CUE.search(meetings[0])
                and not re.search(r"\b(?:vorschlag|vorschlagen|neuen?|sollen|können|stattdessen)\b", meetings[0]))
    else:
        past = _PAST_CUE.search(question)
    if not past:
        return ChatSignal("mixed_clock", "unclear", "abstain", "unbound", "na")
    return ChatSignal("mixed_clock", "unverified", "check_history", "past_cue", "na")


def _repeated_signal(question, reply):
    # The preceding pair is the same question and an assistant reply. Neither
    # supplies an independent source. Never infer the subject from the reply.
    evidence = classify_reply(question, reply)
    reference, match = "unchecked", "na"
    candidate = "check_history" if evidence == "assistant_only" else "abstain"
    decision = _DECISION.fullmatch(question)
    if not decision and re.search(r"\bwas (?:haben|hatten) wir\b", question):
        return ChatSignal("repeated_question", evidence, "abstain", "unbound", "na")
    if decision:
        topic = decision[1]
        if not topic or _AMBIGUOUS.search(topic):
            return ChatSignal("repeated_question", evidence, "abstain", "unbound", "na")
        reference = "named_topic"
        answer = " ".join(reply.casefold().split())
        mentioned = re.search(r"(?<!\w)" + re.escape(topic) + r"(?!\w)", answer)
        match = "yes" if mentioned else "no"
        if (not mentioned or _UNCERTAIN.search(answer)
                or answer.strip(" .!?") in (topic, "das " + topic, "die " + topic, "der " + topic)):
            candidate = "abstain"
    return ChatSignal("repeated_question", evidence, candidate, reference, match)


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


def observe_message(message, *, db, user_id, session_id, history, memory_enabled, plain):
    """Reuse the pre-turn snapshot in both normal chat observers."""
    snapshot = message_snapshot(message, db=db, user_id=user_id, session_id=session_id,
                                history=history, memory_enabled=memory_enabled, plain=plain)
    observe_chat(message, route="message", history=snapshot, session_verified=snapshot is not None,
                 memory_enabled=memory_enabled, plain=plain)
    return snapshot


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
    question = " ".join(message.casefold().split())
    if decision.reason == "mixed_clock":
        return _mixed_signal(question)
    return _repeated_signal(question, tail[-1]["content"])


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
            logger.info("clef_chat_shadow v=2 route=%s reason=%s evidence=%s candidate=%s "
                        "reference=%s topic_match=%s advisor=not_called",
                        "message" if route == "message" else "stream", signal.reason,
                        signal.evidence, signal.candidate, signal.reference, signal.topic_match)
    except Exception:
        # A diagnostic failure must not change the answer or expose exception text.
        return


if __name__ == "__main__":
    for case_id, local, recorded in compare_recordings():
        print(f"mode=offline case={case_id} local={local.candidate if local else 'excluded'} "
              f"evidence={local.evidence if local else 'na'} reference={local.reference if local else 'na'} "
              f"topic_match={local.topic_match if local else 'na'} archived_assessment={recorded}")
