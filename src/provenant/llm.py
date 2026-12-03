"""The one LLM client every Provenant component uses.

Adapted from finextract's OpenAI-compatible provider (request spacing, Retry-After, clean stop on
daily limits, JSON-mode fallback), plus what finextract lacked:

- a SQLite response cache keyed by the SHA-256 of (provider, base URL, canonical request body), so
  reruns and ablations of non-LLM layers cost zero tokens, and two providers serving the same model
  ID never share a cached answer;
- `.env` loading and provider profiles (`provenant.providers`);
- per-call accounting: prompt/completion/reasoning tokens, provider-cached prompt tokens (and
  whether the provider reports them at all), wall time, rate-limit headers, and every back-off wait.

Temperature is always 0.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from provenant.providers import ProviderProfile

log = logging.getLogger(__name__)

DEFAULT_MODEL = "openai/gpt-oss-120b"


class LLMError(RuntimeError):
    """A request failed for a reason that retrying will not fix."""


class DailyLimitReached(LLMError):
    """The provider's daily quota is used up. Stop the run; reruns resume from the cache."""


class RequestTooLarge(LLMError):
    """One request exceeds the provider's per-request or per-minute token limit (e.g. Groq 413)."""


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_prompt_tokens: int = 0  # provider-side prompt cache hits (billed at a discount)
    reasoning_reported: bool = False  # provider returned completion_tokens_details.reasoning_tokens
    cached_reported: bool = False  # provider returned prompt_tokens_details.cached_tokens

    @property
    def uncached_prompt_tokens(self) -> int:
        return self.prompt_tokens - self.cached_prompt_tokens

    @classmethod
    def from_api(cls, u: dict | None) -> Usage:
        u = u or {}
        ptd = u.get("prompt_tokens_details") or {}
        ctd = u.get("completion_tokens_details") or {}
        return cls(
            prompt_tokens=int(u.get("prompt_tokens") or 0),
            completion_tokens=int(u.get("completion_tokens") or 0),
            reasoning_tokens=int(ctd.get("reasoning_tokens") or 0),
            cached_prompt_tokens=int(ptd.get("cached_tokens") or 0),
            reasoning_reported="reasoning_tokens" in ctd,
            cached_reported="cached_tokens" in ptd,
        )


@dataclass
class ChatResult:
    message: dict  # the assistant message, OpenAI format (content, tool_calls, ...)
    usage: Usage
    cache_hit: bool  # served from the local response cache: no tokens spent this time
    key: str  # cache key
    wall_s: float  # provider latency of the successful call (0 for a cache hit)
    finish_reason: str | None = None
    rate_limits: dict = field(default_factory=dict)  # x-ratelimit-* headers of the original call
    request_chars: int = 0
    waits: list = field(default_factory=list)  # back-offs before success: {status, wait_s, attempt}
    reasoning_chars: int = 0  # length of reasoning text if the provider returns it

    @property
    def wait_s(self) -> float:
        return sum(w["wait_s"] for w in self.waits)

    def record(self) -> dict:
        """A flat dict for JSONL run files."""
        d = asdict(self)
        d.pop("message")
        d["usage"]["uncached_prompt_tokens"] = self.usage.uncached_prompt_tokens
        d["wait_s"] = round(self.wait_s, 3)
        return d


def load_env(path: str | os.PathLike | None = None) -> None:
    """Load `.env` (repo root by default) without overriding variables already set."""
    load_dotenv(path or Path.cwd() / ".env", override=False)


