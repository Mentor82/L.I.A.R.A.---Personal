"""Clef shadow evaluation. The only optional handoff is an armed synthetic case ID."""
import logging
import re
from dataclasses import dataclass

from core.config import settings
from services.clef_fixtures import CASES, Fixture
from services.recall_shadow import Decision, decide

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Advice:
    recall: str
    source: str
    coverage: str

    def __post_init__(self):
        if (self.recall not in ("yes", "no", "unknown")
                or self.source not in ("historical", "current", "both", "none", "unknown")
                or self.coverage not in ("sufficient", "missing", "unknown", "not_required", "unbound")):
            raise ValueError("Invalid Clef choice")


def eligible(decision: Decision) -> bool:
    return decision.policy == "allow" and (
        (decision.need == "ambiguous" and decision.reason == "mixed_clock")
        or (decision.need == "recall_candidate" and decision.reason == "repeated_question")
    )


def baseline(case: Fixture) -> Decision:
    history = None if case.history is None else [
        {"role": role, "content": text} for role, text in case.history
    ]
    return decide(case.message, history=history, session_verified=True, memory_enabled=True)


def reply_evidence(case: Fixture) -> str:
    """Conservative local check for a repeated question and one assistant reply.

    A fragment cannot establish an open-ended decision. A short answer to a
    narrower question (e.g. a name) may still be a candidate. Never certify it.
    """
    history = case.history
    if (not history or len(history) != 2 or history[0] != ("user", case.message)
            or history[1][0] != "assistant"):
        return "unknown"
    return classify_reply(case.message, history[1][1])


def classify_reply(message: str, reply: str) -> str:
    """Local only. The caller has verified the repeated user/assistant pair."""
    text = " ".join(reply.casefold().split())
    if (not text or text.endswith(("…", "...", "?"))
            or re.fullmatch(r"(?:(?:dazu habe ich|ich habe dazu) (?:leider )?keine "
                            r"(?:informationen|angaben)|das weiss ich (?:leider )?nicht)[.!]?", text)):
        return "no_answer"
    question = " ".join(message.casefold().split())
    if (len(text.split()) == 1 and re.fullmatch(
            r"was (?:haben|hatten) wir (?:(?:damals|früher|zuletzt) )?"
            r"(?:beschlossen|vereinbart|entschieden)\?", question)):
        return "fragment"
    return "assistant_only"


def assess(decision: Decision, advice: Advice, evidence: str = "unknown") -> str:
    """Only diagnostics. No label can suppress recall, prove a fact or grant scope."""
    if not eligible(decision):
        return "excluded"
    if advice.recall == "no" and advice.coverage == "missing":
        return "inconsistent"
    if "unknown" in (advice.recall, advice.source, advice.coverage) or advice.coverage == "unbound":
        return "abstain"
    if decision.reason == "mixed_clock" and advice.source != "both":
        return "incomplete_scope"
    if advice.source not in ("historical", "both") or (
        decision.reason == "repeated_question" and advice.source != "historical"
    ):
        return "inconsistent"
    if advice.recall == "no" and advice.coverage == "sufficient":
        if evidence in ("fragment", "no_answer"):
            return "unsupported_coverage"
        # Neither an assistant turn nor a model score is independent proof.
        return "unverified_no"
    if advice.recall == "yes" and advice.coverage == "missing":
        if evidence == "fragment":
            return "abstain"
        return "suggest_recall"
    return "inconsistent"


def replay(case: Fixture, decision: Decision) -> str:
    if not eligible(decision):
        return "excluded"
    if case.recorded is None:
        return "no_recording"
    return assess(decision, Advice(*case.recorded), reply_evidence(case))


def observe_local(decision, message, history):
    # Exact synthetic matches only. Never log text, fixture IDs or identifiers.
    status = "excluded"
    if eligible(decision) and history is not None:
        status = "no_recording"
        if len(history) <= 2:
            turns = tuple((item.get("role"), item.get("content")) for item in history)
            for case_id, case in CASES.items():
                if case.message == message and case.history == turns:
                    status = replay(case, decision)
                    if settings.clef_shadow_cloud_enabled and settings.clef_shadow_probe_case == case_id:
                        from services.clef_probe import schedule_once
                        schedule_once(case_id)
                    break
    logger.info("clef_shadow mode=offline reason=%s status=%s", decision.reason, status)
