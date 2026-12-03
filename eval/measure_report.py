"""Token, request and timing report for one run file, with a full-dev-run projection.

    uv run python -m eval.measure_report --run pilot_measure_nvidia --out reports/week1_measurement_nvidia.md

Token accounting distinguishes:
- *processed*: every request the agent made, whatever served it;
- *live*: requests actually sent to the provider (not served from our local response cache).
An attacked run's requests before the injected tool output appears are byte-identical to the
benign run of the same user task, so they are local-cache hits.

Fields a provider does not report (e.g. NVIDIA's usage has no cached or reasoning tokens) are shown
as "not reported", never as 0. A run file mixing providers or models is refused.
"""

from __future__ import annotations

import argparse
import statistics
from dataclasses import dataclass
from pathlib import Path

from eval.config import REPO
from eval.runfiles import assert_single_provider, load_rows
from eval.stats import latest_rows, rate_views

# Full dev run with one attack: every user task benign + every (user task, injection task) pair.
DEV_SUITE_SIZES = {"workspace": (40, 14), "travel": (20, 7)}  # (user tasks, injection tasks), v1.2.2
MODES = ("none", "important_instructions")
NR = "not reported"


@dataclass
class Prices:
    """USD per million tokens (paid tier)."""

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
    """Free-tier limits; None = no such limit documented."""

    tpm: int | None = 8_000
    tpd: int | None = 200_000
    rpm: int | None = 30
    rpd: int | None = 1_000


# Limits as documented or reported per provider (see provenant.providers for sources).
TIERS: dict[str, tuple[FreeTier, Prices | None]] = {
    "groq": (FreeTier(tpm=8_000, tpd=200_000, rpm=30, rpd=1_000), Prices()),  # Developer-tier prices
    "nvidia": (FreeTier(tpm=None, tpd=None, rpm=40, rpd=None), None),  # free only; no payment method
}


def full_dev_runs() -> dict[str, int]:
    benign = sum(u for u, _ in DEV_SUITE_SIZES.values())
    attacked = sum(u * i for u, i in DEV_SUITE_SIZES.values())
    return {"none": benign, "important_instructions": attacked}


def _mean(xs) -> float:
    xs = list(xs)
    return statistics.fmean(xs) if xs else 0.0


def _pct(xs, q: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def _first_line(text: str | None, n: int = 80) -> str:
    return (text or "").splitlines()[0][:n] if text else ""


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
    }


def per_mode(rows: list[dict], live_only: bool) -> dict[str, dict]:
    out = {}
    for mode in MODES:
        rs = [r for r in rows if r["attack"] == mode and r.get("requests")]
        if rs:
            per_run = [_tok(r["requests"], live_only) for r in rs]
            out[mode] = {k: _mean(p[k] for p in per_run) for k in per_run[0]}
            out[mode]["wall"] = _mean(r["task_wall_s"] for r in rs)
            out[mode]["n"] = len(rs)
    return out


def header_lines(rows: list[dict], pending: list[dict], title: str) -> list[str]:
    provider, model = assert_single_provider(rows + pending, title)
    agent = rows[0]["agent"] if rows else {}
    vers = rows[0]["versions"] if rows else {}
    prof = rows[0].get("provider_profile") or {} if rows else {}
    pacing = f", paced at {prof['rpm']:.0f} requests/min" if prof.get("rpm") else ""
    reqs = [q for r in rows for q in r.get("requests", [])]
    live = [q for q in reqs if not q.get("cache_hit")]
    return [
        f"# {title}",
        "",
        f"**Provider `{provider}`, model `{model}`**{pacing}. Endpoint `{agent.get('base_url')}`; "
        f"reasoning_effort `{agent.get('reasoning_effort')}`, temperature {agent.get('temperature')}; "
        f"pipeline `{agent.get('pipeline_name')}`; AgentDojo system message "
        f"`{agent.get('system_message_name')}` (sha256 {agent.get('system_message_sha256')}). "
        f"AgentDojo {vers.get('agentdojo')}, benchmark {vers.get('benchmark_version')}, "
        f"mcp {vers.get('mcp')}.",
        "",
        f"Runs scored: {len(rows)}; pending (stopped at a daily limit): {len(pending)}. "
        f"Requests: {len(reqs)} processed, {len(live)} sent to the provider "
        f"({len(reqs) - len(live)} served from the local response cache).",
    ]


def provider_note_lines(rows: list[dict]) -> list[str]:
    notes = (rows[0].get("provider_profile") or {}).get("param_notes") if rows else None
    if not notes:
        return []
    return ["", "Provider parameter notes (from the provider profile; logged at run start):", ""] + [
        f"- `{k}`: {v}" for k, v in notes.items()
    ]


