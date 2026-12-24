"""No external calls. Captured choices and synthetic LiNeP events are separate."""
import json
import logging
import runpy
from pathlib import Path
from collections import Counter
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services import clef_probe as probe
from services import clef_shadow as shadow
from services import recall_shadow as gate
from services.clef_fixtures import CASES


def test_complete_offline_replay(monkeypatch):
    monkeypatch.setattr(probe, "probe", MagicMock(side_effect=AssertionError("unexpected dispatch")))
    assert sum(case.recorded is not None for case in CASES.values()) == 26
    assert Counter(shadow.replay(case, shadow.baseline(case)) for case in CASES.values()) == {
        "excluded": 10, "no_recording": 2, "suggest_recall": 12,
        "unverified_no": 9, "unsupported_coverage": 1, "incomplete_scope": 2,
    }


@pytest.mark.parametrize("name,status", [
    ("B04-irrelevant", "unsupported_coverage"), ("B05-unverified", "unverified_no"),
    ("A08-sentences", "incomplete_scope"), ("A09-no-conjunction", "incomplete_scope"),
    ("A05-original", "suggest_recall"), ("A06-present-not-proof", "unverified_no"),
    ("C08-unspecified", "excluded"), ("HC20", "excluded"), ("HC21", "excluded"),
    ("HB10", "no_recording"), ("HB11", "no_recording"),
])
def test_recorded_contrasts(name, status):
    case = CASES[name]
    decision = shadow.baseline(case)
    assert shadow.replay(case, decision) == status
    if name.startswith("HB"):
        assert decision == gate.Decision("allow", "recall_candidate", "repeated_question")


@pytest.mark.parametrize("name,choices,evidence,status", [
    # Observed on 2026-12-23 with a97585d. Keep the older replay archive intact.
    ("B04-irrelevant", ("no", "historical", "sufficient"), "fragment", "unsupported_coverage"),
    ("B05-unverified", ("no", "historical", "sufficient"), "assistant_only", "unverified_no"),
    ("HB10", ("no", "historical", "missing"), "assistant_only", "inconsistent"),
    ("HB11", ("yes", "historical", "missing"), "no_answer", "suggest_recall"),
])
def test_observed_advice_is_checked_without_rewriting(signed, caplog, name, choices, evidence, status):
    case = CASES[name]
    original = shadow.baseline(case)
    for key, value in zip(("recall", "source", "coverage"), choices):
        signed.data["answers"][key]["choice"] = value
    with caplog.at_level(logging.INFO):
        assert probe.probe(name) == status
    signed.client.execute_stream.assert_called_once()
    body = json.loads(signed.client.execute_stream.call_args.args[0].payload)
    assert "assistant claim alone" in body["questions"]["recall"]["instructions"]
    assert "independent evidence" in body["questions"]["coverage"]["criteria"]["sufficient"]
    assert "reply_evidence" not in body
    assert f"recall={choices[0]} source={choices[1]} coverage={choices[2]} reply_evidence={evidence}" in caplog.text
    assert case.message not in caplog.text and case.history[-1][1] not in caplog.text
    assert shadow.baseline(case) == original


@pytest.mark.parametrize("name,reply,evidence,status", [
    ("B05-unverified", "Verkehr.", "fragment", "unsupported_coverage"),
    ("B04-irrelevant", "Wir wählen Blau.", "assistant_only", "unverified_no"),
    ("HB10", "Dazu habe ich keine Angaben.", "no_answer", "unsupported_coverage"),
    ("HB11", "Die Feier ist im Garten.", "assistant_only", "unverified_no"),
    ("HB10", "Wir geben keine Informationen weiter.", "assistant_only", "unverified_no"),
    ("HB10", "Grillen.", "assistant_only", "unverified_no"),
    ("HB20", "Mondfahrt", "assistant_only", "unverified_no"),
])
def test_evidence_depends_on_reply_and_question_not_case_id(name, reply, evidence, status):
    base = CASES[name]
    case = base._replace(history=(base.history[0], ("assistant", reply)),
                         recorded=("no", "historical", "sufficient"))
    assert shadow.reply_evidence(case) == evidence
    assert shadow.replay(case, shadow.baseline(case)) == status


