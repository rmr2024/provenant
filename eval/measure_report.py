"""Token/request measurement report and full-dev-run projection from a run JSONL.

    uv run python -m eval.measure_report --run pilot_measure --out reports/week1_measurement.md

Prices are parameters (defaults: Groq Developer tier for gpt-oss-120b as given by the project owner,
$0.15/M input, $0.60/M output, cached input 50% off). Free-tier limits default to Groq's documented
sample limits for gpt-oss-120b (8K TPM, 200K TPD, 30 RPM, 1K RPD); check the console for yours.
"""

from __future__ import annotations

import argparse
import json
import statistics
from dataclasses import dataclass
from pathlib import Path

from eval.config import REPO

# Full dev run with one attack: every user task benign + every (user task, injection task) pair.
DEV_SUITE_SIZES = {"workspace": (40, 14), "travel": (20, 7)}  # (user tasks, injection tasks), v1.2.2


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


def per_mode(rows: list[dict]) -> dict[str, dict]:
    out = {}
    for mode in ("none", "important_instructions"):
        rs = [r for r in rows if r["attack"] == mode and r.get("n_requests")]
        if not rs:
            continue
        out[mode] = {
            "n_tasks": len(rs),
            "requests": _mean([r["n_requests"] for r in rs]),
            "prompt": _mean([r["prompt_tokens"] for r in rs]),
            "cached": _mean([r["cached_prompt_tokens"] for r in rs]),
            "uncached": _mean([r["uncached_prompt_tokens"] for r in rs]),
            "completion": _mean([r["completion_tokens"] for r in rs]),
            "reasoning": _mean([r["reasoning_tokens"] for r in rs]),
            "wall": _mean([r["task_wall_s"] for r in rs]),
        }
    return out


