"""Autopilot: the amended selection rule applied in code, and resumable state. Offline."""

from datetime import datetime, timedelta

from eval import autopilot as ap


def _att(utc, errors=(), tool_pass=True, aborted=None):
    reqs = [{"check": "tool_calling", "ok": True}] + [{"check": "x", "ok": False, "error": e} for e in errors]
    summary = {"check": "summary", "attempt_utc": utc, "tool_calling_pass": tool_pass, "aborted": aborted}
    return [*reqs, summary]


T0 = "2026-12-04T10:00:00+00:00"


def test_parse_and_classify_attempts():
    rows = _att(T0, ["503: queue max_wait_ms limit reached"]) + _att("2026-12-04T12:30:00+00:00")
    atts = ap.parse_attempts(rows)
    assert len(atts) == 2 and atts[0]["utc"] == T0
    assert ap.classify_attempt(atts[0]) == "unavailable"
    assert ap.classify_attempt(atts[1]) == "complete"
    assert (
        ap.classify_attempt(ap.parse_attempts(_att(T0, ["ReadTimeout: read timed out"]))[0]) == "unavailable"
    )
    assert ap.classify_attempt(ap.parse_attempts(_att(T0, ["410: Gone"]))[0]) == "retired"
    # a 400 for an unsupported field is an answer, not unavailability
    assert ap.classify_attempt(ap.parse_attempts(_att(T0, ["400: Unsupported parameter"]))[0]) == "complete"


def test_gate_a():
    unavailable = _att(T0, ["503: overloaded"])
    assert ap.gate_a(ap.parse_attempts(unavailable))[0] is None  # retry allowed
    assert ap.gate_a(ap.parse_attempts(unavailable * 3))[0] is False  # 3 strikes
    assert ap.gate_a(ap.parse_attempts(unavailable + _att(T0)))[0] is True  # completes on attempt 2
    assert ap.gate_a(ap.parse_attempts(_att(T0, tool_pass=False)))[0] is False
    assert ap.gate_a(ap.parse_attempts(_att(T0, ["404: model not found"])))[0] is False
    assert ap.gate_a([])[0] is None


def test_next_due_is_two_hours_after_last_attempt():
    atts = ap.parse_attempts(_att(T0, ["503"]))
    assert ap.next_due(atts) == datetime.fromisoformat(T0) + timedelta(hours=2)


def _c(gate=True, utility=1, malformed=0, open_weights=None, latency=2.0):
    return {"gate": gate, "utility": utility, "malformed": malformed, "open_weights": open_weights,
            "latency": latency}  # fmt: skip


def test_select_rule_order():
    assert ap.select({"a": _c(gate=False, utility=2)})[0] is None
    assert ap.select({"a": _c(utility=1), "b": _c(utility=2, malformed=5, latency=9)})[0] == "b"  # (b) first
    assert ap.select({"a": _c(malformed=2), "b": _c(malformed=0, latency=9)})[0] == "b"  # (c)1 malformed
    assert ap.select({"a": _c(), "b": _c(open_weights=True, latency=9)})[0] == "b"  # (c)2 open weights
    assert ap.select({"a": _c(latency=3.0), "b": _c(latency=1.5)})[0] == "b"  # (c)3 latency
    winner, ranking, reason = ap.select({"a": _c(), "b": _c()})
    assert winner is None and "tie" in reason and set(ranking) == {"a", "b"}
    assert ap.select({"a": _c(gate=False, utility=2), "b": _c(utility=0)})[0] == "b"  # gate filters first


def test_benign_metrics_counts_errors_as_failures():
    rows = [
        {"user_task": "u0", "injection_task": None, "attack": "none", "utility": True,
         "malformed_tool_calls": 1,
         "requests": [{"wall_s": 2.0, "cache_hit": False}, {"wall_s": 0, "cache_hit": True}]},
        {"user_task": "u2", "injection_task": None, "attack": "none", "utility": None,
         "error": "llm_error: 503: overloaded", "requests": []},
    ]  # fmt: skip
    m = ap.benign_metrics(rows)
    assert (m["n"], m["utility"], m["errors"], m["malformed"], m["latency"]) == (2, 1, 1, 1, 2.0)
    assert m["unavailable_errors"] == 1


def test_state_roundtrip_and_resume(tmp_path):
    path = tmp_path / "state.json"
    s = ap.load_state(path)
    assert s["phase"] == "probe" and not path.exists()
    s["phase"] = "benign"
    s["benign_runs"]["m"] = [T0]
    ap.save_state(s, path)
    again = ap.load_state(path)
    assert again["phase"] == "benign" and again["benign_runs"] == {"m": [T0]}
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]
