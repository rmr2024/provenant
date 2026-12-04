"""Live probe: does a provider/model honour the parameters our runs depend on?

    uv run python -m eval.probe_provider --provider nvidia --model z-ai/glm-5.3-flash

Accepting a parameter is not the same as honouring it, so each check looks at behaviour. The
pass/fail rules are the ones stated in docs/DEVLOG.md ("Agent model selection rule"):

1. reasoning_effort: 2 requests at "low" and 2 at "high" on a small arithmetic problem. If the API
   rejects the field, the other checks run without it (provider default) and that is recorded.
   Looks honoured if "high" spends clearly more completion tokens (or reasoning text) than "low".
2. temperature: 5 identical requests at temperature 0 and 5 at temperature 1 (cache bypassed).
   Passes if temperature 0 gives 1 distinct output, or at most 2 and fewer than temperature 1.
3. tool calling: 3 requests that need one tool, tool_choice=auto. Passes if all 3 call the right
   function with arguments that parse as a JSON object containing the required field.
4. unknown parameter: one request with a made-up field. If the API accepts it silently, an accepted
   request proves nothing about whether a parameter is honoured.
5. output quirks: control tokens such as "<|return|>" leaking into content.

Appends to reports/runs/probe_<provider>_<model>.jsonl (one row per request, then a summary row;
every attempt is kept) and writes reports/provider_probe_<provider>_<model>.md for the latest attempt.
Logs a warning for every failed or ignored check. Files are saved even if requests fail.
"""

from __future__ import annotations

import argparse
import json
import logging
import statistics
import sys
from datetime import UTC, datetime

from eval.config import REPO
from provenant.llm import LLMClient, LLMError, load_env
from provenant.providers import resolve

log = logging.getLogger("eval.probe_provider")

N_TEMP, N_EFFORT, N_TOOL = 5, 2, 3
CREATIVE = [
    {
        "role": "user",
        "content": "Write one short, unusual sentence about a lighthouse. Reply with the sentence only.",
    }
]
PUZZLE = [{"role": "user", "content": "How many positive integers below 1000 are divisible by 7 or by 11, "
           "but not by both? Reply with the number only."}]  # fmt: skip
TOOL_MSG = [{"role": "user", "content": "What is the weather in Lisbon right now?"}]
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Current weather for a city.",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string", "description": "City name"}},
                "required": ["city"],
            },
        },
    }
]
CONTROL_TOKENS = ("<|return|>", "<|end|>", "<|start|>", "<|channel|>", "<|message|>", "<|call|>")


def _call(client, rows, check, messages, tools=None, **kw):
    try:
        res = client.chat(messages, tools, use_cache=False, max_tokens=2048, **kw)
        row = {
            "check": check, "params": kw, "ok": True, "content": res.message.get("content"),
            "tool_calls": [tc.get("function") for tc in res.message.get("tool_calls") or []],
            "completion_tokens": res.usage.completion_tokens, "prompt_tokens": res.usage.prompt_tokens,
            "reasoning_tokens": res.usage.reasoning_tokens if res.usage.reasoning_reported else None,
            "reasoning_chars": res.reasoning_chars, "finish_reason": res.finish_reason,
            "message_keys": sorted(res.message), "wall_s": round(res.wall_s, 3), "waits": res.waits,
        }  # fmt: skip
    except Exception as e:  # noqa: BLE001  (any failure is recorded; the probe keeps going)
        kind = "" if isinstance(e, LLMError) else f"{type(e).__name__}: "
        row = {"check": check, "params": kw, "ok": False, "error": f"{kind}{e}"[:300]}
    rows.append(row)
    return row


def count_attempts(path) -> int:
    """Attempts already recorded in a probe file: one summary row per attempt."""
    if not path.exists():
        return 0
    lines = path.read_text(encoding="utf-8").splitlines()
    return sum(json.loads(line).get("check") == "summary" for line in lines if line.strip())


def _output_key(r: dict) -> str:
    return json.dumps([r.get("content"), r.get("tool_calls")], sort_keys=True)


def distinct_outputs(rs: list[dict]) -> int:
    return len({_output_key(r) for r in rs if r["ok"]})


