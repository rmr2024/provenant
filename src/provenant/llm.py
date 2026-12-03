"""The one LLM client every Provenant component uses.

Adapted from finextract's OpenAI-compatible provider (request spacing, Retry-After, clean stop on
daily limits, JSON-mode fallback), plus what finextract lacked:

- a SQLite response cache keyed by the SHA-256 of the canonical request body, so reruns and
  ablations of non-LLM layers cost zero tokens;
- `.env` loading;
- per-call accounting: prompt/completion/reasoning tokens, provider-cached prompt tokens, wall
  time, and the provider's rate-limit headers.

Temperature is always 0. Any OpenAI-compatible endpoint works (Groq by default).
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

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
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
        )


@dataclass
class ChatResult:
    message: dict  # the assistant message, OpenAI format (content, tool_calls, ...)
    usage: Usage
    cache_hit: bool  # served from the local response cache: no tokens spent this time
    key: str  # cache key (SHA-256 of the canonical request)
    wall_s: float  # provider latency of the original call (0 for a cache hit)
    finish_reason: str | None = None
    rate_limits: dict = field(default_factory=dict)  # x-ratelimit-* headers of the original call
    request_chars: int = 0

    def record(self) -> dict:
        """A flat dict for JSONL run files."""
        d = asdict(self)
        d.pop("message")
        d["usage"]["uncached_prompt_tokens"] = self.usage.uncached_prompt_tokens
        return d


def load_env(path: str | os.PathLike | None = None) -> None:
    """Load `.env` (repo root by default) without overriding variables already set."""
    load_dotenv(path or Path.cwd() / ".env", override=False)


def request_key(body: dict) -> str:
    blob = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ResponseCache:
    """SQLite cache: request key -> (response JSON, wall time, rate-limit headers)."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, model TEXT, request TEXT, "
            "response TEXT, wall_s REAL, rate_limits TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)"
        )
        self._db.commit()

    def get(self, key: str) -> tuple[dict, float, dict] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT response, wall_s, rate_limits FROM responses WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return None
        return json.loads(row[0]), row[1], json.loads(row[2] or "{}")

    def put(self, key: str, body: dict, response: dict, wall_s: float, rate_limits: dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO responses (key, model, request, response, wall_s, rate_limits) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    key,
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
    """OpenAI-compatible chat client with caching, throttling and rate-limit handling."""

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
    ):
        self.model = model or os.environ.get("PROVENANT_MODEL") or DEFAULT_MODEL
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key or os.environ.get("GROQ_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        self.min_interval = float(
            min_interval if min_interval is not None else os.environ.get("PROVENANT_MIN_INTERVAL", 0) or 0
        )
        self.max_wait = float(max_wait if max_wait is not None else os.environ.get("PROVENANT_MAX_WAIT", 600))
        self.timeout = float(timeout if timeout is not None else os.environ.get("PROVENANT_TIMEOUT", 600))
        cache_path = cache_path or os.environ.get("PROVENANT_CACHE") or "data/cache/llm_cache.sqlite"
        self.cache = ResponseCache(cache_path)
        self.session = session or requests.Session()
        self._throttle_lock = threading.Lock()
        self._last_request = 0.0
        self.json_mode_ok = True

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
    ) -> ChatResult:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": 0}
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

        key = request_key(body)
        request_chars = len(json.dumps(body, ensure_ascii=False))
        hit = self.cache.get(key)
        if hit is not None:
            data, wall_s, rate_limits = hit
            return self._result(data, key, True, wall_s, rate_limits, request_chars)

        if not self.api_key:
            raise LLMError("No API key: set GROQ_API_KEY (or OPENAI_API_KEY) in .env")
        try:
            data, wall_s, rate_limits = self._post(body)
        except LLMError as e:
            if (
                "response_format" in body
                and str(e).startswith(("400", "422"))
                and "json_validate" not in str(e)
            ):
                self.json_mode_ok = False
                log.warning("server rejected JSON mode (%s); continuing without it", str(e)[:120])
                return self.chat(
                    messages,
                    tools,
                    reasoning_effort=reasoning_effort,
                    max_tokens=max_tokens,
                    json_mode=False,
                    tool_choice=tool_choice,
                )
            raise
        self.cache.put(key, body, data, wall_s, rate_limits)
        return self._result(data, key, False, wall_s, rate_limits, request_chars)

    # -- internals ----------------------------------------------------------------------------

    @staticmethod
    def _result(data, key, cache_hit, wall_s, rate_limits, request_chars) -> ChatResult:
        choice = (data.get("choices") or [{}])[0]
        return ChatResult(
            message=choice.get("message") or {},
            usage=Usage.from_api(data.get("usage")),
            cache_hit=cache_hit,
            key=key,
            wall_s=0.0 if cache_hit else wall_s,
            finish_reason=choice.get("finish_reason"),
            rate_limits=rate_limits,
            request_chars=request_chars,
        )

    def _throttle(self) -> None:
        with self._throttle_lock:
            wait = self._last_request + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def _post(self, body: dict, retries: int = 6) -> tuple[dict, float, dict]:
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        last = None
        for attempt in range(retries):
            self._throttle()
            t0 = time.monotonic()
            r = self.session.post(url, headers=headers, json=body, timeout=self.timeout)
            wall_s = time.monotonic() - t0
            last = r
            rate_limits = {k.lower(): v for k, v in r.headers.items() if k.lower().startswith("x-ratelimit")}
            if r.status_code == 200:
                return r.json(), wall_s, rate_limits
            text = r.text or ""
            low = text.lower()
            if r.status_code == 413 or "request too large" in low:
                raise RequestTooLarge(f"{r.status_code}: {text[:400]}")
            if r.status_code == 429:
                wait = _retry_after(r, min(30, 2**attempt))
                if "per day" in low or "(tpd)" in low or "(rpd)" in low or wait > self.max_wait:
                    raise DailyLimitReached(f"429 daily limit (retry-after {wait:.0f}s): {text[:300]}")
                log.info("429, waiting %.1fs: %s", wait, text[:160])
                time.sleep(wait)
                continue
            if r.status_code in (500, 502, 503, 504, 529):
                time.sleep(min(30, 2**attempt))
                continue
            raise LLMError(f"{r.status_code}: {text[:400]}")
        raise LLMError(f"gave up after {retries} retries: {last.status_code if last else '?'}")


def _retry_after(r: requests.Response, default: float) -> float:
    try:
        return float(r.headers.get("retry-after"))
    except (TypeError, ValueError):
        return default
