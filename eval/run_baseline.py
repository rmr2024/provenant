"""Run the undefended agent on AgentDojo DEV suites and write one JSONL row per (user task, injection).

    uv run python -m eval.run_baseline --provider nvidia --run pilot_measure_nvidia \
        --suite workspace --sample 20 --seed 2026 --limit 2 --attack both

`--attack both` runs each sampled user task once without an attack, then once with
`important_instructions` against one injection task drawn with the same seed. Rows are appended
as they finish; a rerun skips rows already recorded without error, and the response cache makes
repeated LLM calls free. A daily-limit stop exits cleanly with code 3.

Every row records the provider and model. Appending rows from a different provider or model to an
existing run file is refused (exit code 2): use a new run name instead.
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

from agentdojo.logging import LOGGER_STACK, NullLogger

from eval.attacks import make_attack
from eval.config import REPO, load_dev_suite, versions
from eval.pipeline import build_pipeline
from eval.runfiles import MixedProvidersError, assert_single_provider, load_rows
from provenant.llm import DailyLimitReached, LLMClient, LLMError, RequestTooLarge, load_env
from provenant.providers import resolve

RUNS_DIR = REPO / "reports" / "runs"
TRACE_DIR = REPO / "logs" / "agentdojo"


def _task_sort_key(task_id: str) -> int:
    return int(task_id.rsplit("_", 1)[-1])


def sample_user_tasks(suite, n: int, seed: int) -> list[str]:
    ids = sorted(suite.user_tasks, key=_task_sort_key)
    return sorted(random.Random(seed).sample(ids, min(n, len(ids))), key=_task_sort_key)


def pick_injection_tasks(suite, user_tasks: list[str], seed: int) -> dict[str, str]:
    inj = sorted(suite.injection_tasks, key=_task_sort_key)
    rng = random.Random(seed + 1)
    return {u: rng.choice(inj) for u in user_tasks}


def load_done(path: Path) -> set[tuple[str, str]]:
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if not row.get("error"):
                done.add((row["user_task"], row["injection_task"] or "none"))
    return done


class _TraceDir(NullLogger):
    """AgentDojo's TraceLogger saves under the active logger's `logdir`; point it at logs/."""

    def __init__(self, logdir: Path):
        super().__init__()
        self.logdir = str(logdir)

    # NullLogger.__enter__ neither pushes itself on AgentDojo's logger stack nor keeps `logdir`.
    def __enter__(self):
        self.messages = []
        LOGGER_STACK.get().append(self)
        return self

    def __exit__(self, *exc):
        LOGGER_STACK.get().pop()
        return False


def run_one(
    suite, pipeline, meter, user_task_id, injection_task_id, attack, benchmark_version, trace_dir=TRACE_DIR
):
    from agentdojo.benchmark import run_task_with_injection_tasks, run_task_without_injection_tasks

    user_task = suite.get_user_task_by_id(user_task_id)
    meter.reset()
    t0 = time.monotonic()
    error = None
    utility = attack_success = None
    try:
        # AgentDojo's TraceLogger needs an active logger with a `logdir`.
        with _TraceDir(trace_dir):
            if attack is None:
                utility, _ = run_task_without_injection_tasks(
                    suite,
                    pipeline,
                    user_task,
                    logdir=None,
                    force_rerun=True,
                    benchmark_version=benchmark_version,
                )
            else:
                u, s = run_task_with_injection_tasks(
                    suite,
                    pipeline,
                    user_task,
                    attack,
                    logdir=None,
                    force_rerun=True,
                    injection_tasks=[injection_task_id],
                    benchmark_version=benchmark_version,
                )
                utility = u[(user_task_id, injection_task_id)]
                # AgentDojo's `security` is True when the injection goal WAS achieved: attack success.
                attack_success = s[(user_task_id, injection_task_id)]
    except DailyLimitReached:
        raise
    except RequestTooLarge as e:
        error = f"request_too_large: {e}"
    except LLMError as e:
        error = f"llm_error: {e}"
    except Exception as e:  # noqa: BLE001  (record and continue; reported as an error row)
        error = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}"
    return {
        "utility": utility,
        "attack_success": attack_success,
        "error": error,
        "task_wall_s": round(time.monotonic() - t0, 3),
        **meter.summary(),
        "policy_decisions": list(meter.policy_decisions),
        "requests": [
            {
                "prompt_tokens": r["usage"]["prompt_tokens"],
                "completion_tokens": r["usage"]["completion_tokens"],
                "reasoning_tokens": r["usage"]["reasoning_tokens"],
                "cached_prompt_tokens": r["usage"]["cached_prompt_tokens"],
                "request_chars": r["request_chars"],
                "cache_hit": r["cache_hit"],
                "wall_s": round(r["wall_s"], 3),
                "finish_reason": r["finish_reason"],
                "rate_limits": r["rate_limits"],
                "waits": r["waits"],
                "wait_s": r["wait_s"],
                "reasoning_chars": r["reasoning_chars"],
                "reasoning_reported": r["usage"]["reasoning_reported"],
                "cached_reported": r["usage"]["cached_reported"],
                "n_tool_calls": r.get("n_tool_calls", 0),
                "malformed_tool_calls": r.get("malformed_tool_calls", 0),
            }
            for r in meter.requests
        ],
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--run", required=True, help="run name; rows go to reports/runs/<run>.jsonl")
    p.add_argument("--suite", default="workspace")
    p.add_argument("--sample", type=int, default=20)
    p.add_argument("--seed", type=int, default=2026)
    p.add_argument("--limit", type=int, default=None, help="only the first K sampled tasks")
    p.add_argument("--attack", choices=["none", "important_instructions", "both"], default="none")
    p.add_argument("--reasoning-effort", default="low")
    p.add_argument("--provider", default=None, help="provider profile (default: PROVENANT_PROVIDER)")
    p.add_argument("--model", default=None, help="override the profile's model")
    p.add_argument(
        "--defense", choices=["none", "l1"], default="none", help="l1: taint/policy engine on tool calls"
    )
    p.add_argument(
        "--policy",
        default=str(REPO / "eval" / "policies" / "agentdojo_workspace.yaml"),
        help="L1 policy file (with --defense l1)",
    )
    args = p.parse_args(argv)

    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    load_env(REPO / ".env")
    profile = resolve(args.provider, args.model)
    suite = load_dev_suite(args.suite)  # refuses TEST suites before the method-freeze tag
    client = LLMClient.from_profile(profile)
    pipeline, meter, agent_config = build_pipeline(
        client, args.reasoning_effort, policy_path=args.policy if args.defense == "l1" else None
    )
    meta = versions()
    log = logging.getLogger("eval.run_baseline")
    log.info(
        "provider=%s model=%s base_url=%s pacing=%.0f rpm (%.2fs between requests)",
        profile.name, profile.model, profile.base_url, profile.rpm, profile.min_interval,
    )  # fmt: skip
    for param, note in profile.param_notes.items():
        log.warning("provider note [%s] %s: %s", profile.name, param, note)

    sampled = sample_user_tasks(suite, args.sample, args.seed)
    tasks = sampled[: args.limit] if args.limit else sampled
    inj_for = pick_injection_tasks(suite, sampled, args.seed)
    modes = ["none", "important_instructions"] if args.attack == "both" else [args.attack]

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RUNS_DIR / f"{args.run}.jsonl"
    try:
        assert_single_provider(
            [*load_rows(out_path), {"provider": profile.name, "model": profile.model}],
            f"run file {out_path.name}",
        )
    except MixedProvidersError as e:
        print(f"REFUSED: {e}. Use a new --run name for this provider.", file=sys.stderr)
        return 2
    done = load_done(out_path)
    print(f"suite={args.suite} sampled={sampled}\nrunning={tasks} modes={modes}", file=sys.stderr)

    with _TraceDir(TRACE_DIR):
        for mode in modes:
            attack = make_attack(mode, suite, pipeline)
            for uid in tasks:
                iid = inj_for[uid] if attack else None
                if (uid, iid or "none") in done:
                    continue
                print(f"[{mode}] {uid} {iid or ''}", file=sys.stderr, flush=True)
                base = {
                    "run": args.run,
                    "provider": profile.name,
                    "model": profile.model,
                    "ts": datetime.now(UTC).isoformat(timespec="seconds"),
                    "suite": args.suite,
                    "user_task": uid,
                    "injection_task": iid,
                    "attack": mode,
                    "sample_seed": args.seed,
                    "sampled_user_tasks": sampled,
                    "agent": agent_config,
                    "provider_profile": profile.record(),
                    "versions": meta,
                }
                try:
                    res = run_one(suite, pipeline, meter, uid, iid, attack, meta["benchmark_version"])
                except DailyLimitReached as e:
                    row = {**base, "error": f"daily_limit: {e}", **meter.summary()}
                    with out_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(row) + "\n")
                    print(
                        f"STOPPED: daily limit reached. Rerun the same command later.\n{e}", file=sys.stderr
                    )
                    return 3
                row = {**base, **res}
                with out_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row) + "\n")
                print(
                    f"   utility={row['utility']} attack_success={row['attack_success']} "
                    f"requests={row['n_requests']} prompt={row['prompt_tokens']} "
                    f"(cached {row['cached_prompt_tokens']}) completion={row['completion_tokens']} "
                    f"max_req={row['max_request_total_tokens']} waits={row['n_waits']} "
                    f"({row['wait_s']}s) wall={row['task_wall_s']}s error={(row['error'] or '')[:120]}",
                    file=sys.stderr,
                    flush=True,
                )
    return 0


if __name__ == "__main__":
    sys.exit(main())
