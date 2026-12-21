"""Clef shadow evaluation. The only optional handoff is an armed synthetic case ID."""
import logging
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


def assess(decision: Decision, advice: Advice) -> str:
    """Only diagnostics. No label can suppress recall, prove a fact or grant scope."""
    if not eligible(decision):
        return "excluded"
    if "unknown" in (advice.recall, advice.source, advice.coverage) or advice.coverage == "unbound":
        return "abstain"
    if decision.reason == "mixed_clock" and advice.source != "both":
        return "incomplete_scope"
    if advice.source not in ("historical", "both") or (
        decision.reason == "repeated_question" and advice.source != "historical"
    ):
        return "inconsistent"
    if advice.recall == "no" and advice.coverage == "sufficient":
        # Neither an assistant turn nor a model score is independent proof.
        return "unverified_no"
    if advice.recall == "yes" and advice.coverage == "missing":
        return "suggest_recall"
    return "inconsistent"


def replay(case: Fixture, decision: Decision) -> str:
    if not eligible(decision):
        return "excluded"
    if case.recorded is None:
        return "no_recording"
    return assess(decision, Advice(*case.recorded))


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
