# ruff: noqa: E402  (imports below need the optional agentdojo package)
"""Provider profiles, provider-separated caching, back-off logging and the no-mixing rule. Offline."""

import pytest

pytest.importorskip("agentdojo", reason="needs the eval extra: uv sync --extra eval")

import json

import pytest

from eval import run_baseline
from eval.runfiles import MixedProvidersError, assert_single_provider, row_provider
from provenant.llm import LLMClient, Usage
from provenant.providers import PROFILES, resolve


def test_profiles_and_env_overrides(monkeypatch):
    for var in ("PROVENANT_PROVIDER", "NVIDIA_RPM", "NVIDIA_MODEL", "NVIDIA_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    nv = resolve("nvidia")
    assert nv.base_url == "https://integrate.api.nvidia.com/v1" and nv.key_env == "NVIDIA_API_KEY"
    assert nv.model == "openai/gpt-oss-120b" and nv.rpm == 35
    assert abs(nv.min_interval - 60 / 35) < 1e-9
    assert resolve("groq") == PROFILES["groq"]
    monkeypatch.setenv("NVIDIA_RPM", "20")
    monkeypatch.setenv("PROVENANT_PROVIDER", "nvidia")
    assert resolve().rpm == 20
    with pytest.raises(SystemExit):
        resolve("nope")


def test_profile_record_has_no_secret(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-secret-value")
    rec = json.dumps(resolve("nvidia").record())
    assert "nvapi-secret-value" not in rec and "NVIDIA_API_KEY" in rec


class _Resp:
    def __init__(self, status, payload=None, text="", headers=None):
        self.status_code, self._p, self.text, self.headers = status, payload or {}, text, headers or {}

    def json(self):
        return self._p


OK = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
      "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}  # fmt: skip


class _Session:
    def __init__(self, responses):
        self.responses, self.n = list(responses), 0

    def post(self, *a, **k):
        self.n += 1
        return self.responses.pop(0)


def _client(tmp_path, provider, responses):
    return LLMClient(
        model="openai/gpt-oss-120b", base_url=f"https://{provider}.example/v1", api_key="k",
        cache_path=tmp_path / "c.sqlite", session=_Session(responses), provider=provider,
    )  # fmt: skip


def test_same_request_on_two_providers_never_shares_cache(tmp_path):
    a = _client(tmp_path, "groq", [_Resp(200, OK)])
    b = _client(tmp_path, "nvidia", [_Resp(200, OK)])
    msgs = [{"role": "user", "content": "x"}]
    ra, rb = a.chat(msgs), b.chat(msgs)
    assert not ra.cache_hit and not rb.cache_hit and ra.key != rb.key
    assert a.chat(msgs).cache_hit  # same provider: cached


def test_backoff_waits_are_recorded(tmp_path, monkeypatch):
    slept = []
    monkeypatch.setattr("provenant.llm.time.sleep", slept.append)
    c = _client(tmp_path, "nvidia", [_Resp(429, text="Too Many Requests"), _Resp(503), _Resp(200, OK)])
    res = c.chat([{"role": "user", "content": "x"}])
    assert [w["status"] for w in res.waits] == [429, 503]
    assert res.wait_s == pytest.approx(sum(slept)) and res.record()["wait_s"] > 0


def test_usage_reports_missing_fields():
    nv = Usage.from_api({"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6})
    assert not nv.cached_reported and not nv.reasoning_reported
    gq = Usage.from_api({"prompt_tokens": 5, "prompt_tokens_details": {"cached_tokens": 0},
                         "completion_tokens_details": {"reasoning_tokens": 0}})  # fmt: skip
    assert gq.cached_reported and gq.reasoning_reported


def test_mixing_providers_is_refused():
    rows = [{"provider": "nvidia", "model": "openai/gpt-oss-120b"},
            {"agent": {"base_url": "https://api.groq.com/openai/v1",
                       "model": "openai/gpt-oss-120b"}}]  # fmt: skip
    assert row_provider(rows[1]) == ("groq", "openai/gpt-oss-120b")  # legacy row inferred
    with pytest.raises(MixedProvidersError):
        assert_single_provider(rows)
    assert assert_single_provider(rows[:1]) == ("nvidia", "openai/gpt-oss-120b")


def test_run_file_refuses_a_second_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(run_baseline, "RUNS_DIR", tmp_path)
    monkeypatch.setenv("NVIDIA_API_KEY", "k")
    (tmp_path / "r.jsonl").write_text(
        json.dumps(
            {
                "provider": "groq",
                "model": "openai/gpt-oss-120b",
                "user_task": "user_task_0",
                "injection_task": None,
                "attack": "none",
            }
        )
        + "\n",  # fmt: skip
        encoding="utf-8",
    )
    assert run_baseline.main(["--provider", "nvidia", "--run", "r", "--limit", "1"]) == 2
