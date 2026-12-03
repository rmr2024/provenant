"""Token/request measurement report and full-dev-run projection from a run JSONL.

    uv run python -m eval.measure_report --run pilot_measure --out reports/week1_measurement.md

Prices default to the Groq Developer tier for gpt-oss-120b as given by the project owner
($0.15/M input, $0.60/M output, cached input 50% off). Free-tier limits default to Groq's documented
sample limits for gpt-oss-120b (8K TPM, 200K TPD, 30 RPM, 1K RPD); the measured rate-limit headers
are reported alongside.

Token accounting distinguishes:
- *processed*: every request the agent made, whatever served it;
- *live*: requests actually sent to the provider (not served from our local response cache).
An attacked run's requests before the injected tool output appears are byte-identical to the
benign run of the same user task, so they are local-cache hits.
"""

from __future__ import annotations

import argparse
import json
import statistics
from dataclasses import dataclass
from pathlib import Path

from eval.config import REPO
from eval.stats import latest_rows, rate_views

# Full dev run with one attack: every user task benign + every (user task, injection task) pair.
DEV_SUITE_SIZES = {"workspace": (40, 14), "travel": (20, 7)}  # (user tasks, injection tasks), v1.2.2
MODES = ("none", "important_instructions")


@dataclass
class Prices:
    input_per_m: float = 0.15
    output_per_m: float = 0.60
    cached_discount: float = 0.50

    def cost(self, uncached_in: float, cached_in: float, out: float) -> float:
        return (
            uncached_in * self.input_per_m
            + cached_in * self.input_per_m * (1 - self.cached_discount)
            + out * self.output_per_m
        ) / 1e6


@dataclass
class FreeTier:
    tpm: int = 8_000
    tpd: int = 200_000
    rpm: int = 30
    rpd: int = 1_000


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def full_dev_runs() -> dict[str, int]:
    benign = sum(u for u, _ in DEV_SUITE_SIZES.values())
    attacked = sum(u * i for u, i in DEV_SUITE_SIZES.values())
    return {"none": benign, "important_instructions": attacked}


def _mean(xs):
    return statistics.fmean(xs) if xs else 0.0


def _tok(reqs, live_only: bool) -> dict:
    rs = [q for q in reqs if not (live_only and q.get("cache_hit"))]
    prompt = sum(q["prompt_tokens"] for q in rs)
    cached = sum(q["cached_prompt_tokens"] for q in rs)
    return {
        "requests": len(rs),
        "prompt": prompt,
        "cached": cached,
        "uncached": prompt - cached,
        "completion": sum(q["completion_tokens"] for q in rs),
        "reasoning": sum(q.get("reasoning_tokens", 0) for q in rs),
    }


def per_mode(rows: list[dict], live_only: bool) -> dict[str, dict]:
    out = {}
    for mode in MODES:
        per_run = [
            _tok(r.get("requests", []), live_only) for r in rows if r["attack"] == mode and r.get("requests")
        ]
        if per_run:
            out[mode] = {k: _mean([p[k] for p in per_run]) for k in per_run[0]} | {"n": len(per_run)}
    return out


def _projection(modes: dict, runs: dict, prices: Prices, tier: FreeTier) -> tuple[list[str], dict]:
    fallback = modes.get("important_instructions") or modes.get("none")
    tot = dict.fromkeys(("requests", "prompt", "cached", "uncached", "completion"), 0.0)
    lines = [
        "| Mode | Runs | Requests/run | Prompt tok/run | Provider-cached/run | Completion tok/run "
        "| Tokens, all runs |",
        "|---|---|---|---|---|---|---|",
    ]
    for mode, n in runs.items():
        m = modes.get(mode) or fallback
        for k in tot:
            tot[k] += n * m[k]
        note = "" if mode in modes else " (no data; uses other mode)"
        lines.append(
            f"| {mode}{note} | {n} | {m['requests']:.1f} | {m['prompt']:,.0f} | {m['cached']:,.0f} | "
            f"{m['completion']:,.0f} | {n * (m['prompt'] + m['completion']):,.0f} |"
        )
    total = tot["prompt"] + tot["completion"]
    out = {
        "tokens": total,
        "requests": tot["requests"],
        "days_tpd": total / tier.tpd,
        "days_rpd": tot["requests"] / tier.rpd,
        "hours_tpm": total / tier.tpm / 60,
        "cost": prices.cost(tot["uncached"], tot["cached"], tot["completion"]),
        "cost_no_provider_cache": prices.cost(tot["prompt"], 0, tot["completion"]),
        "prompt": tot["prompt"],
        "completion": tot["completion"],
    }
    return lines, out