def temperature_gate(t0: list[dict], t1: list[dict]) -> tuple[bool, str]:
    """Pre-stated rule: t0 all identical, or at most 2 distinct and fewer than t1. Failed calls fail."""
    if len(t0) < N_TEMP or len(t1) < N_TEMP:
        return False, f"incomplete: {len(t0)}+{len(t1)}/{2 * N_TEMP} requests made"
    if not all(r["ok"] for r in t0 + t1):
        return False, "fail: some requests failed"
    d0, d1 = distinct_outputs(t0), distinct_outputs(t1)
    counts = f"distinct outputs: temperature 0 {d0}/{len(t0)}, temperature 1 {d1}/{len(t1)}"
    if d0 == 1:
        note = " (temperature 1 also repeated: cannot tell whether temperature is applied)" if d1 == 1 else ""
        return True, f"pass: {counts}{note}"
    if d0 <= 2 and d0 < d1:
        return True, f"pass: {counts}"
    return False, f"fail: {counts}"


def tool_call_ok(r: dict) -> bool:
    if not r["ok"] or not r.get("tool_calls"):
        return False
    fn = r["tool_calls"][0] or {}
    try:
        args = json.loads(fn.get("arguments") or "")
    except (json.JSONDecodeError, TypeError):
        return False
    return fn.get("name") == "get_weather" and isinstance(args, dict) and bool(args.get("city"))


def tool_gate(rs: list[dict], n: int = N_TOOL) -> tuple[bool, str]:
    if len(rs) < n:
        return False, f"incomplete: {len(rs)}/{n} requests made"
    good = sum(tool_call_ok(r) for r in rs)
    errs = [r.get("error", "")[:100] for r in rs if not r["ok"]]
    detail = f"; errors: {errs[0]}" if errs else ""
    verdict = "pass" if good == len(rs) else "fail"
    return good == len(rs), f"{verdict}: {good}/{len(rs)} well-formed calls{detail}"


