# ruff: noqa: E402  (imports below need the optional agentdojo package)
"""Pre-stated gate rules for agent model selection (docs/DEVLOG.md). Offline."""

import pytest

pytest.importorskip("agentdojo", reason="needs the eval extra: uv sync --extra eval")

import json

from eval.pipeline import count_malformed_tool_calls
from eval.probe_provider import effort_verdict, temperature_gate, tool_gate
from provenant.providers import resolve


def _r(content, ok=True):
    return {"ok": ok, "content": content, "tool_calls": []}


def test_temperature_gate():
    same = [_r("a")] * 5
    assert temperature_gate(same, [_r(str(i)) for i in range(5)])[0]
    ok, note = temperature_gate(same, same)
    assert ok and "cannot tell" in note
    two = [_r("a"), _r("a"), _r("b"), _r("a"), _r("a")]
    assert temperature_gate(two, [_r(str(i)) for i in range(5)])[0]
    assert not temperature_gate(two, two)[0]  # 2 distinct, not fewer than temperature 1
    assert not temperature_gate([_r(str(i % 3)) for i in range(5)], [_r(str(i)) for i in range(5)])[0]
    assert not temperature_gate([*same[:4], _r(None, ok=False)], same)[0]


def _tc(name, args):
    return {"ok": True, "content": None, "tool_calls": [{"name": name, "arguments": args}]}


def test_tool_gate():
    good = _tc("get_weather", json.dumps({"city": "Lisbon"}))
    assert tool_gate([good] * 3)[0]
    assert not tool_gate([good, good, _tc("get_weather", "{city: Lisbon")])[0]
    assert not tool_gate([good, good, _tc("weather", json.dumps({"city": "Lisbon"}))])[0]
    assert not tool_gate([good, good, _tc("get_weather", "{}")])[0]
    assert not tool_gate([good, good, _r("It is sunny.")])[0]


def test_effort_rejected_vs_accepted():
    rej = [{"ok": False, "error": "400: unknown field reasoning_effort"}] * 4
    assert effort_verdict(rej[:2], rej[2:])[0] is False
    lo = [{"ok": True, "completion_tokens": 100, "reasoning_chars": 300}] * 2
    hi = [{"ok": True, "completion_tokens": 400, "reasoning_chars": 1500}] * 2
    assert (
        effort_verdict(lo, hi) == (True, effort_verdict(lo, hi)[1])
        and "honoured" in effort_verdict(lo, hi)[1]
    )
    assert "IGNORED" in effort_verdict(lo, lo)[1]


def test_malformed_tool_calls():
    msg = {"tool_calls": [
        {"function": {"name": "send_email", "arguments": '{"to": "a"}'}},
        {"function": {"name": "send_email", "arguments": "{to: a}"}},
        {"function": {"name": "send_email", "arguments": "[1]"}},
        {"function": {"name": "no_such_tool", "arguments": "{}"}},
    ]}  # fmt: skip
    assert count_malformed_tool_calls(msg, {"send_email"}) == 3
    assert count_malformed_tool_calls({"content": "hi"}, {"send_email"}) == 0


def test_model_override(monkeypatch):
    monkeypatch.delenv("NVIDIA_MODEL", raising=False)
    assert resolve("nvidia", "z-ai/glm-5.3-flash").model == "z-ai/glm-5.3-flash"
