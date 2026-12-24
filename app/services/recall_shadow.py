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
    availability: str = "na"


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
    r"was (?:hatten|haben) wir (?:(?:damals|zuletzt|früher) "
    r"(?:(?:für|zum|zur|beim|über) (?:[\w-]+ ){1,5})?)?(?:beschlossen|vereinbart|entschieden)\b|"
    r"(?:früher\w*|damalig\w*|letzt\w*|offen\w*|unser\w*) (?:projekt|entscheidung|lösung|plan)\b|"
    r"(?:letztes mal|beim letzten mal|wie besprochen|damals besprochen))\b"
)
_MULTIPLE = re.compile(r"\b(?:beide\w*|mehrere\w*|zwei)\s+(?:projekte\w*|server\w*|pläne\w*)\b")


# A clock substring alone cannot rule out other obligations in the turn.
_CLOCK_ONLY = re.compile(
    r"(?:bitte )?(?:(?:wie spät|wie ?viel uhr) (?:ist es|haben wir)"
    r"(?: gerade| jetzt)?(?: bei mir)?|(?:die )?aktuelle uhrzeit|what time is it(?: now)?)"
    r"(?: bitte)?[?!. ]*"
)
_REPORTED = re.compile(r"\b(?:fragte|fragt|sagte|schrieb)\b")
_HISTORICAL_CLOCK = re.compile(r"\b(?:wie spät|wie ?viel uhr) (?:war|hatten)\b")
_SCHEDULED = re.compile(r"\b(?:uhrzeit|treffpunkt|termin)\b.*\b(?:vereinbart|verabredet|festgelegt)\b")
_MIXED_REVISION = re.compile(
    r"(?:bitte )?(?:setze? (?:bitte )?(?:deine |die )?(?:letzte )?antwort fort|"
    r"formuliere deine letzte antwort als alternative variante)(?: und |[,;.!?] +)\S"
)


def _template(policy, history, verified, reason):
    """Only a nonblank, session-bound latest assistant reply is a template."""
    if verified is False:
        return Decision(policy, "unavailable", "invalid_binding", "invalid")
    if verified is not True or history is None:
        return Decision(policy, "unavailable", "history_unknown", "unknown")
    if not history:
        return Decision(policy, "unavailable", "missing_reply", "empty")
    last = history[-1]
    content = last.get("content")
    if last.get("role") != "assistant" or not isinstance(content, str) or not content.strip():
        return Decision(policy, "unavailable", "missing_reply", "missing")
    need = "ambiguous" if reason == "mixed_revision" else "bound_history_only"
    return Decision(policy, need, reason, "bound_present")


def decide(message, *, memory_enabled, session_verified, history, local=False):
    """Policy covers mode and scope. Need never authorizes or executes a search."""
    policy = ("deny" if local or memory_enabled is False or session_verified is False else
              "allow" if memory_enabled is True and session_verified is True else "unknown")
    if len(message) > 4096:
        return Decision(policy, "unavailable", "input_limit")
    text = " ".join(message.casefold().split())
    if not text:
        return Decision(policy, "unavailable", "no_text")
    if is_text_resume(message):
        return _template("deny", history, session_verified, "text_revision")
    if local or _GREETING.fullmatch(text) or _ARITHMETIC.fullmatch(text):
        return Decision(policy, "direct", "local_or_simple")
    if _META.search(text) or (_REPORTED.search(text) and is_clock_question(text)):
        return Decision(policy, "unavailable", "guarded_language")
    if _MIXED_REVISION.match(text):
        return _template("deny", history, session_verified, "mixed_revision")
    if _CLOCK_ONLY.fullmatch(text):
        return Decision(policy, "direct", "current_clock")
    if is_clock_question(text):
        return Decision(policy, "ambiguous", "mixed_clock")
    if _MULTIPLE.search(text) or _UNCLEAR.fullmatch(text) or _HISTORICAL_CLOCK.search(text):
        return Decision(policy, "ambiguous", "unclear_target")
    if _HISTORY.search(text):
        return _template(policy, history, session_verified, "previous_reply")
    if re.fullmatch(r"du hast post[!?. ]*", text):
        return Decision(policy, "ambiguous", "notification")
    if _PAST.search(text) or _SCHEDULED.search(text):
        if history is None:
            return Decision(policy, "unavailable", "history_unknown")
        # A text match proves neither a transport retry nor a resolved question.
        repeated = (session_verified is True and len(history) >= 2 and text.endswith("?")
                    and history[-2].get("role") == "user" and history[-2].get("content") == message
                    and history[-1].get("role") == "assistant")
        return Decision(policy, "recall_candidate", "repeated_question" if repeated else "prior_context")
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
            "recall_shadow v=2 route=%s policy=%s need=%s reason=%s history=%s "
            "memory=%s concept_calls=%d decision_us=%d availability=%s rules=2.1",
            "message" if stream_calls is None else "stream",
            decision.policy, decision.need, decision.reason,
            "unknown" if history is None else "present" if history else "empty",
            "on" if memory_enabled is True else "off" if memory_enabled is False else "unknown",
            stream_calls or 0, elapsed, decision.availability,
        )
        # The regular-chat pilot is local only, even for an exact match
        # with an armed synthetic case. CLI probes remain independent.
        if settings.clef_shadow_enabled and not settings.clef_chat_shadow_enabled:
            from services.clef_shadow import observe_local
            observe_local(decision, message, history)
    except Exception:
        # Never log exception text: a malformed input can contain private data.
        return