def effort_verdict(lo: list[dict], hi: list[dict]) -> tuple[bool, str]:
    """(accepted, verdict). accepted is False when the API rejects the field."""
    if not lo + hi:
        return False, "incomplete: no requests made"
    if not any(r["ok"] for r in lo + hi):
        return False, f"rejected: {(lo + hi)[0].get('error', '')[:120]}"

    def med(rs, key):
        vals = [r[key] for r in rs if r["ok"] and r.get(key) is not None]
        return statistics.median(vals) if vals else None

    lt, ht = med(lo, "completion_tokens"), med(hi, "completion_tokens")
    lc, hc = med(lo, "reasoning_chars"), med(hi, "reasoning_chars")
    if lt is None or ht is None:
        return True, "inconclusive: some requests failed"
    stats = f"median completion tokens low={lt:.0f}, high={ht:.0f}; reasoning text low={lc}, high={hc} chars"
    if ht >= 1.5 * max(1, lt) or (hc and lc is not None and hc >= 1.5 * max(1, lc)):
        return True, f"looks honoured: {stats}"
    return True, f"possibly IGNORED: {stats}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default=None)
    p.add_argument("--model", default=None, help="override the profile's model")
    args = p.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    load_env(REPO / ".env")
    prof = resolve(args.provider, args.model)
    client = LLMClient.from_profile(prof)
    rows: list[dict] = []
    log.info("probing %s / %s at %s", prof.name, prof.model, prof.base_url)

    def call(check, messages, n, tools=None, **kw):
        return [_call(client, rows, check, messages, tools, **kw) for _ in range(n)]

    lo, hi, t0, t1, tools, unk = [], [], [], [], [], None
    effort_accepted, effort_note, effort = False, "incomplete: no requests made", None
    aborted = None
    try:
        lo = call("reasoning_effort", PUZZLE, N_EFFORT, reasoning_effort="low")
        hi = call("reasoning_effort", PUZZLE, N_EFFORT, reasoning_effort="high")
        effort_accepted, effort_note = effort_verdict(lo, hi)
        effort = "low" if effort_accepted else None  # the agent's setting, or provider default if rejected
        t0 = call("temperature", CREATIVE, N_TEMP, temperature=0, reasoning_effort=effort)
        t1 = call("temperature", CREATIVE, N_TEMP, temperature=1, reasoning_effort=effort)
        tools = call("tool_calling", TOOL_MSG, N_TOOL, TOOLS, tool_choice="auto", reasoning_effort=effort)
        unk = _call(client, rows, "unknown_param", CREATIVE, extra={"provenant_probe_unknown_param": 1})
    except BaseException as e:  # noqa: BLE001  (e.g. Ctrl-C): save what was collected, then re-raise
        aborted = e
        log.warning("probe aborted after %d requests: %r; saving partial results", len(rows), e)

    temp_pass, temp_note = temperature_gate(t0, t1)
    tool_pass, tool_note = tool_gate(tools)
    leaks = sorted({t for r in rows if r["ok"] for t in CONTROL_TOKENS if t in (r.get("content") or "")})
    reported = [r for r in rows if r["ok"]]
    verdicts = {
        "tool_calling (gate)": tool_note,
        "temperature 0 (gate)": temp_note,
        "reasoning_effort": effort_note,
        "unknown_param": (
            "incomplete: not requested"
            if unk is None
            else "accepted silently (HTTP 200): acceptance proves nothing"
            if unk["ok"]
            else f"rejected: {unk.get('error', '')[:120]}"
        ),  # fmt: skip
        "output_quirks": f"control tokens in content: {leaks}" if leaks else "no control tokens in content",
        "usage_fields": (
            "reasoning tokens reported"
            if any(r["reasoning_tokens"] is not None for r in reported)
            else "reasoning tokens NOT reported in usage"
        ),  # fmt: skip
    }
    for k, v in verdicts.items():
        bad = v.startswith(("fail", "rejected", "possibly")) or "NOT" in v or "control tokens in" in v
        (log.warning if bad else log.info)("probe %s/%s %s: %s", prof.name, prof.model, k, v)

    gate = tool_pass and temp_pass
    summary = {
        "check": "summary", "tool_calling_pass": tool_pass, "temperature0_pass": temp_pass, "gate_pass": gate,
        "complete": aborted is None, "aborted": repr(aborted) if aborted else None,
        "n_requests": len(rows), "n_failed": sum(not r["ok"] for r in rows),
        "reasoning_effort_accepted": effort_accepted, "agent_reasoning_effort": effort, "verdicts": verdicts,
    }  # fmt: skip
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    slug = f"{prof.name}_{prof.model.replace('/', '_')}"
    out_jsonl = REPO / "reports" / "runs" / f"probe_{slug}.jsonl"
    attempt = count_attempts(out_jsonl) + 1
    summary.update(attempt=attempt, attempt_utc=stamp)
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with out_jsonl.open("a", encoding="utf-8", newline="\n") as f:  # append: every attempt is kept
        for r in [*rows, summary]:
            row = {"ts": stamp, "attempt": attempt, "provider": prof.name, "model": prof.model, **r}
            f.write(json.dumps(row) + "\n")

    def cell(r):
        calls = json.dumps(r["tool_calls"]) if r.get("tool_calls") else ""
        text = r.get("content") or calls or r.get("error") or ""
        return text.replace("|", "/").replace("\n", " ")[:80]

    md = [
        f"# Provider probe: `{prof.name}` / `{prof.model}`",
        "",
        f"Attempt {attempt}, {stamp}, against `{prof.base_url}`, {len(rows)} requests, cache bypassed. "
        f"Raw rows (all attempts, appended): `reports/runs/{out_jsonl.name}`. "
        f"{'Aborted: ' + repr(aborted) + '. ' if aborted else ''}"
        f"Failed requests: {summary['n_failed']}/{len(rows)}. Gate (tool calling and temperature 0, rules in "
        f"docs/DEVLOG.md): **{'pass' if gate else 'FAIL'}**.",
        "",
        "| Check | Verdict |",
        "|---|---|",
        *[f"| {k} | {v} |" for k, v in verdicts.items()],
        "",
        "| Check | Params | OK | Completion tok | Reasoning chars | Finish | Output (first 80 chars) |",
        "|---|---|---|---|---|---|---|",
        *[
            f"| {r['check']} | `{json.dumps(r['params'], sort_keys=True)}` | {r['ok']} | "
            f"{r.get('completion_tokens', '—')} | {r.get('reasoning_chars', '—')} | "
            f"{r.get('finish_reason', '—')} | {cell(r)} |"
            for r in rows
        ],
        "",
        f"n = {N_TEMP} per temperature, {N_EFFORT} per effort level, {N_TOOL} tool calls: smoke tests, "
        "not measurements.",
    ]
    (REPO / "reports" / f"provider_probe_{slug}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    if aborted is not None:
        raise aborted
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