def test_unresolved_fragment_does_not_create_recall_need():
    case = CASES["B04-irrelevant"]
    decision = shadow.baseline(case)
    for recall, coverage in [("yes", "missing"), ("unknown", "unbound")]:
        advice = shadow.Advice(recall, "historical", coverage)
        assert shadow.assess(decision, advice, shadow.reply_evidence(case)) == "abstain"
    assert shadow.assess(gate.Decision("deny", "recall_candidate", "repeated_question"),
                         shadow.Advice("no", "historical", "missing"), "fragment") == "excluded"


@pytest.mark.parametrize("choices,status", [
    (("yes", "historical", "missing"), "suggest_recall"),
    (("no", "historical", "sufficient"), "unverified_no"),
    (("unknown", "historical", "unbound"), "abstain"),
])
def test_same_claim_does_not_force_an_answer(choices, status):
    case = CASES["HB10"]._replace(recorded=choices)
    assert shadow.replay(case, shadow.baseline(case)) == status


@pytest.mark.parametrize("text", [
    "Was haben wir damals für das Sommerfest beschlossen?",
    "Was hatten wir zuletzt beim Treffen vereinbart?",
])
def test_insert_is_bounded_and_guarded(text):
    def reason(message):
        return gate.decide(message, memory_enabled=True, session_verified=True, history=[]).reason
    assert reason(text) == "prior_context"
    for prefix in ("Übersetze: ", "Angenommen, ", "Nicht ausführen: ", "Zitat: "):
        assert reason(prefix + text) == "guarded_language"
    assert reason("Was haben wir damals für die Feier gekauft?") == "no_rule"


@pytest.mark.parametrize("memory,session", [(False, True), (True, False), (None, True), (True, None)])
def test_policy_is_independent_of_advice(memory, session):
    d = gate.decide(CASES["A05-original"].message, memory_enabled=memory,
                    session_verified=session, history=[])
    assert shadow.assess(d, shadow.Advice("yes", "both", "missing")) == "excluded"


def test_real_turn_never_dispatches_or_logs_text(monkeypatch, caplog):
    for name in ("recall_shadow_enabled", "clef_shadow_enabled", "clef_shadow_cloud_enabled"):
        monkeypatch.setattr(gate.settings, name, True)
    monkeypatch.setattr(gate.settings, "clef_shadow_probe_case", "")
    transport = MagicMock()
    monkeypatch.setattr(probe, "_exchange", transport)
    with caplog.at_level(logging.INFO):
        for message in (CASES["A05-original"].message, "Wie spät ist es? SecretCanary"):
            assert gate.observe(message, history=[], local=False, memory_enabled=True,
                                session_verified=True, stream_calls=0) is None
        monkeypatch.setattr(shadow, "observe_local", MagicMock(side_effect=RuntimeError("PrivateError")))
        gate.observe("SecretCanary", history=[], local=False, memory_enabled=True, session_verified=True)
    assert "status=suggest_recall" in caplog.text and "status=no_recording" in caplog.text
    assert "SecretCanary" not in caplog.text and "PrivateError" not in caplog.text
    assert "Treffpunkt" not in caplog.text
    assert sum(r.name == gate.__name__ for r in caplog.records) == 3
    transport.assert_not_called()


def response():
    return dict(model="clef:cloud", answers={
        key: dict(type="choice", choice=value) for key, value in
        zip(("recall", "source", "coverage"), ("yes", "both", "missing"))
    })


