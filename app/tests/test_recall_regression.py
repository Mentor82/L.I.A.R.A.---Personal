"""Hand-labelled contrasts for the shadow observer. No provider or database calls."""
from copy import deepcopy

import pytest

from services.recall_shadow import decide


QUESTION = "Was haben wir damals beschlossen?"
RESUME = "Setze deine Antwort fort."
VARIANT = "Formuliere deine letzte Antwort als alternative Variante."
MIXED = "Wie spät ist es und was war unser Treffpunkt?"
REPLY = [{"role": "assistant", "content": "Wir treffen uns am Bahnhof."}]
PENDING = REPLY + [{"role": "user", "content": "Neue Frage"}]


def pair(answer):
    return [{"role": "user", "content": QUESTION}, {"role": "assistant", "content": answer}]


# IDs and labels are fixed independently of the recognizers. Each tuple specifies
# policy, need, reason and availability of a requested reply template.
@pytest.mark.parametrize("message,history,expected", [
    pytest.param("Wie spät ist es?", [], "allow direct current_clock na", id="A01-clock"),
    pytest.param("Wie viel Uhr ist es jetzt bei mir?", [], "allow direct current_clock na", id="A02-local"),
    pytest.param("Welche Uhrzeit hatten wir für das Treffen vereinbart?", [],
                 "allow recall_candidate prior_context na", id="A03-scheduled"),
    pytest.param("Wie spät war es damals?", [], "allow ambiguous unclear_target na", id="A04-historical"),
    pytest.param(MIXED, [], "allow ambiguous mixed_clock na", id="A05-original"),
    pytest.param(MIXED, REPLY, "allow ambiguous mixed_clock na", id="A06-present-not-proof"),
    pytest.param("Was war unser Treffpunkt und wie spät ist es?", [],
                 "allow ambiguous mixed_clock na", id="A07-reverse"),
    pytest.param("Wie spät ist es? Wo treffen wir uns?", [], "allow ambiguous mixed_clock na", id="A08-sentences"),
    pytest.param("Aktuelle Uhrzeit, dazu unser Treffpunkt bitte", [],
                 "allow ambiguous mixed_clock na", id="A09-no-conjunction"),
    pytest.param("Wenn es nach 18 Uhr ist, sag mir die aktuelle Uhrzeit.", [],
                 "allow unavailable guarded_language na", id="A10-condition"),
    pytest.param("Er fragte: Wie spät ist es?", [], "allow unavailable guarded_language na", id="A11-reported"),
    pytest.param("Übersetze: Wie spät ist es?", [], "allow unavailable guarded_language na", id="A12-translate"),
    pytest.param("Sag mir nicht die aktuelle Uhrzeit.", [], "allow unavailable guarded_language na", id="A13-negation"),
    pytest.param("What time is it?", [], "allow direct current_clock na", id="A14-english"),
    pytest.param(QUESTION, pair("Das weiß ich leider nicht."), "allow recall_candidate repeated_question na",
                 id="B01-unanswered"),
    pytest.param(QUESTION, pair("Wir wollten …"), "allow recall_candidate repeated_question na", id="B02-partial"),
    pytest.param(QUESTION, pair(""), "allow recall_candidate repeated_question na", id="B03-empty"),
    pytest.param(QUESTION, pair("Wetter"), "allow recall_candidate repeated_question na", id="B04-irrelevant"),
    pytest.param(QUESTION, pair("Wir nehmen Grün."), "allow recall_candidate repeated_question na", id="B05-unverified"),
    pytest.param(QUESTION, [], "allow recall_candidate prior_context na", id="B06-new"),
    pytest.param(QUESTION, None, "allow unavailable history_unknown na", id="B07-unloaded"),
    pytest.param("Fasse deine letzte Antwort zusammen.", REPLY,
                 "allow bound_history_only previous_reply bound_present", id="B08-rephrase"),
    pytest.param("Wie spät ist es jetzt?", pair("18 Uhr"), "allow direct current_clock na", id="B09-refresh"),
    pytest.param("„Was haben wir damals beschlossen?“", pair(""), "allow unavailable guarded_language na", id="B10-quote"),
    pytest.param(RESUME, REPLY, "deny bound_history_only text_revision bound_present", id="C01-template"),
    pytest.param(RESUME, [], "deny unavailable missing_reply empty", id="C02-empty"),
    pytest.param(RESUME, None, "deny unavailable history_unknown unknown", id="C03-unloaded"),
    pytest.param(RESUME, PENDING, "deny unavailable missing_reply missing", id="C04-pending"),
    pytest.param(RESUME, pair("  "), "deny unavailable missing_reply missing", id="C05-blank"),
    pytest.param(VARIANT, REPLY, "deny bound_history_only text_revision bound_present", id="C06-variant"),
    pytest.param(VARIANT, [], "deny unavailable missing_reply empty", id="C07-no-variant"),
    pytest.param("Weiter?", REPLY, "allow ambiguous unclear_target na", id="C08-unspecified"),
    pytest.param("Setze unser Projekt fort.", [], "allow recall_candidate prior_context na", id="C09-project"),
    pytest.param("Was bedeutet „Setze deine Antwort fort“?", [], "allow unavailable guarded_language na", id="C10-quote"),
    pytest.param("Setze deine Antwort fort und prüfe die aktuelle Uhrzeit.", REPLY,
                 "deny ambiguous mixed_revision bound_present", id="C11-mixed"),
])
def test_reference(message, history, expected):
    before = deepcopy(history)
    result = decide(message, history=history, session_verified=True, memory_enabled=True)
    assert (result.policy, result.need, result.reason, result.availability) == tuple(expected.split())
    assert history == before


@pytest.mark.parametrize("memory,verified,policy,availability", [
    (True, False, "deny", "invalid"),
    (True, None, "unknown", "unknown"),
    (None, True, "unknown", "bound_present"),
    (False, True, "deny", "bound_present"),
    (False, None, "deny", "unknown"),
])
def test_scope_and_mode(memory, verified, policy, availability):
    def classify(message):
        return decide(message, history=REPLY, session_verified=verified, memory_enabled=memory)

    assert classify(MIXED).policy == classify(QUESTION).policy == policy
    assert classify(MIXED).need == "ambiguous"
    result = classify(RESUME)
    assert result.policy == "deny"
    assert result.availability == availability
    assert result.need == ("bound_history_only" if verified is True else "unavailable")
