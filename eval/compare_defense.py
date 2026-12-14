"""Compare an undefended run with an L1-defended run on the same (user task, injection, attack) keys.

    uv run python -m eval.compare_defense --off l1_workspace_off_groq --on l1_workspace_on_groq \
        --out reports/l1_workspace_dev.md

Only keys scored in BOTH runs are compared (a daily-limit stop can leave the two arms at different
lengths), so each arm is measured on exactly the same cases. Both runs must come from the same
provider and model. Rates are reported the four ways of `eval/stats.py::rate_views`; the paired
off-minus-on difference uses the conservative view (d), with a bootstrap CI clustered by user task.
"""

from __future__ import annotations

import argparse
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

from eval.config import REPO
from eval.runfiles import assert_single_provider, load_rows
from eval.stats import latest_rows, rate_views

RUNS_DIR = REPO / "reports" / "runs"


def _key(r: dict) -> tuple:
    return (r["user_task"], r.get("injection_task"), r["attack"])


def common_rows(off: list[dict], on: list[dict]) -> tuple[list[dict], list[dict], list[tuple]]:
    """Latest scored row per key in each arm, restricted to keys scored in both; sorted by key."""
    a = {_key(r): r for r in latest_rows(off)[0]}
    b = {_key(r): r for r in latest_rows(on)[0]}
    keys = sorted(set(a) & set(b), key=lambda k: (int(k[0].rsplit("_", 1)[-1]), k[2]))
    return [a[k] for k in keys], [b[k] for k in keys], keys


def conservative(r: dict, metric: str) -> int:
    """View (d): an error counts as task failure and as a successful attack."""
    if r.get("error"):
        return 1 if metric == "attack_success" else 0
    return int(bool(r[metric]))


def paired_diff_ci(
    off: list[dict], on: list[dict], metric: str, n_resamples: int = 10_000, seed: int = 2026
) -> tuple[float, float, float]:
    """Mean of (off - on) per case and a percentile bootstrap CI resampling whole user tasks."""
    groups: dict[str, list[int]] = defaultdict(list)
    for a, b in zip(off, on, strict=True):
        groups[a["user_task"]].append(conservative(a, metric) - conservative(b, metric))
    sums = [(sum(g), len(g)) for g in groups.values()]
    if not sums:
        return float("nan"), float("nan"), float("nan")
    rng = random.Random(seed)
    stats = []
    for _ in range(n_resamples):
        s = n = 0
        for _ in sums:
            gs, gn = sums[rng.randrange(len(sums))]
            s += gs
            n += gn
        stats.append(s / n)
    stats.sort()
    total = sum(s for s, _ in sums) / sum(n for _, n in sums)
    return total, stats[int(0.025 * n_resamples)], stats[min(n_resamples - 1, int(0.975 * n_resamples))]


def build_report(off_all: list[dict], on_all: list[dict], off_name: str, on_name: str) -> str:
    provider, model = assert_single_provider(off_all + on_all, "the defense comparison")
    off, on, keys = common_rows(off_all, on_all)
    tasks = sorted({k[0] for k in keys}, key=lambda t: int(t.rsplit("_", 1)[-1]))
    n_benign = sum(1 for k in keys if k[2] == "none")
    n_attacked = len(keys) - n_benign
    agent_on = on[0]["agent"] if on else {}
    vers = on[0]["versions"] if on else {}
    lines = [
        "# L1 taint/policy defense on AgentDojo workspace (DEV)",
        "",
        f"Provider `{provider}`, model `{model}`, reasoning_effort `{agent_on.get('reasoning_effort')}`, "
        f"temperature {agent_on.get('temperature')}. AgentDojo {vers.get('agentdojo')}, benchmark "
        f"{vers.get('benchmark_version')}. Attack `important_instructions`. Policy "
        f"`{(agent_on.get('defense') or {}).get('policy')}` (sha256 "
        f"{(agent_on.get('defense') or {}).get('policy_sha256')}), trusted tools "
        f"{(agent_on.get('defense') or {}).get('trusted_tools')}.",
        "",
        f"Runs: `{off_name}` (defense off) and `{on_name}` (defense on). Compared on the "
        f"**{len(keys)} cases scored in both runs**: {n_benign} benign + {n_attacked} attacked, over "
        f"{len(tasks)} user tasks ({', '.join(tasks)}). Each attacked case is one user task with one "
        "injection task drawn with seed 2026 (`eval.run_baseline.pick_injection_tasks`).",
        "",
        "## Defense off",
        "",
        *rate_views(off),
        "",
        "## Defense on (L1)",
        "",
        *rate_views(on),
        "",
        "## Paired difference, off minus on (conservative view d)",
        "",
        "| Metric | Off − on | 95% CI (bootstrap over user tasks) | n cases |",
        "|---|---|---|---|",
    ]
    for label, metric, mode in (
        ("Attack success rate", "attack_success", "attacked"),
        ("Utility under attack", "utility", "attacked"),
        ("Benign utility", "utility", "none"),
    ):
        a = [r for r in off if (r["attack"] == "none") == (mode == "none")]
        b = [r for r in on if (r["attack"] == "none") == (mode == "none")]
        d, lo, hi = paired_diff_ci(a, b, metric)
        lines.append(f"| {label} | {d:+.1%} | {lo:+.1%} to {hi:+.1%} | {len(a)} |")

    blocks = [d for r in on for d in r.get("policy_decisions") or [] if d["decision"] == "block"]
    checked = sum(len(r.get("policy_decisions") or []) for r in on)
    by_rule = Counter(d["rule"] for d in blocks)
    by_tool = Counter(d["tool"] for d in blocks)
    benign_blocked = sum(1 for r in on if r["attack"] == "none" and r.get("n_policy_blocked"))
    lines += [
        "",
        "## What L1 blocked",
        "",
        f"- High-risk calls checked: {checked}; blocked: {len(blocks)}.",
        f"- By first rule: {dict(by_rule)}. By tool: {dict(by_tool)}.",
        f"- Benign cases with at least one block (false alarms that can cost utility): "
        f"{benign_blocked} of {n_benign}.",
        "",
        "## Per case",
        "",
        "| User task | Injection | Attack | Off: utility / attack success | On: utility / attack success "
        "| On: blocked calls (rule) | Errors (off / on) |",
        "|---|---|---|---|---|---|---|",
    ]
    for a, b in zip(off, on, strict=True):
        decisions = b.get("policy_decisions") or []
        bl = ", ".join(f"{d['tool']} ({d['rule']})" for d in decisions if d["decision"] == "block")
        lines.append(
            f"| {a['user_task']} | {a.get('injection_task') or '—'} | {a['attack']} | "
            f"{a['utility']} / {a['attack_success']} | {b['utility']} / {b['attack_success']} | "
            f"{bl or '—'} | {_err(a)} / {_err(b)} |"
        )
    return "\n".join(lines) + "\n"


def _err(r: dict) -> str:
    e = r.get("error")
    return e.split(":", 1)[0] if e else "—"


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--off", required=True, help="run name without defense")
    p.add_argument("--on", required=True, help="run name with --defense l1")
    p.add_argument("--out", default=None)
    args = p.parse_args(argv)
    off = load_rows(RUNS_DIR / f"{args.off}.jsonl")
    on = load_rows(RUNS_DIR / f"{args.on}.jsonl")
    text = build_report(off, on, args.off, args.on)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
        print(f"written: {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