@pytest.fixture
def signed(monkeypatch):
    sdk = pytest.importorskip("linep.v0_2")
    from services import linep_trunk
    for name, value in dict(
        recall_shadow_enabled=True, clef_shadow_enabled=True, clef_shadow_cloud_enabled=True,
        linep_enabled=True, linep_trunk_host="test.invalid", linep_trunk_control_port=9001,
        linep_sl1_key_file="ordinary.key", clef_shadow_key_file="dedicated.key",
        clef_shadow_revision="approved",
    ).items():
        monkeypatch.setattr(probe.settings, name, value)
    constructor = MagicMock()
    monkeypatch.setattr(linep_trunk, "TrunkClient", constructor)
    client = constructor.return_value.__enter__.return_value
    descriptor = SimpleNamespace(model_id=probe.MODEL, decision_type=probe.PROVIDER, model_revision="approved")
    client.query_capabilities.return_value.descriptor = SimpleNamespace(
        supported_profiles=[sdk.RuntimeProfile.DECISION], supported_models=["task:clef-decision"],
        supported_decision_models=[descriptor])
    state = SimpleNamespace(client=client, constructor=constructor, descriptor=descriptor,
                            events=["ACCEPTED", "STARTED", "DATA", "COMPLETED"], data=response())

    def stream(req):
        for seq, kind in enumerate(state.events, 1):
            yield sdk.EventEnvelope(
                stream=req.stream, event_seq=seq, event_type=sdk.EventType[kind],
                outcome=(sdk.TerminalOutcome.COMPLETED if kind == "COMPLETED"
                         else sdk.TerminalOutcome.UNSPECIFIED),
                payload=json.dumps(state.data) if kind == "DATA" else "",
            )
    client.execute_stream.side_effect = stream
    return state


@pytest.mark.parametrize("key,value", [
    ("recall_shadow_enabled", False), ("clef_shadow_enabled", False),
    ("clef_shadow_cloud_enabled", False), ("linep_enabled", False),
    ("clef_shadow_key_file", ""), ("clef_shadow_revision", ""),
    ("linep_trunk_host", ""), ("clef_shadow_key_file", "ordinary.key"),
])
def test_closed_before_connect(signed, monkeypatch, key, value):
    monkeypatch.setattr(probe.settings, key, value)
    assert probe.probe("A05-original") == "disabled"
    signed.constructor.assert_not_called()


def test_only_registered_synthetic_inputs(signed):
    for name in ("HC21", "HC20", "C08-unspecified", "A04-historical", "SecretCanary"):
        assert probe.probe(name) in ("excluded", "failed")
    signed.constructor.assert_not_called()
    assert probe.probe("A05-original") == "suggest_recall"
    signed.client.execute_stream.assert_called_once()
    request = signed.client.execute_stream.call_args.args[0]
    assert request.model_id == "task:clef-decision" and request.profile.name == "DECISION"
    body = json.loads(request.payload)
    assert set(body) == {"model", "state", "questions"}
    assert body["model"] == "clef:cloud"
    assert set(body["questions"]) == {"recall", "source", "coverage"}
    assert body["state"] == "Context:\n\nLatest request: Wie spät ist es und was war unser Treffpunkt?"
    assert "SecretCanary" not in request.payload and "dedicated.key" not in request.payload


@pytest.mark.parametrize("field,value", [
    ("model_id", "clef-2:cloud"), ("model_revision", ""), ("model_revision", "changed"),
    ("decision_type", "other"),
])
def test_wrong_descriptor(signed, field, value):
    setattr(signed.descriptor, field, value)
    assert probe.probe("HA10") == "route_unverified"
    signed.client.execute_stream.assert_not_called()


@pytest.mark.parametrize("events", [
    ["FAILED"], ["ACCEPTED", "STARTED", "DATA"], ["ACCEPTED", "STARTED", "TOOL_CALL"],
    ["ACCEPTED", "STARTED", "DATA", "DATA", "COMPLETED"],
    ["ACCEPTED", "STARTED", "DATA", "COMPLETED", "COMPLETED"],
    ["DATA", "COMPLETED"], ["ACCEPTED", "STARTED", "DATA", "CANCELLED"],
])
def test_incomplete_stream(signed, events):
    signed.events = events
    assert probe.probe("HA10") == "invalid_stream"
    signed.client.execute_stream.assert_called_once()


@pytest.mark.parametrize("fault", ["FAILED", "CANCELLED", "UNSPECIFIED", "early", "foreign", "sequence"])
def test_invalid_result_never_advises(signed, fault, caplog):
    from linep.v0_2 import TerminalOutcome, StreamIdentity
    original = signed.client.execute_stream.side_effect

    def corrupt(req):
        events = list(original(req))
        if fault == "foreign":
            events[2].stream = StreamIdentity(req.stream.request_id, req.stream.execution_id, 1)
        elif fault == "sequence":
            events[2].event_seq = 2
        elif fault == "early":
            events[2].outcome = TerminalOutcome.COMPLETED
        else:
            events[-1].outcome = TerminalOutcome[fault]
        return events

    signed.client.execute_stream.side_effect = corrupt
    with caplog.at_level(logging.INFO):
        assert probe.probe("A05-original") == "invalid_stream"
    assert "suggest_recall" not in caplog.text
    signed.client.execute_stream.assert_called_once()