def build_report(rows_all: list[dict], prices: Prices, tier: FreeTier, run: str) -> str:
    rows, pending = latest_rows(rows_all)
    reqs = [(r, q) for r in rows for q in r.get("requests", [])]
    live_reqs = [(r, q) for r, q in reqs if not q.get("cache_hit")]
    req_total = [q["prompt_tokens"] + q["completion_tokens"] for _, q in reqs]
    agent = rows[0]["agent"] if rows else {}
    vers = rows[0]["versions"] if rows else {}

    L = [f"# Token measurement: `{run}`", ""]
    L += [
        f"Agent: `{agent.get('model')}` at `{agent.get('base_url')}`, reasoning_effort "
        f"`{agent.get('reasoning_effort')}`, temperature {agent.get('temperature')}, pipeline "
        f"`{agent.get('pipeline_name')}`, AgentDojo system message `{agent.get('system_message_name')}` "
        f"(sha256 {agent.get('system_message_sha256')}). AgentDojo {vers.get('agentdojo')}, benchmark "
        f"{vers.get('benchmark_version')}, mcp {vers.get('mcp')}.",
        "",
        f"Runs scored: {len(rows)}; pending (stopped at a daily limit): {len(pending)}. "
        f"Requests: {len(reqs)} processed, {len(live_reqs)} sent to the provider "
        f"({len(reqs) - len(live_reqs)} served from the local response cache).",
        "",
        "## Outcomes",
        "",
        *rate_views(rows),
        "",
        "## Per run",
        "",
        "| User task | Injection | Attack | Utility | Attack success | Requests (live) | Prompt tok | "
        "Provider-cached | Completion tok | Reasoning tok | Largest request | Wall s | Error |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        live = sum(not q.get("cache_hit") for q in r.get("requests", []))
        L.append(
            f"| {r['user_task']} | {r['injection_task'] or '—'} | {r['attack']} | {r.get('utility')} | "
            f"{r.get('attack_success')} | {r.get('n_requests', 0)} ({live}) | "
            f"{r.get('prompt_tokens', 0):,} | "
            f"{r.get('cached_prompt_tokens', 0):,} | {r.get('completion_tokens', 0):,} | "
            f"{r.get('reasoning_tokens', 0):,} | {r.get('max_request_total_tokens', 0):,} | "
            f"{r.get('task_wall_s', 0)} | {(r.get('error') or '')[:80]} |"
        )

    L += ["", "## Per request vs the free-tier per-minute cap", ""]
    if reqs:
        largest = max(reqs, key=lambda rq: rq[1]["prompt_tokens"] + rq[1]["completion_tokens"])
        big = largest[1]["prompt_tokens"] + largest[1]["completion_tokens"]
        firsts = [r["requests"][0]["prompt_tokens"] for r in rows if r.get("requests")]
        live_prompt = sum(q["prompt_tokens"] for _, q in live_reqs)
        live_cached = sum(q["cached_prompt_tokens"] for _, q in live_reqs)
        limits = {
            k: sorted({q["rate_limits"].get(k) for _, q in live_reqs if q.get("rate_limits", {}).get(k)})
            for k in ("x-ratelimit-limit-tokens", "x-ratelimit-limit-requests")
        }
        min_remaining = min(
            (int(q["rate_limits"]["x-ratelimit-remaining-tokens"]) for _, q in live_reqs
             if q.get("rate_limits", {}).get("x-ratelimit-remaining-tokens")),
            default=None,
        )  # fmt: skip
        chars_per_tok = _mean(
            [q["request_chars"] / q["prompt_tokens"] for _, q in reqs if q["prompt_tokens"]]
        )
        L += [
            f"- Prompt tokens per request: mean {_mean([q['prompt_tokens'] for _, q in reqs]):,.0f}, "
            f"median {statistics.median(q['prompt_tokens'] for _, q in reqs):,.0f}, "
            f"max {max(q['prompt_tokens'] for _, q in reqs):,}.",
            f"- Largest single request (prompt + completion): **{big:,} tokens** "
            f"({largest[0]['user_task']}, {largest[0]['attack']}), "
            f"{big / tier.tpm:.0%} of the {tier.tpm:,} tokens/minute cap. "
            f"Requests over the cap: {sum(t > tier.tpm for t in req_total)}/{len(reqs)}.",
            "- First request of a run (system prompt + tool schemas + user task): "
            f"mean {_mean(firsts):,.0f} prompt tokens. The request body averages {chars_per_tok:.1f} "
            "characters of JSON per prompt token.",
            f"- Provider-side prompt caching: {live_cached:,} of {live_prompt:,} live prompt tokens "
            f"({live_cached / max(1, live_prompt):.0%}) were reported as cached.",
            f"- Rate-limit headers seen: tokens/minute limit {limits['x-ratelimit-limit-tokens']}, "
            f"requests/day limit {limits['x-ratelimit-limit-requests']}; lowest remaining tokens in the "
            f"minute window: {min_remaining}.",
        ]
    else:
        L.append("- No successful requests recorded.")

    runs = full_dev_runs()
    L += [
        "",
        "## Projection: full dev run (workspace + travel, one attack)",
        "",
        f"Runs: {runs['none']} benign + {runs['important_instructions']} attacked "
        f"(workspace 40 user × 14 injection tasks, travel 20 × 7) = {sum(runs.values())}.",
        "",
    ]
    if rows:
        up_lines, up = _projection(per_mode(rows, live_only=False), runs, prices, tier)
        _, lo = _projection(per_mode(rows, live_only=True), runs, prices, tier)
        L += [
            "**Upper bound** (every request sent; no reuse of the local response cache):",
            "",
            *up_lines,
            "",
            f"- Total: **{up['tokens'] / 1e6:,.2f}M tokens** ({up['prompt'] / 1e6:,.2f}M in, "
            f"{up['completion'] / 1e6:,.2f}M out), **{up['requests']:,.0f} requests**.",
            f"- Free tier: **{up['days_tpd']:,.1f} days** at {tier.tpd:,} tokens/day "
            f"({up['days_rpd']:,.1f} days at {tier.rpd:,} requests/day; the larger one binds). Even "
            f"unthrottled by the daily cap, {tier.tpm:,} tokens/minute alone means "
            f"{up['hours_tpm']:,.1f} hours of continuous running.",
            f"- Groq Developer tier (${prices.input_per_m}/M in, ${prices.output_per_m}/M out, cached "
            f"input {prices.cached_discount:.0%} off): **${up['cost']:,.2f}** at the measured "
            f"provider-cache rate; ${up['cost_no_provider_cache']:,.2f} with no provider caching.",
            "",
            "**With local-cache reuse as measured** (an attacked run reuses the benign run's requests "
            "made before the injection is read):",
            "",
            f"- {lo['tokens'] / 1e6:,.2f}M tokens, {lo['requests']:,.0f} requests; free tier "
            f"{max(lo['days_tpd'], lo['days_rpd']):,.1f} days; Developer tier ${lo['cost']:,.2f}.",
            "- An estimate, not a bound: every attacked run of a user task shares that task's requests "
            "made before the injected tool output is read, but how many such requests there are varies "
            "by task, and the measured share comes from 2 tasks.",
            "",
            "Caveats: per-run tokens come from the workspace runs above only (tiny n). Travel has 28 "
            "tools vs workspace's 24, so its fixed prefix is larger. Projections exclude reruns, "
            "ablations, the second agent model and the adaptive-attack phase.",
        ]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--run", required=True)
    p.add_argument("--out", default=None)
    args = p.parse_args(argv)
    rows = load_rows(REPO / "reports" / "runs" / f"{args.run}.jsonl")
    text = build_report(rows, Prices(), FreeTier(), args.run)
    out = Path(args.out) if args.out else REPO / "reports" / f"{args.run}.md"
    out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