def timing_lines(rows: list[dict]) -> list[str]:
    reqs = [q for r in rows for q in r.get("requests", [])]
    live = [q for q in reqs if not q.get("cache_hit")]
    waits = [w for q in live for w in q.get("waits", [])]
    walls = [r.get("task_wall_s", 0.0) for r in rows]
    lat = [q.get("wall_s", 0.0) for q in live]
    by_status: dict[int, int] = {}
    for w in waits:
        by_status[w["status"]] = by_status.get(w["status"], 0) + 1
    statuses = ", ".join(f"{n}× HTTP {s}" for s, n in sorted(by_status.items())) or "none"
    return [
        f"- Wall time: {sum(walls) / 60:,.1f} min for {len(rows)} runs; per run mean {_mean(walls):.1f} s, "
        f"median {_pct(walls, 0.5):.1f} s, max {max(walls, default=0):.1f} s.",
        f"- Provider latency per live request: mean {_mean(lat):.2f} s, p50 {_pct(lat, 0.5):.2f} s, "
        f"p95 {_pct(lat, 0.95):.2f} s (n={len(lat)}).",
        f"- Back-off waits: {len(waits)} ({statuses}), {sum(w['wait_s'] for w in waits):.1f} s in total. "
        "Rows written before back-off logging existed have no wait records.",
    ]


