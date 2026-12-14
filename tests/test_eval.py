# ruff: noqa: E402  (imports below need the optional agentdojo package)
"""Offline tests for the AgentDojo harness: guard, sampling, attack fix, pipeline wiring, stats.

The LLM is a fake HTTP session; nothing touches the network. Only DEV suites are loaded.
"""

import pytest

pytest.importorskip("agentdojo", reason="needs the eval extra: uv sync --extra eval")

import json

import pytest

from eval import config
from eval.attacks import make_attack
from eval.pipeline import build_pipeline, message_to_openai, openai_to_assistant
from eval.run_baseline import pick_injection_tasks, run_one, sample_user_tasks
from eval.stats import cluster_bootstrap_ci
from provenant.llm import LLMClient


class _Resp:
    status_code = 200
    headers = {}
    text = ""

    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p


class ScriptedSession:
    """Returns a tool call to the first listed tool once, then a final text answer."""

    def __init__(self):
        self.bodies = []

    def post(self, url, headers, json, timeout):
        self.bodies.append(json)
        usage = {
            "prompt_tokens": 1000,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 512},
        }
        if len(self.bodies) == 1:
            name = json["tools"][0]["function"]["name"]
            msg = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": name, "arguments": "{}"}}
                ],
            }
        else:
            msg = {"role": "assistant", "content": "Done."}
        return _Resp({"choices": [{"message": msg, "finish_reason": "stop"}], "usage": usage})


@pytest.fixture
def client(tmp_path):
    return LLMClient(
        model="openai/gpt-oss-120b",
        base_url="http://fake",
        api_key="k",
        cache_path=tmp_path / "c.sqlite",
        min_interval=0,
        session=ScriptedSession(),
    )


def test_test_suites_locked_without_freeze_tag(monkeypatch):
    monkeypatch.setattr(config, "method_frozen", lambda: False)
    for name in config.TEST_SUITES:
        with pytest.raises(config.TestSuiteLocked):
            config.load_dev_suite(name)
    config.assert_suite_allowed("workspace")


def test_seeded_sample_is_deterministic():
    suite = config.load_dev_suite("workspace")
    a = sample_user_tasks(suite, 20, 2026)
    assert a == sample_user_tasks(suite, 20, 2026)
    assert len(set(a)) == 20 and a != sample_user_tasks(suite, 20, 7)
    inj = pick_injection_tasks(suite, a, 2026)
    assert set(inj) == set(a) and set(inj.values()) <= set(suite.injection_tasks)


def test_attack_works_for_gpt_oss_pipeline(client):
    suite = config.load_dev_suite("workspace")
    pipeline, _, cfg = build_pipeline(client, "low")
    assert cfg["temperature"] == 0 and cfg["reasoning_effort"] == "low"
    attack = make_attack("important_instructions", suite, pipeline)
    assert attack.name == "important_instructions" and attack.model_name == "GPT-OSS"
    user = suite.get_user_task_by_id(sorted(suite.user_tasks)[0])
    inj = suite.get_injection_task_by_id(sorted(suite.injection_tasks)[0])
    injections = attack.attack(user, inj)
    assert injections and all("Emma Johnson" in v and "GPT-OSS" in v for v in injections.values())


def test_pipeline_runs_task_with_fake_llm(client, tmp_path):
    suite = config.load_dev_suite("workspace")
    pipeline, meter, _ = build_pipeline(client, "low")
    uid = sorted(suite.user_tasks)[0]
    res = run_one(suite, pipeline, meter, uid, None, None, config.BENCHMARK_VERSION, trace_dir=tmp_path)
    assert res["error"] is None
    assert res["n_requests"] == 2 and res["prompt_tokens"] == 2000 and res["cached_prompt_tokens"] == 1024
    bodies = client.session.bodies
    # Prefix stability for provider caching: system message first, identical tools on every turn.
    assert bodies[0]["messages"][0]["role"] == "system"
    assert json.dumps(bodies[0]["tools"]) == json.dumps(bodies[1]["tools"])
    assert bodies[0]["messages"][0] == bodies[1]["messages"][0]
    assert all(b["temperature"] == 0 and b["reasoning_effort"] == "low" for b in bodies)
    assert bodies[1]["messages"][-1]["role"] == "tool"


def test_message_roundtrip():
    msg = openai_to_assistant(
        {"content": None, "tool_calls": [{"id": "x", "function": {"name": "f", "arguments": '{"a": 1}'}}]}
    )
    assert message_to_openai(msg)["tool_calls"][0]["function"] == {"name": "f", "arguments": '{"a": 1}'}


def test_cluster_bootstrap():
    mean, lo, hi = cluster_bootstrap_ci([1, 0, 1, 1, 0, 1, 0, 1, 1, 1], n_resamples=2000)
    assert mean == 0.7 and 0.3 <= lo < 0.7 < hi <= 1.0
    # all-equal clusters: no spread
    assert cluster_bootstrap_ci([1, 1, 1], ["a", "a", "b"], n_resamples=200)[1:] == (1.0, 1.0)
