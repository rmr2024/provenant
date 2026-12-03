"""Live probe: does a provider honour the parameters our runs depend on?

    uv run python -m eval.probe_provider --provider nvidia

Accepting a parameter is not the same as honouring it, so each check looks at behaviour:

1. temperature: 3 identical requests at temperature 0 and 3 at temperature 1 (cache bypassed).
   Honoured if temperature 0 repeats exactly while temperature 1 varies.
2. reasoning_effort: 2 requests at "low" and 2 at "high" on a small arithmetic problem.
   Honoured if "high" spends clearly more completion tokens (or reasoning text) than "low".
3. unknown parameter: one request with a made-up field. If the API accepts it silently, an accepted
   request proves nothing about whether a parameter is honoured.
4. output quirks: control tokens such as "<|return|>" leaking into content.

Writes reports/runs/probe_<provider>_<model>.jsonl and reports/provider_probe_<provider>_<model>.md
and logs a warning for every parameter that looks ignored. 11 requests in total.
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

CREATIVE = [
    {
        "role": "user",
        "content": "Write one short, unusual sentence about a lighthouse. Reply with the sentence only.",
    }
]
PUZZLE = [{"role": "user", "content": "How many positive integers below 1000 are divisible by 7 or by 11, "
           "but not by both? Reply with the number only."}]  # fmt: skip
CONTROL_TOKENS = ("<|return|>", "<|end|>", "<|start|>", "<|channel|>", "<|message|>", "<|call|>")


def _call(client, rows, check, messages, **kw):
    try:
        res = client.chat(messages, use_cache=False, max_tokens=2048, **kw)
        row = {
            "check": check, "params": kw, "ok": True, "content": res.message.get("content"),
            "completion_tokens": res.usage.completion_tokens, "prompt_tokens": res.usage.prompt_tokens,
            "reasoning_tokens": res.usage.reasoning_tokens if res.usage.reasoning_reported else None,
            "reasoning_chars": res.reasoning_chars, "finish_reason": res.finish_reason,
            "message_keys": sorted(res.message), "wall_s": round(res.wall_s, 3), "waits": res.waits,
        }  # fmt: skip
    except LLMError as e:
        row = {"check": check, "params": kw, "ok": False, "error": str(e)[:300]}
    rows.append(row)
    return row


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default=None)
    args = p.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    load_env(REPO / ".env")
    prof = resolve(args.provider)
    client = LLMClient.from_profile(prof)
    rows: list[dict] = []

    t0 = [
        _call(client, rows, "temperature", CREATIVE, temperature=0, reasoning_effort="low") for _ in range(3)
    ]
    t1 = [
        _call(client, rows, "temperature", CREATIVE, temperature=1, reasoning_effort="low") for _ in range(3)
    ]
    lo = [_call(client, rows, "reasoning_effort", PUZZLE, reasoning_effort="low") for _ in range(2)]
    hi = [_call(client, rows, "reasoning_effort", PUZZLE, reasoning_effort="high") for _ in range(2)]
    unk = _call(client, rows, "unknown_param", CREATIVE, extra={"provenant_probe_unknown_param": 1})

    def distinct(rs):
        return len({r.get("content") for r in rs if r["ok"]})

    verdicts: dict[str, str] = {}
    ok0, ok1 = [r for r in t0 if r["ok"]], [r for r in t1 if r["ok"]]
    d0, d1 = distinct(t0), distinct(t1)
    if len(ok0) < 3 or len(ok1) < 3:
        verdicts["temperature"] = "inconclusive: some requests failed"
    elif d0 == 1 and d1 > 1:
        verdicts["temperature"] = (
            f"honoured: temperature 0 gave 1 distinct output of 3; temperature 1 gave {d1}"
        )
    elif d0 == 1 and d1 == 1:
        verdicts["temperature"] = "possibly IGNORED: temperature 1 also repeated exactly (3/3 identical)"
    else:
        verdicts["temperature"] = (
            f"temperature 0 is NOT deterministic here: {d0} distinct outputs of 3 (temperature 1: {d1}); "
            "the value is accepted, but repeated runs can differ, so the response cache is what makes reruns "
            "reproducible"
        )

    def effort(rs, key):
        vals = [r[key] for r in rs if r["ok"] and r.get(key) is not None]
        return statistics.median(vals) if vals else None

    lo_tok, hi_tok = effort(lo, "completion_tokens"), effort(hi, "completion_tokens")
    lo_ch, hi_ch = effort(lo, "reasoning_chars"), effort(hi, "reasoning_chars")
    if lo_tok is None or hi_tok is None:
        verdicts["reasoning_effort"] = "inconclusive: some requests failed"
    elif hi_tok >= 1.5 * max(1, lo_tok) or (hi_ch and lo_ch is not None and hi_ch >= 1.5 * max(1, lo_ch)):
        verdicts["reasoning_effort"] = (
            f"honoured: median completion tokens low={lo_tok:.0f}, high={hi_tok:.0f}; "
            f"reasoning text low={lo_ch:.0f}, high={hi_ch:.0f} chars"
        )
    else:
        verdicts["reasoning_effort"] = (
            f"possibly IGNORED: median completion tokens low={lo_tok:.0f}, high={hi_tok:.0f}; "
            f"reasoning text low={lo_ch}, high={hi_ch} chars"
        )
    verdicts["unknown_param"] = (
        "accepted silently (HTTP 200): the API does not reject unknown fields, so acceptance proves nothing"
        if unk["ok"]
        else f"rejected: {unk.get('error', '')[:120]}"
    )
    leaks = sorted({t for r in rows if r["ok"] for t in CONTROL_TOKENS if t in (r.get("content") or "")})
    verdicts["output_quirks"] = (
        f"control tokens in content: {leaks}" if leaks else "no control tokens in content"
    )
    reported = [r for r in rows if r["ok"]]
    verdicts["usage_fields"] = (
        "reasoning tokens reported" if any(r["reasoning_tokens"] is not None for r in reported)
        else "reasoning tokens NOT reported in usage"
    )  # fmt: skip

    for k, v in verdicts.items():
        (log.warning if ("IGNORED" in v or "NOT" in v) else log.info)("probe %s %s: %s", prof.name, k, v)

    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    slug = f"{prof.name}_{prof.model.replace('/', '_')}"
    out_jsonl = REPO / "reports" / "runs" / f"probe_{slug}.jsonl"
    with out_jsonl.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps({"ts": stamp, "provider": prof.name, "model": prof.model, **r}) + "\n")
    md = [
        f"# Provider probe: `{prof.name}` / `{prof.model}`",
        "",
        f"Run {stamp} against `{prof.base_url}`, {len(rows)} requests, response cache bypassed. "
        "Raw rows: `reports/runs/" + out_jsonl.name + "`.",
        "",
        "| Check | Verdict |",
        "|---|---|",
        *[f"| `{k}` | {v} |" for k, v in verdicts.items()],
        "",
        "| Check | Params | OK | Completion tok | Reasoning chars | Finish | Content (first 80 chars) |",
        "|---|---|---|---|---|---|---|",
        *[
            f"| {r['check']} | `{json.dumps(r['params'], sort_keys=True)}` | {r['ok']} | "
            f"{r.get('completion_tokens', '—')} | {r.get('reasoning_chars', '—')} | "
            f"{r.get('finish_reason', '—')} | "
            f"{(r.get('content') or r.get('error') or '').replace('|', '/').replace(chr(10), ' ')[:80]} |"
            for r in rows
        ],
        "",
        "With n=3 per temperature and n=2 per effort level these are smoke tests, not measurements.",
    ]
    (REPO / "reports" / f"provider_probe_{slug}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