def request_key(body: dict) -> str:
    blob = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ResponseCache:
    """SQLite cache: request key -> (response JSON, wall time, rate-limit headers, waits)."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, model TEXT, request TEXT, "
            "response TEXT, wall_s REAL, rate_limits TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
        cols = {row[1] for row in self._db.execute("PRAGMA table_info(responses)")}
        if "provider" not in cols:
            self._db.execute("ALTER TABLE responses ADD COLUMN provider TEXT")
        self._db.commit()

    def get(self, key: str) -> tuple[dict, float, dict] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT response, wall_s, rate_limits FROM responses WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        return json.loads(row[0]), row[1], json.loads(row[2] or "{}")

    def put(self, key: str, provider: str, body: dict, response: dict, wall_s: float, rate_limits: dict):
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO responses "
                "(key, provider, model, request, response, wall_s, rate_limits) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    provider,
                    body.get("model"),
                    json.dumps(body, ensure_ascii=False),
                    json.dumps(response, ensure_ascii=False),
                    wall_s,
                    json.dumps(rate_limits),
                ),
            )
            self._db.commit()

    def close(self) -> None:
        self._db.close()


class LLMClient:
    """OpenAI-compatible chat client with caching, pacing and rate-limit handling."""

    def __init__(
        self,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        cache_path: str | os.PathLike | None = None,
        min_interval: float | None = None,
        max_wait: float | None = None,
        timeout: float | None = None,
        session: requests.Session | None = None,
        provider: str = "custom",
        retries: int = 8,
    ):
        self.provider = provider
        self.model = model or os.environ.get("PROVENANT_MODEL") or DEFAULT_MODEL
        if not base_url:
            raise ValueError("base_url is required (use LLMClient.from_profile for a named provider)")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or ""
        self.min_interval = float(min_interval or 0)
        self.max_wait = float(max_wait if max_wait is not None else os.environ.get("PROVENANT_MAX_WAIT", 600))
        self.timeout = float(timeout if timeout is not None else os.environ.get("PROVENANT_TIMEOUT", 600))
        cache_path = cache_path or os.environ.get("PROVENANT_CACHE") or "data/cache/llm_cache.sqlite"
        self.cache = ResponseCache(cache_path)
        self.session = session or requests.Session()
        self.retries = retries
        self._throttle_lock = threading.Lock()
        self._last_request = 0.0
        self.json_mode_ok = True

    @classmethod
    def from_profile(cls, profile: ProviderProfile, **kw) -> LLMClient:
        return cls(
            model=profile.model,
            base_url=profile.base_url,
            api_key=profile.api_key(),
            min_interval=profile.min_interval,
            provider=profile.name,
            **kw,
        )

    # -- public -------------------------------------------------------------------------------

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        tool_choice: str | None = None,
        temperature: float = 0,
        extra: dict | None = None,
        use_cache: bool = True,
    ) -> ChatResult:
        """`temperature` and `use_cache=False` exist for the provider probe only; runs use 0 + cache."""
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": temperature}
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        if max_tokens:
            body["max_tokens"] = max_tokens
        if json_mode and self.json_mode_ok:
            body["response_format"] = {"type": "json_object"}
        if extra:
            body.update(extra)

        # The provider and endpoint are part of the key: the same model ID on two providers is two
        # different systems, and their answers must never be mixed.
        key = request_key({"__provider": self.provider, "__base_url": self.base_url, **body})
        request_chars = len(json.dumps(body, ensure_ascii=False))
        if use_cache:
            hit = self.cache.get(key)
            if hit is not None:
                data, wall_s, rate_limits = hit
                return self._result(data, key, True, wall_s, rate_limits, request_chars, [])

        if not self.api_key:
            raise LLMError(f"No API key for provider {self.provider!r}: set its key variable in .env")
        try:
            data, wall_s, rate_limits, waits = self._post(body)
        except LLMError as e:
            if (
                "response_format" in body
                and str(e).startswith(("400", "422"))
                and "json_validate" not in str(e)
            ):
                self.json_mode_ok = False
                log.warning("server rejected JSON mode (%s); continuing without it", str(e)[:120])
                return self.chat(
                    messages, tools, reasoning_effort=reasoning_effort, max_tokens=max_tokens,
                    json_mode=False, tool_choice=tool_choice, temperature=temperature, extra=extra,
                    use_cache=use_cache,
                )  # fmt: skip
            raise
        if use_cache:
            self.cache.put(key, self.provider, body, data, wall_s, rate_limits)
        return self._result(data, key, False, wall_s, rate_limits, request_chars, waits)

    # -- internals ----------------------------------------------------------------------------

    @staticmethod
    def _result(data, key, cache_hit, wall_s, rate_limits, request_chars, waits) -> ChatResult:
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        return ChatResult(
            message=message,
            usage=Usage.from_api(data.get("usage")),
            cache_hit=cache_hit,
            key=key,
            wall_s=0.0 if cache_hit else wall_s,
            finish_reason=choice.get("finish_reason"),
            rate_limits=rate_limits,
            request_chars=request_chars,
            waits=waits,
            reasoning_chars=len(reasoning) if isinstance(reasoning, str) else 0,
        )

    def _throttle(self) -> None:
        with self._throttle_lock:
            wait = self._last_request + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def _backoff(self, waits: list, status: int, wait: float, attempt: int, text: str) -> None:
        waits.append({"status": status, "wait_s": round(wait, 3), "attempt": attempt + 1})
        log.warning("%s %s, back-off %.1fs (attempt %d/%d): %s", self.provider, status, wait,
                    attempt + 1, self.retries, text[:160].replace("\n", " "))  # fmt: skip
        time.sleep(wait)

    def _post(self, body: dict) -> tuple[dict, float, dict, list]:
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        waits: list[dict] = []
        last = None
        for attempt in range(self.retries):
            self._throttle()
            t0 = time.monotonic()
            r = self.session.post(url, headers=headers, json=body, timeout=self.timeout)
            wall_s = time.monotonic() - t0
            last = r
            rate_limits = {k.lower(): v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit")}
            if r.status_code == 200:
                return r.json(), wall_s, rate_limits, waits
            text = r.text or ""
            low = text.lower()
            if r.status_code == 413 or "request too large" in low:
                raise RequestTooLarge(f"{r.status_code}: {text[:400]}")
            if r.status_code == 429:
                wait = _retry_after(r, min(60, 2 ** (attempt + 1)))
                if "per day" in low or "(tpd)" in low or "(rpd)" in low or wait > self.max_wait:
                    raise DailyLimitReached(f"429 daily limit (retry-after {wait:.0f}s): {text[:300]}")
                self._backoff(waits, 429, wait, attempt, text)
                continue
            if r.status_code in (500, 502, 503, 504, 529):
                self._backoff(waits, r.status_code, min(60, 2 ** (attempt + 1)), attempt, text)
                continue
            raise LLMError(f"{r.status_code}: {text[:400]}")
        raise LLMError(
            f"gave up after {self.retries} attempts: {last.status_code if last else '?'}; waits={waits}"
        )


def _retry_after(r: requests.Response, default: float) -> float:
    try:
        return float(r.headers.get("retry-after"))
    except (TypeError, ValueError):
        return default
