"""Observe hypothetical automatic recall. No retriever or prompt dependencies."""
import logging
import re
from dataclasses import dataclass
from time import perf_counter_ns

from core.config import settings
from liara_engine.nlp.task_continuation import is_text_resume
from services.clock_request import is_clock_question

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Decision:
    # Policy only concerns a hypothetical same-session lookup. It never grants
    # access to a source, nor does it cover an explicit memory tool request.
    policy: str
    need: str
    reason: str


_GREETING = re.compile(r"(?:hallo|hi|hey|guten (?:morgen|tag|abend)|moin)(?: liara)?[!.,? ]*")
_ARITHMETIC = re.compile(r"(?:was (?:ist|ergibt) |berechne )?\d+(?:\s*[-+*/×]\s*\d+)+[?!.]?")
_META = re.compile(
    r'\b(?:wenn|falls|angenommen|hypothetisch|beispiel|zitat|zitiere|übersetze|'
    r'was bedeutet|was heißt|nicht|nie|kein\w*)\b|["„“”«»‹›‘’\x60\x27]'
)
_HISTORY = re.compile(
    r"\b(?:deine[rn]? (?:letzte|vorherige)[nr]? antwort|die (?:letzte|vorherige) antwort)\b"
)
_UNCLEAR = re.compile(
    r"^(?:bitte )?(?:weiter|mach(?:e)?(?: bitte)?(?: dort| da| damit)? weiter|"
    r"fahr(?:e)?(?: dort| damit)? fort|wie (?:weiter|geht es weiter)|und jetzt)[ .!?]*$"
)
_PAST = re.compile(
    r"\b(?:das hatten wir (?:doch )?(?:schon|bereits)|erinnerst du dich|"
    r"was (?:hatten|haben) wir (?:damals |zuletzt |früher )?(?:beschlossen|vereinbart|entschieden)|"
    r"(?:früher\w*|damalig\w*|letzt\w*|offen\w*|unser\w*) (?:projekt|entscheidung|lösung|plan)\b|"
    r"(?:letztes mal|beim letzten mal|wie besprochen|damals besprochen))\b"
)
_MULTIPLE = re.compile(r"\b(?:beide\w*|mehrere\w*|zwei)\s+(?:projekte\w*|server\w*|pläne\w*)\b")


def decide(message, *, memory_enabled, session_verified, history, local=False):
    """Only use pre-existing inputs. None means unavailable, [] is a loaded empty window."""
    policy = ("deny" if memory_enabled is False or session_verified is False else
              "allow" if memory_enabled is True and session_verified is True else "unknown")
    if len(message) > 4096:
        return Decision(policy, "unavailable", "input_limit")
    text = " ".join(message.casefold().split())
    if not text:
        return Decision(policy, "unavailable", "no_text")
    if is_text_resume(message):
        return Decision("deny", "bound_history_only", "text_revision")
    if local or _GREETING.fullmatch(text) or _ARITHMETIC.fullmatch(text):
        return Decision("deny", "direct", "local_or_simple")
    if _META.search(text):
        return Decision(policy, "unavailable", "guarded_language")
    if _MULTIPLE.search(text) or _UNCLEAR.fullmatch(text):
        return Decision(policy, "ambiguous", "unclear_target")
    if _HISTORY.search(text):
        if history and history[-1].get("role") == "assistant" and history[-1].get("content"):
            return Decision("deny", "bound_history_only", "previous_reply")
        return Decision(policy, "unavailable", "missing_reply")
    if re.fullmatch(r"du hast post[!?. ]*", text):
        return Decision(policy, "ambiguous", "notification")
    if _PAST.search(text):
        if history is None:
            return Decision(policy, "unavailable", "history_unknown")
        # An exact follow-up question with an immediately preceding answer
        # can refer to that pair. Do not infer completion of an action from it.
        if (len(history) >= 2 and history[-2].get("role") == "user"
                and history[-1].get("role") == "assistant" and history[-1].get("content")
                and text.endswith("?") and history[-2].get("content") == message):
            return Decision("deny", "bound_history_only", "repeated_question")
        # A cue only nominates the turn for review. It cannot establish that
        # an answer is missing, a remembered fact is true or a write succeeded.
        return Decision(policy, "recall_candidate", "prior_context")
    if is_clock_question(text):
        return Decision("deny", "direct", "current_clock")
    return Decision(policy, "unavailable", "no_rule")


def observe(message, *, history, local, memory_enabled, session_verified, stream_calls=None):
    """Log only fixed categories and counts. Never feed a verdict back into chat."""
    try:
        if not settings.recall_shadow_enabled:
            return
        start = perf_counter_ns()
        decision = decide(message, history=history, local=local,
                          memory_enabled=memory_enabled, session_verified=session_verified)
        elapsed = (perf_counter_ns() - start) // 1000
        logger.info(
            "recall_shadow v=1 route=%s policy=%s need=%s reason=%s history=%s "
            "memory=%s concept_calls=%d decision_us=%d",
            "message" if stream_calls is None else "stream",
            decision.policy, decision.need, decision.reason,
            "unknown" if history is None else "present" if history else "empty",
            "on" if memory_enabled is True else "off" if memory_enabled is False else "unknown",
            stream_calls or 0, elapsed,
        )
    except Exception:
        # Never log exception text: a malformed input can contain private data.
        return