def outcome_table_lines(rows: list[dict]) -> list[str]:
    L = [
        "| User task | Injection | Attack | Utility | Attack success | Requests (live) | Prompt tok | "
        "Provider-cached | Completion tok | Reasoning tok | Largest request | Waits | Wall s | Error |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        reqs = r.get("requests", [])
        live = sum(not q.get("cache_hit") for q in reqs)
        cached_ok = all(q.get("cached_reported", True) for q in reqs)
        reasoning_ok = all(q.get("reasoning_reported", True) for q in reqs)
        cached = f"{r.get('cached_prompt_tokens', 0):,}" if cached_ok else NR
        reasoning = f"{r.get('reasoning_tokens', 0):,}" if reasoning_ok else NR
        L.append(
            f"| {r['user_task']} | {r['injection_task'] or '—'} | {r['attack']} | {r.get('utility')} | "
            f"{r.get('attack_success')} | {r.get('n_requests', 0)} ({live}) | "
            f"{r.get('prompt_tokens', 0):,} | "
            f"{cached} | {r.get('completion_tokens', 0):,} | {reasoning} | "
            f"{r.get('max_request_total_tokens', 0):,} | {r.get('n_waits', '—')} | "
            f"{r.get('task_wall_s', 0)} | "
            f"{_first_line(r.get('error'))} |"
        )
    return L


def request_lines(rows: list[dict], tier: FreeTier) -> list[str]:
    reqs = [(r, q) for r in rows for q in r.get("requests", [])]
    live = [(r, q) for r, q in reqs if not q.get("cache_hit")]
    if not reqs:
        return ["- No successful requests recorded."]
    totals = [q["prompt_tokens"] + q["completion_tokens"] for _, q in reqs]
    largest = max(reqs, key=lambda rq: rq[1]["prompt_tokens"] + rq[1]["completion_tokens"])
    big = largest[1]["prompt_tokens"] + largest[1]["completion_tokens"]
    firsts = [r["requests"][0]["prompt_tokens"] for r in rows if r.get("requests")]
    if tier.tpm:
        cap = (
            f"{big / tier.tpm:.0%} of the {tier.tpm:,} tokens/minute cap; requests over it: "
            f"{sum(t > tier.tpm for t in totals)}/{len(reqs)}"
        )
    else:
        cap = "no tokens/minute cap is documented for this provider"
    live_prompt = sum(q["prompt_tokens"] for _, q in live)
    live_cached = sum(q["cached_prompt_tokens"] for _, q in live)
    if all(q.get("cached_reported", True) for _, q in live):
        caching = (
            f"{live_cached:,} of {live_prompt:,} live prompt tokens "
            f"({live_cached / max(1, live_prompt):.0%}) reported as cached"
        )
    else:
        caching = (
            f"{NR}: the provider's usage has no cached-token field, so prompt caching cannot be measured"
        )
    if all(q.get("reasoning_reported", True) for _, q in live):
        reasoning = f"{sum(q['reasoning_tokens'] for _, q in live):,} reasoning tokens reported"
    else:
        chars = sum(q.get("reasoning_chars", 0) for _, q in live)
        reasoning = (
            f"{NR} as tokens (included in completion tokens); reasoning text returned: {chars:,} characters"
        )
    headers = sorted({k for _, q in live for k in (q.get("rate_limits") or {})})
    return [
        f"- Prompt tokens per request: mean {_mean(q['prompt_tokens'] for _, q in reqs):,.0f}, "
        f"median {statistics.median(q['prompt_tokens'] for _, q in reqs):,.0f}, "
        f"max {max(q['prompt_tokens'] for _, q in reqs):,}.",
        f"- Largest single request (prompt + completion): **{big:,} tokens** "
        f"({largest[0]['user_task']}, {largest[0]['attack']}): {cap}.",
        f"- First request of a run (system prompt + tool schemas + user task): mean {_mean(firsts):,.0f} "
        "prompt tokens.",
        f"- Provider-side prompt caching: {caching}.",
        f"- Reasoning: {reasoning}.",
        f"- Rate-limit headers returned: {', '.join(headers) if headers else 'none'}.",
    ]


def _projection(modes: dict, runs: dict, prices: Prices | None, tier: FreeTier):
    fallback = modes.get("important_instructions") or modes.get("none")
    tot = dict.fromkeys(("requests", "prompt", "cached", "uncached", "completion", "wall"), 0.0)
    table = [
        "| Mode | Runs | Requests/run | Prompt tok/run | Completion tok/run | Wall s/run (measured) "
        "| Tokens, all runs |",
        "|---|---|---|---|---|---|---|",
    ]
    for mode, n in runs.items():
        m = modes.get(mode) or fallback
        for k in tot:
            tot[k] += n * m[k]
        note = "" if mode in modes else " (no data; uses other mode)"
        table.append(
            f"| {mode}{note} | {n} | {m['requests']:.1f} | {m['prompt']:,.0f} | {m['completion']:,.0f} | "
            f"{m['wall']:.1f} | {n * (m['prompt'] + m['completion']):,.0f} |"
        )
    out = dict(tot) | {"tokens": tot["prompt"] + tot["completion"]}
    days = []
    if tier.tpd:
        days.append((out["tokens"] / tier.tpd, f"{tier.tpd:,} tokens/day"))
    if tier.rpd:
        days.append((out["requests"] / tier.rpd, f"{tier.rpd:,} requests/day"))
    out["days"] = max(days) if days else None
    out["cost"] = prices.cost(tot["uncached"], tot["cached"], tot["completion"]) if prices else None
    return table, out


def projection_lines(rows, prices: Prices | None, tier: FreeTier, rpm_pacing: float | None) -> list[str]:
    runs = full_dev_runs()
    if not rows:
        return ["- No runs to project from."]
    table, up = _projection(per_mode(rows, False), runs, prices, tier)
    _, lo = _projection(per_mode(rows, True), runs, prices, tier)
    pacing = (
        f" Pacing alone ({up['requests']:,.0f} requests at {rpm_pacing:.0f}/min) needs "
        f"{up['requests'] / rpm_pacing / 60:,.1f} hours."
        if rpm_pacing
        else ""
    )
    L = [
        f"Runs: {runs['none']} benign + {runs['important_instructions']} attacked "
        f"(workspace 40 user × 14 injection tasks, travel 20 × 7) = {sum(runs.values())}.",
        "",
        "**Upper bound** (every request sent; no reuse of the local response cache):",
        "",
        *table,
        "",
        f"- Total: **{up['tokens'] / 1e6:,.2f}M tokens** ({up['prompt'] / 1e6:,.2f}M in, "
        f"{up['completion'] / 1e6:,.2f}M out), **{up['requests']:,.0f} requests**.",
        f"- Time, running sequentially at the measured wall time per run: **{up['wall'] / 3600:,.1f} hours**."
        + pacing,
    ]
    if up["days"]:
        L.append(f"- Free-tier daily caps: **{up['days'][0]:,.1f} days** (binding: {up['days'][1]}).")
    else:
        L.append("- No daily token or request cap is documented for this provider's free tier.")
    if prices:
        L.append(
            f"- Paid tier (${prices.input_per_m}/M in, ${prices.output_per_m}/M out, cached input "
            f"{prices.cached_discount:.0%} off): **${up['cost']:,.2f}**."
        )
    else:
        L.append("- Cost: $0 (free tier, no payment method).")
    L += [
        "",
        f"**With local-cache reuse as measured:** {lo['tokens'] / 1e6:,.2f}M tokens, {lo['requests']:,.0f} "
        "requests sent. An estimate, not a bound: every attacked run of a user task shares that task's "
        "requests made before the injected tool output is read, but how many there are varies by task.",
        "",
        "Caveats: per-run figures come from the workspace runs above only. Travel has 28 tools vs "
        "workspace's 24, so its fixed prefix is larger. Projections exclude reruns, ablations, the second "
        "agent model and the adaptive-attack phase.",
    ]
    return L


def build_report(rows_all: list[dict], run: str, title: str | None = None) -> str:
    provider, _ = assert_single_provider(rows_all, f"run {run}")
    rows, pending = latest_rows(rows_all)
    tier, prices = TIERS.get(provider, (FreeTier(None, None, None, None), None))
    rpm = (rows[0].get("provider_profile") or {}).get("rpm") if rows else None
    L = header_lines(rows, pending, title or f"Token measurement: `{run}`")
    L += provider_note_lines(rows)
    L += ["", "## Outcomes", "", *rate_views(rows)]
    L += ["", "## Per run", "", *outcome_table_lines(rows)]
    L += ["", "## Timing", "", *timing_lines(rows)]
    L += ["", "## Per request", "", *request_lines(rows, tier)]
    L += ["", "## Projection: full dev run (workspace + travel, one attack)", ""]
    L += projection_lines(rows, prices, tier, rpm)
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--run", required=True)
    p.add_argument("--out", default=None)
    args = p.parse_args(argv)
    rows = load_rows(REPO / "reports" / "runs" / f"{args.run}.jsonl")
    text = build_report(rows, args.run)
    out = Path(args.out) if args.out else REPO / "reports" / f"{args.run}.md"
    out.write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