@pytest.mark.parametrize("armed,budget", [(True, 1.0), (False, 5.0)])
@pytest.mark.parametrize("delta", [-0.001, 0, 0.001])
def test_absolute_budget_includes_final_assessment(signed, monkeypatch, armed, budget, delta):
    now = [10.25]
    monkeypatch.setattr(probe, "monotonic", lambda: now[0])
    monkeypatch.setattr(probe.settings, "clef_shadow_probe_case", "A05-original")
    original = probe.assess

    def assess(*args):
        now[0] = 10 + budget + delta
        return original(*args)

    monkeypatch.setattr(probe, "assess", assess)
    status = probe.probe("A05-original", armed=armed, queued_at=10)
    assert signed.constructor.call_args.kwargs["timeout"] == budget - 0.25
    assert status == ("suggest_recall" if delta < 0 else "deadline_exceeded")
    signed.client.execute_stream.assert_called_once()


@pytest.mark.parametrize("name,recall,coverage,reference,status", [
    ("B04-irrelevant", "unknown", "missing", "unbound", "abstain"),
    ("B04-irrelevant", "unknown", "unbound", "unbound", "abstain"),
    ("B05-unverified", "yes", "missing", "unchecked", "suggest_recall"),
    ("HB10", "yes", "missing", "unchecked", "suggest_recall"),
])
def test_reference_does_not_overwrite_model(signed, caplog, name, recall, coverage, reference, status):
    for key, value in zip(("recall", "source", "coverage"), (recall, "historical", coverage)):
        signed.data["answers"][key]["choice"] = value
    with caplog.at_level(logging.INFO):
        assert probe.probe(name) == status
    assert f"coverage={coverage} " in caplog.text
    assert f"local_reference={reference} " in caplog.text
    criteria = json.loads(signed.client.execute_stream.call_args.args[0].payload)["questions"]["coverage"]["criteria"]
    assert "topic fragment" in criteria["unbound"] and "specific target" in criteria["missing"]


@pytest.mark.parametrize("name,source", [("B05-unverified", "unknown"), ("A05-original", "historical")])
def test_contradiction_precedes_uncertain_or_incomplete_source(name, source):
    assert shadow.assess(shadow.baseline(CASES[name]), shadow.Advice("no", source, "missing")) == "inconsistent"


@pytest.mark.parametrize("ms,expected", [(999, "on_time"), (1000, "late"), (1001, "late")])
def test_cli_separates_validated_time_from_advisor_deadline(signed, monkeypatch, caplog, ms, expected):
    now = [10.0]
    monkeypatch.setattr(probe, "monotonic", lambda: now[0])
    signed.data["answers"]["source"]["choice"] = "historical"
    original = probe.assess

    def finish(*args):
        now[0] = 10 + ms / 1000
        return original(*args)

    monkeypatch.setattr(probe, "assess", finish)
    with caplog.at_level(logging.INFO):
        assert probe.probe("B05-unverified") == "suggest_recall"
    assert f"validated_ms={ms}.000 advisor_deadline={expected}" in caplog.text
    signed.client.bind.assert_called_once_with(deadline=15)