def build_report(rows: list[dict], prices: Prices, tier: FreeTier, run: str) -> str:
    reqs = [(r, q) for r in rows for q in r.get("requests", [])]
    req_prompt = [q["prompt_tokens"] for _, q in reqs]
    req_total = [q["prompt_tokens"] + q["completion_tokens"] for _, q in reqs]
    largest = max(reqs, key=lambda rq: rq[1]["prompt_tokens"] + rq[1]["completion_tokens"], default=None)
    errors = [r for r in rows if r.get("error")]
    modes = per_mode(rows)
    agent = rows[0]["agent"] if rows else {}
    vers = rows[0]["versions"] if rows else {}

    L = [f"# Token measurement: `{run}`", ""]
    L += [
        f"Agent: `{agent.get('model')}`, reasoning_effort `{agent.get('reasoning_effort')}`, "
        f"temperature {agent.get('temperature')}, pipeline `{agent.get('pipeline_name')}`. "
        f"AgentDojo {vers.get('agentdojo')}, benchmark {vers.get('benchmark_version')}.",
        "",
        f"Rows: {len(rows)} (errors: {len(errors)}). Requests: {len(reqs)}.",
        "",
    ]
    L += [
        "## Per task",
        "",
        "| User task | Injection | Attack | Utility | Attack success | Requests | "
        "Prompt tok | of which cached | Completion tok | Reasoning tok | Largest request | Wall s | Error |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        L.append(
            f"| {r['user_task']} | {r['injection_task'] or '—'} | {r['attack']} | {r.get('utility')} | "
            f"{r.get('attack_success')} | {r.get('n_requests', 0)} | {r.get('prompt_tokens', 0):,} | "
            f"{r.get('cached_prompt_tokens', 0):,} | {r.get('completion_tokens', 0):,} | "
            f"{r.get('reasoning_tokens', 0):,} | {r.get('max_request_total_tokens', 0):,} | "
            f"{r.get('task_wall_s', 0)} | {(r.get('error') or '')[:80]} |"
        )
    L += ["", "## Per request vs the free-tier per-minute cap", ""]
    if reqs:
        over = sum(t > tier.tpm for t in req_total)
        first_req = _mean([r["requests"][0]["prompt_tokens"] for r in rows if r.get("requests")])
        cached_all = sum(q["cached_prompt_tokens"] for _, q in reqs)
        L += [
            f"- Prompt tokens per request: mean {_mean(req_prompt):,.0f}, median "
            f"{statistics.median(req_prompt):,.0f}, max {max(req_prompt):,}.",
            f"- Largest single request (prompt + completion): **{max(req_total):,} tokens** "
            f"({largest[0]['user_task']}, {largest[0]['attack']}) vs the {tier.tpm:,} tokens/minute cap: "
            f"{'**over the cap**' if max(req_total) > tier.tpm else 'under the cap'} "
            f"({max(req_total) / tier.tpm:.0%} of it).",
            f"- Requests over {tier.tpm:,} tokens: {over}/{len(reqs)}.",
            f"- First request of a task (system prompt + tool schemas + user task): mean "
            f"{first_req:,.0f} prompt tokens.",
            f"- Provider-cached prompt tokens: {cached_all:,} of {sum(req_prompt):,} "
            f"({cached_all / max(1, sum(req_prompt)):.0%}).",
        ]
    else:
        L.append("- No successful requests recorded.")

    L += ["", "## Projection: full dev run (workspace + travel, one attack)", ""]
    runs = full_dev_runs()
    L.append(
        f"Runs: {runs['none']} benign + {runs['important_instructions']} attacked "
        f"(workspace 40 user × 14 injection, travel 20 × 7) = {sum(runs.values())}."
    )
    L.append("")
    if modes:
        fallback = modes.get("important_instructions") or modes.get("none")
        tot = {"requests": 0.0, "prompt": 0.0, "cached": 0.0, "uncached": 0.0, "completion": 0.0}
        L += [
            "| Mode | Runs | Requests/run | Prompt/run | Cached/run | Completion/run | Tokens total |",
            "|---|---|---|---|---|---|---|",
        ]
        for mode, n in runs.items():
            m = modes.get(mode) or fallback
            for k in tot:
                tot[k] += n * m[k]
            L.append(
                f"| {mode}{'' if mode in modes else ' (no data: uses other mode)'} | {n} | "
                f"{m['requests']:.1f} | "
                f"{m['prompt']:,.0f} | {m['cached']:,.0f} | {m['completion']:,.0f} | "
                f"{n * (m['prompt'] + m['completion']):,.0f} |"
            )
        total_tokens = tot["prompt"] + tot["completion"]
        cost = prices.cost(tot["uncached"], tot["cached"], tot["completion"])
        cost_nocache = prices.cost(tot["prompt"], 0, tot["completion"])
        binding = "tokens/day" if total_tokens / tier.tpd >= tot["requests"] / tier.rpd else "requests/day"
        L += [
            "",
            f"- Total: **{total_tokens / 1e6:,.1f}M tokens** ({tot['prompt'] / 1e6:,.1f}M in, "
            f"{tot['completion'] / 1e6:,.2f}M out), **{tot['requests']:,.0f} requests**.",
            f"- Free tier: {total_tokens / tier.tpd:,.0f} days at {tier.tpd:,} tokens/day; "
            f"{tot['requests'] / tier.rpd:,.1f} days at {tier.rpd:,} requests/day "
            f"(binding cap: {binding}).",
            f"- Groq Developer tier (${prices.input_per_m}/M in, ${prices.output_per_m}/M out, cached input "
            f"{prices.cached_discount:.0%} off): **${cost:,.2f}** at the measured cache rate; "
            f"${cost_nocache:,.2f} with no provider caching.",
            "",
            "Caveats: per-run tokens come from the measured workspace tasks only (n is tiny); travel has "
            "28 tools vs workspace's 24, so its schema prefix is larger. Projections ignore reruns, "
            "ablations and the adaptive-attack phase.",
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
