"""Offline tests for the cached LLM client (a fake HTTP session; no network)."""

import pytest

from provenant.llm import DailyLimitReached, LLMClient, LLMError, RequestTooLarge, request_key


class FakeResponse:
    def __init__(self, status, payload=None, text="", headers=None):
        self.status_code = status
        self._payload = payload or {}
        self.text = text
        self.headers = headers or {}

    def json(self):
        return self._payload


OK = {
    "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {
        "prompt_tokens": 100,
        "completion_tokens": 10,
        "prompt_tokens_details": {"cached_tokens": 64},
        "completion_tokens_details": {"reasoning_tokens": 4},
    },
}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.bodies = []

    def post(self, url, headers, json, timeout):
        self.bodies.append(json)
        return self.responses.pop(0)


def make(tmp_path, responses, **kw):
    session = FakeSession(responses)
    client = LLMClient(
        model="m",
        base_url="http://x",
        api_key="k",
        cache_path=tmp_path / "c.sqlite",
        min_interval=0,
        session=session,
        **kw,
    )
    return client, session


def test_cache_hit_spends_nothing(tmp_path):
    client, session = make(
        tmp_path, [FakeResponse(200, OK, headers={"x-ratelimit-remaining-tokens": "7000"})]
    )
    msgs = [{"role": "user", "content": "hello"}]
    first = client.chat(msgs, reasoning_effort="low")
    second = client.chat(msgs, reasoning_effort="low")
    assert len(session.bodies) == 1
    assert not first.cache_hit and second.cache_hit
    assert second.message["content"] == "hi"
    assert first.usage.cached_prompt_tokens == 64 and first.usage.uncached_prompt_tokens == 36
    assert first.usage.reasoning_tokens == 4
    assert first.rate_limits == {"x-ratelimit-remaining-tokens": "7000"}
    assert session.bodies[0]["temperature"] == 0


def test_key_depends_on_every_input():
    base = {"model": "m", "messages": [{"role": "user", "content": "a"}], "temperature": 0}
    assert request_key(base) == request_key(dict(reversed(list(base.items()))))
    assert request_key(base) != request_key({**base, "reasoning_effort": "low"})
    assert request_key(base) != request_key({**base, "tools": [{"type": "function"}]})


def test_daily_limit_stops(tmp_path):
    client, _ = make(
        tmp_path, [FakeResponse(429, text="Rate limit reached ... tokens per day (TPD): Limit 200000")]
    )
    with pytest.raises(DailyLimitReached):
        client.chat([{"role": "user", "content": "x"}])


def test_per_minute_429_waits_then_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr("provenant.llm.time.sleep", lambda s: None)
    client, session = make(
        tmp_path,
        [
            FakeResponse(429, text="tokens per minute (TPM)", headers={"retry-after": "3"}),
            FakeResponse(200, OK),
        ],
    )
    assert client.chat([{"role": "user", "content": "x"}]).message["content"] == "hi"
    assert len(session.bodies) == 2


def test_request_too_large(tmp_path):
    client, _ = make(tmp_path, [FakeResponse(413, text="Request too large for model")])
    with pytest.raises(RequestTooLarge):
        client.chat([{"role": "user", "content": "x"}])


def test_no_key_and_no_cache_fails_before_network(tmp_path):
    client, session = make(tmp_path, [])
    client.api_key = ""
    with pytest.raises(LLMError):
        client.chat([{"role": "user", "content": "x"}])
    assert session.bodies == []