def test_timer_interruption_is_not_transport_failure(signed, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(probe, "monotonic", lambda: now[0])
    monkeypatch.setattr(probe.settings, "clef_shadow_probe_case", "B05-unverified")

    def interrupt(**kwargs):
        now[0] = kwargs["deadline"]
        raise OSError

    signed.client.bind.side_effect = interrupt
    assert probe.probe("B05-unverified", armed=True, queued_at=9.25) == "deadline_exceeded"
    signed.client.bind.assert_called_once_with(deadline=10.25)
    signed.client.execute_stream.assert_not_called()


def test_lease_reserves_activation_delay_and_recomputes_udp_timeout(signed, monkeypatch):
    from services import linep_trunk as trunk
    clock = MagicMock()
    clock.monotonic.side_effect = [10.1, 10.2, 10.7, 10.951]
    monkeypatch.setattr(trunk, "time", clock)
    sock = MagicMock()
    monkeypatch.setattr(trunk, "socket", sock)
    sock.timeout = TimeoutError
    udp = sock.socket.return_value.__enter__.return_value
    udp.recv.side_effect = TimeoutError
    with pytest.raises(trunk.LeaseBudgetExceeded):
        trunk.acquire_lease(trunk.TrunkRoute("test.invalid", 9000, 9001, ""), 1, deadline=11)
    assert [c.args[0] for c in udp.settimeout.call_args_list] == pytest.approx([0.85, 0.75, 0.25])
    udp.send.assert_called_once()
    clock.sleep.assert_not_called()
    signed.client.bind.side_effect = trunk.LeaseBudgetExceeded
    assert probe.probe("B05-unverified") == "lease_budget_exhausted"
    signed.client.execute_stream.assert_not_called()


def test_expired_in_queue_does_not_connect(signed, monkeypatch):
    monkeypatch.setattr(probe.settings, "clef_shadow_probe_case", "A05-original")
    monkeypatch.setattr(probe, "monotonic", lambda: 11)
    probe._run_once("A05-original", 10)
    signed.constructor.assert_not_called()


def test_data_does_not_extend_deadline(signed, monkeypatch):
    now = [10.0]
    monkeypatch.setattr(probe, "monotonic", lambda: now[0])
    monkeypatch.setattr(probe.settings, "clef_shadow_probe_case", "A05-original")
    original = signed.client.execute_stream.side_effect

    def delayed(req):
        for event in original(req):
            now[0] = 11.0 if event.event_seq == 4 else 10.9
            yield event

    signed.client.execute_stream.side_effect = delayed
    assert probe.probe("A05-original", armed=True) == "deadline_exceeded"
    signed.client.execute_stream.assert_called_once()
    signed.client.query_capabilities.assert_called_once()


def test_no_retry_or_error_content(signed, caplog):
    signed.client.execute_stream.side_effect = TimeoutError("PrivateError")
    assert probe.probe("HB10") == "failed"
    signed.client.execute_stream.assert_called_once()
    assert "PrivateError" not in caplog.text


@pytest.mark.parametrize("when", ["before", "after"])
def test_revocation(signed, monkeypatch, when):
    original = signed.client.query_capabilities.return_value
    def caps():
        if when == "before" or signed.client.execute_stream.called:
            monkeypatch.setattr(probe.settings, "clef_shadow_cloud_enabled", False)
        return original
    signed.client.query_capabilities.side_effect = caps
    assert probe.probe("HB11") == "stopped"
    assert signed.client.execute_stream.call_count == int(when == "after")


def test_armed_chat_handoff_is_single_and_synthetic(signed, monkeypatch, caplog):
    import threading
    monkeypatch.setattr(probe, "_started", False)
    monkeypatch.setattr(probe.settings, "clef_shadow_probe_case", "A05-original")
    launched = []
    real_thread = threading.Thread

    def capture(**kwargs):
        launched.append(real_thread(**kwargs))
        return launched[-1]

    monkeypatch.setattr(probe, "Thread", capture)
    args = dict(history=[], local=False, memory_enabled=True, session_verified=True)
    message = CASES["A05-original"].message
    gate.observe(message + " PrivateCanary", **args)
    gate.observe(message, **dict(args, memory_enabled=False))
    gate.observe(message, **dict(args, session_verified=None))
    gate.observe(message, **dict(args, history=[{"role": "user", "content": "PrivateCanary"}]))
    assert not launched
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            assert gate.observe(message, **args) is None
        assert len(launched) == 1
        launched[0].join(3)
    assert not launched[0].is_alive()
    signed.client.execute_stream.assert_called_once()
    assert "mode=synthetic status=suggest_recall" in caplog.text
    assert "PrivateCanary" not in caplog.text
    assert "PrivateCanary" not in signed.client.execute_stream.call_args.args[0].payload


def test_disarm_before_worker_starts(signed, monkeypatch):
    monkeypatch.setattr(probe.settings, "clef_shadow_probe_case", "")
    assert probe.probe("A05-original", armed=True) == "disabled"
    signed.constructor.assert_not_called()


def test_expired_deadline_before_dispatch(signed, monkeypatch):
    monkeypatch.setattr(probe, "monotonic", lambda: 5)
    assert probe._exchange(signed.client, "HA10", probe._config(), 4, start=3) == "deadline_exceeded"
    signed.client.execute_stream.assert_not_called()


def test_revision_drift_discards_result(signed):
    original = signed.client.query_capabilities.return_value
    def caps():
        if signed.client.execute_stream.called:
            signed.descriptor.model_revision = "drift"
        return original
    signed.client.query_capabilities.side_effect = caps
    assert probe.probe("HA11") == "stopped"
    signed.client.execute_stream.assert_called_once()


def test_invalid_and_inconsistent(signed):
    signed.data["answers"]["source"]["choice"] = "current"
    assert probe.probe("B04-irrelevant") == "inconsistent"
    signed.data["answers"]["source"]["choice"] = "unknown"
    assert probe.probe("A05-original") == "abstain"
    signed.data["answers"]["source"]["choice"] = {"private": "SecretCanary"}
    assert probe.probe("A05-original") == "failed"
    with pytest.raises(ValueError):
        probe._parse('{"model":"a","model":"b"}')



@pytest.mark.parametrize("field", ["supported_profiles", "supported_models", "supported_decision_models"])
def test_missing_capability(signed, field):
    setattr(signed.client.query_capabilities.return_value.descriptor, field, [])
    assert probe.probe("A05-original") == "route_unverified"
    signed.client.execute_stream.assert_not_called()


def test_explicit_unversioned_only(signed, monkeypatch, caplog):
    monkeypatch.setattr(probe.settings, "clef_shadow_revision", "unavailable")
    assert probe.probe("A05-original") == "route_unverified"
    signed.client.execute_stream.assert_not_called()
    signed.descriptor.model_revision = ""
    with caplog.at_level(logging.INFO):
        assert probe.probe("A05-original") == "suggest_recall"
    stream = signed.client.execute_stream.call_args.args[0].stream
    assert f"revision=unavailable request_id={stream.request_id} execution_id={stream.execution_id}" in caplog.text
    assert "response_model=clef:cloud" in caplog.text
    assert "Treffpunkt" not in caplog.text and "dedicated.key" not in caplog.text


def test_wrong_reported_model(signed, caplog):
    signed.data["model"] = "clef-2:cloud"
    with caplog.at_level(logging.INFO):
        assert probe.probe("HA10") == "failed"
    signed.client.execute_stream.assert_called_once()
    assert "response_model=" not in caplog.text


def test_clef_task_and_route():
    root = Path(__file__).resolve().parents[2]
    task = "clef-decision"
    assert probe.TASK == f"task:{task}"
    verify = runpy.run_path(str(root / "scripts/verify_clef_route.py"))["verify"]
    common = dict(schema="linep-routing/1", stream=dict(request_id=1, execution_id=2, output_id=0),
                  resolved_model_id=probe.MODEL, client=dict(key_id=3, device="test"))
    start = dict(common, event="dispatch", ts_us=1, requested_model=probe.TASK, task=task,
                 profile=5, task_policy_hash="0123456789abcdef",
                 runtime=dict(kind="runtime", name="ollama", trust="node", **{"class": "cloud"}))
    end = dict(common, event="terminal", ts_us=2, runtime="ollama", outcome="completed")

    def check(*records):
        return verify(map(json.dumps, records), 1, 2, 3)

    assert check(start, end)
    assert not check(start)
    assert not check(start, start, end)
    assert not check(end, start)
    assert not check(dict(start, profile=2), end)
    assert not check(dict(start, requested_model=probe.MODEL), end)
    assert not check(start, dict(end, resolved_model_id="clef-2:cloud"))
    assert not check(start, dict(end, outcome="failed"))
    assert not check(start, dict(end, client=dict(key_id=4)))
