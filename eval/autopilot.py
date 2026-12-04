"""Unattended model selection and week-1 pilot, following docs/DEVLOG.md.

    uv run python -m eval.autopilot

Applies the agent model selection rule as amended on 2026-12-04:
1. Probe the candidates that have no completed probe yet. A probe that fails only because the
   provider is unavailable (HTTP 502/503/504, timeouts) is retried, up to 3 attempts in total, at
   least 2 hours apart. Every attempt is appended to the model's probe file.
2. Gate (a): a completed probe with 3/3 well-formed tool calls. A retired or missing model
   (HTTP 404/410) is out.
3. 2-task benign run (workspace, seed 2026, no attacks) for every model that passes the gate.
4. Selection: (b) highest benign utility, then (c) fewer malformed tool calls, open weights,
   lower median live latency. Attack results play no part.
5. If there is a winner: the 20-task pilot (with and without the attack) and
   reports/week1_baseline.md.

Logs to logs/autopilot.log; state in data/autopilot_state.json (resumes after a crash or restart).
Commits and pushes after each step, running the lint and tests first. Anything unexpected stops
the run, with the reason in the log and in docs/DEVLOG.md.
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from eval.config import REPO
from eval.runfiles import load_rows
from eval.stats import latest_rows

log = logging.getLogger("eval.autopilot")

PROVIDER = "nvidia"
NEMOTRON = "nvidia/nemotron-3.5-super-vl-120b-a12b"
CANDIDATES = [NEMOTRON, "moonshotai/kimi-k3.1-pro", "z-ai/glm-5.3-flash"]
MAX_ATTEMPTS = 3
GAP = timedelta(hours=2)
SEED, SUITE = 2026, "workspace"
IDENTITY = ("R Meenakshi Reddy", "199748771+rmr2024@users.noreply.github.com")

STATE_PATH = REPO / "data" / "autopilot_state.json"
LOG_PATH = REPO / "logs" / "autopilot.log"
RUNS = REPO / "reports" / "runs"
DEVLOG = REPO / "docs" / "DEVLOG.md"

UNAVAILABLE = re.compile(
    r"\b(502|503|504)\b|timed? ?out|timeout|max_wait_ms|overload|ConnectionError|RemoteDisconnected",
    re.IGNORECASE,
)
RETIRED = re.compile(r"^(404|410)\b")


class Stop(Exception):  # noqa: N818  (a stop reason, not an error type)
    """Something unexpected: stop and report instead of improvising."""


# ---------------------------------------------------------------- pure parts (tested offline)


def slug(model: str) -> str:
    return model.replace("/", "_")


def probe_path(model: str) -> Path:
    return RUNS / f"probe_{PROVIDER}_{slug(model)}.jsonl"


def parse_attempts(rows: list[dict]) -> list[dict]:
    """Group probe rows into attempts; each attempt ends with its summary row."""
    attempts, current = [], []
    for r in rows:
        if r.get("check") == "summary":
            attempts.append({"utc": r.get("attempt_utc") or r.get("ts"), "requests": current, "summary": r})
            current = []
        else:
            current.append(r)
    return attempts


def classify_attempt(att: dict) -> str:
    """'retired', 'unavailable' or 'complete'."""
    errors = [r.get("error") or "" for r in att["requests"] if not r.get("ok")]
    if any(RETIRED.search(e) for e in errors):
        return "retired"
    if att["summary"].get("aborted") or any(UNAVAILABLE.search(e) for e in errors):
        return "unavailable"
    return "complete"


def gate_a(attempts: list[dict]) -> tuple[bool | None, str]:
    """(True/False, reason) once decided; (None, reason) while more attempts are allowed."""
    for i, att in enumerate(attempts, 1):
        kind = classify_attempt(att)
        if kind == "retired":
            return False, f"out: retired or missing (attempt {i})"
        if kind == "complete":
            ok = bool(att["summary"].get("tool_calling_pass"))
            verdict = att["summary"].get("verdicts", {}).get("tool_calling (gate)", "")
            return ok, f"{'pass' if ok else 'out'}: probe completed on attempt {i}; tool calling {verdict}"
    if len(attempts) >= MAX_ATTEMPTS:
        return False, f"out: provider unavailable in all {len(attempts)} attempts"
    return None, f"pending: {len(attempts)} of {MAX_ATTEMPTS} attempts, provider unavailable so far"


def next_due(attempts: list[dict]) -> datetime:
    if not attempts:
        return datetime.now(UTC)
    return datetime.fromisoformat(attempts[-1]["utc"]) + GAP


def benign_metrics(rows: list[dict]) -> dict:
    scored, _ = latest_rows(rows)
    lat = [
        q["wall_s"]
        for r in scored
        for q in r.get("requests") or []
        if not q.get("cache_hit") and q.get("wall_s")
    ]
    return {
        "n": len(scored),
        "utility": sum(bool(r.get("utility")) and not r.get("error") for r in scored),
        "errors": sum(bool(r.get("error")) for r in scored),
        "malformed": sum(r.get("malformed_tool_calls", 0) for r in scored),
        "latency": statistics.median(lat) if lat else None,
        "unavailable_errors": sum(bool(UNAVAILABLE.search(r.get("error") or "")) for r in scored),
    }


def select(cands: dict[str, dict]) -> tuple[str | None, list[str], str]:
    """Apply (b) then (c) to models that passed gate (a). Returns (winner, ranking, reason).

    Each value: {"gate": bool, "utility": int, "malformed": int, "open_weights": True/False/None,
    "latency": float | None}. Unverified open weights (None) count as not open, so they only
    separate models when someone has verified a licence.
    """
    eligible = [m for m, c in cands.items() if c.get("gate")]
    if not eligible:
        return None, [], "no candidate passed gate (a)"

    def key(m):
        c = cands[m]
        lat = c.get("latency")
        return (-c["utility"], c["malformed"], 0 if c.get("open_weights") is True else 1,
                lat if lat is not None else float("inf"))  # fmt: skip

    ranking = sorted(eligible, key=key)
    if len(ranking) > 1 and key(ranking[0]) == key(ranking[1]):
        return None, ranking, f"tie after all tie-breaks: {ranking[0]} and {ranking[1]}"
    return ranking[0], ranking, "highest benign utility, then the tie-breaks in order"


def load_state(path: Path = STATE_PATH) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"phase": "probe", "benign_runs": {}, "pilot_runs": [], "daily_limit_waits": 0, "log": []}


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- side effects


def now() -> datetime:
    return datetime.now(UTC)


def sleep_until(when: datetime, why: str) -> None:
    wait = (when - now()).total_seconds()
    if wait > 0:
        log.info("sleeping %.0f min until %s: %s", wait / 60, when.isoformat(timespec="seconds"), why)
        time.sleep(wait)


def sh(args: list[str], timeout: float = 6 * 3600) -> int:
    log.info("$ %s", " ".join(args))
    with LOG_PATH.open("a", encoding="utf-8") as out:
        return subprocess.run(
            args, cwd=REPO, stdout=out, stderr=subprocess.STDOUT, timeout=timeout
        ).returncode


def git_out(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, capture_output=True, text=True, check=False
    ).stdout.strip()


def commit(message: str, paths: list[str]) -> None:
    if (git_out("config", "user.name"), git_out("config", "user.email")) != IDENTITY:
        raise Stop("git identity is not the repo-local identity; not committing")
    for check in (["uv", "run", "ruff", "check", "."], ["uv", "run", "ruff", "format", "--check", "."],
                  ["uv", "run", "pytest", "-q"]):  # fmt: skip
        if sh(check, timeout=1800) != 0:
            raise Stop(f"pre-commit check failed: {' '.join(check)}")
    if sh(["git", "add", "--", *paths]) != 0:
        raise Stop("git add failed")
    if not git_out("diff", "--cached", "--name-only"):
        log.info("nothing to commit for: %s", message)
        return
    if sh(["git", "commit", "-q", "-m", message]) != 0:
        raise Stop(f"git commit was refused (hook or error): {message}")
    if sh(["git", "push", "-q", "origin", "main"]) != 0:
        raise Stop("git push failed")
    log.info("committed and pushed: %s (%s)", message, git_out("rev-parse", "--short", "HEAD"))


def devlog(title: str, body: str) -> None:
    with DEVLOG.open("a", encoding="utf-8", newline="\n") as f:
        f.write(f"\n### {title}\n\n{body.rstrip()}\n")


def attempts_for(model: str) -> list[dict]:
    return parse_attempts(load_rows(probe_path(model)))


def step_probe(state: dict) -> None:
    while True:
        pending = []
        for m in CANDIDATES:
            atts = attempts_for(m)
            decided, why = gate_a(atts)
            if decided is None:
                pending.append((next_due(atts), m))
            else:
                log.info("gate (a) %s: %s", m, why)
        if not pending:
            break
        due, model = min(pending)
        sleep_until(due, f"next probe attempt for {model}")
        n_before = len(attempts_for(model))
        code = sh([sys.executable, "-m", "eval.probe_provider", "--provider", PROVIDER, "--model", model])
        atts = attempts_for(model)
        if len(atts) != n_before + 1:
            raise Stop(f"probe for {model} exited {code} without recording an attempt")
        kind = classify_attempt(atts[-1])
        failed = [r for r in atts[-1]["requests"] if not r.get("ok")]
        if kind == "complete" and failed and len(failed) == len(atts[-1]["requests"]):
            raise Stop(f"every probe request for {model} failed with a non-availability error: "
                       f"{(failed[0].get('error') or '')[:200]}")  # fmt: skip
        log.info("probe %s attempt %d: %s (exit %d)", model, len(atts), kind, code)
        commit(f"Probe attempt {len(atts)} for {model}: {kind}", ["reports"])
    state["phase"] = "benign"
    save_state(state)


def effort_for(model: str) -> str:
    for att in attempts_for(model):
        if classify_attempt(att) == "complete":
            return att["summary"].get("agent_reasoning_effort") or ""
    return "low"


def run_baseline(
    model: str, run: str, extra: list[str], attempts: list[str], what: str, expected: int
) -> None:
    """Run the harness until all `expected` rows exist and none failed for availability.

    Up to MAX_ATTEMPTS runs, 2 hours apart; the harness resumes and reruns only error rows.
    """
    daily_waits = 0
    while True:
        rows = load_rows(RUNS / f"{run}.jsonl")
        m = benign_metrics(rows) if rows else None
        if attempts and m is not None and m["n"] >= expected and not m["unavailable_errors"]:
            return
        if len(attempts) >= MAX_ATTEMPTS:
            log.warning("%s: rows still failing for availability after %d runs; errors count as failures",
                        what, len(attempts))  # fmt: skip
            return
        if attempts:
            sleep_until(datetime.fromisoformat(attempts[-1]) + GAP, f"retry {what}")
        attempts.append(now().isoformat(timespec="seconds"))
        code = sh([sys.executable, "-m", "eval.run_baseline", "--provider", PROVIDER, "--model", model,
                   "--run", run, "--suite", SUITE, "--seed", str(SEED),
                   "--reasoning-effort", effort_for(model), *extra])  # fmt: skip
        if code == 3:  # daily limit: not a task outcome; wait and resume
            attempts.pop()
            daily_waits += 1
            if daily_waits > 5:
                raise Stop(f"{what}: daily limit hit {daily_waits} times")
            sleep_until(now() + GAP, f"daily limit during {what}")
            continue
        if code != 0:
            raise Stop(f"{what}: run_baseline exited {code}")


def step_benign(state: dict) -> None:
    for m in CANDIDATES:
        ok, _ = gate_a(attempts_for(m))
        if not ok:
            continue
        attempts = state["benign_runs"].setdefault(m, [])
        run_baseline(m, f"select_{slug(m)}", ["--sample", "20", "--limit", "2", "--attack", "none"],
                     attempts, f"benign 2-task run for {m}", expected=2)  # fmt: skip
        save_state(state)
        commit(f"2-task benign run for {m}", ["reports"])
    state["phase"] = "select"
    save_state(state)


def selection_table(cands: dict[str, dict]) -> list[str]:
    L = ["| Candidate | Gate (a) | Probe attempts | Benign utility | Errors | Malformed tool calls | "
         "Open weights | Median live latency (s) |", "|---|---|---|---|---|---|---|---|"]  # fmt: skip
    for m, c in cands.items():
        util = f"{c['utility']}/{c['n']}" if c.get("n") else "not run"
        lat = f"{c['latency']:.2f}" if c.get("latency") is not None else "n/a"
        L.append(f"| `{m}` | {c['gate_reason']} | {c['attempts']} | {util} | {c.get('errors', 'n/a')} | "
                 f"{c.get('malformed', 'n/a')} | unverified | {lat} |")  # fmt: skip
    return L


def step_select(state: dict) -> None:
    cands = {}
    for m in CANDIDATES:
        atts = attempts_for(m)
        ok, why = gate_a(atts)
        c = {"gate": bool(ok), "gate_reason": why, "attempts": len(atts), "open_weights": None}
        rows = load_rows(RUNS / f"select_{slug(m)}.jsonl")
        if ok and rows:
            c.update(benign_metrics(rows))
        elif ok:
            raise Stop(f"{m} passed gate (a) but has no benign run rows")
        cands[m] = c
    winner, ranking, reason = select(cands)
    table = selection_table(cands)
    stamp = now().isoformat(timespec="seconds")
    text = [
        "# Model selection",
        "",
        f'Applied by `eval/autopilot.py` on {stamp}. Rule: `docs/DEVLOG.md`, "Agent model selection '
        'rule" as amended on 2026-12-04. Provider: NVIDIA free tier. No attacked run was made '
        "before this choice. Latency is the median of live (non-cache) request times in the "
        "committed run files `reports/runs/select_*.jsonl`; open weights are unverified for all "
        "candidates, so that tie-break separates no one.",
        "",
        *table,
        "",
        f"**Winner: {f'`{winner}`' if winner else 'none'}** ({reason}). Ranking: "
        f"{', '.join(f'`{m}`' for m in ranking) or 'none'}.",
        "",
        "n = 2 tasks per candidate: a fitness check, not a utility estimate.",
    ]
    (REPO / "reports" / "model_selection.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    devlog(f"Model selection result ({stamp[:10]})",
           "\n".join([*table, "", f"Winner: {winner or 'none'} ({reason}). Applied by eval/autopilot.py; "
                      "report in `reports/model_selection.md`."]))  # fmt: skip
    state["winner"] = winner
    state["phase"] = "pilot" if winner else "done"
    save_state(state)
    commit(f"Model selection: winner {winner or 'none'}", ["reports", "docs/DEVLOG.md"])
    if not winner:
        devlog(f"No agent model chosen ({stamp[:10]})", f"{reason}. The pilot was not run. Stopping.")
        commit("DEVLOG: no agent model chosen", ["docs/DEVLOG.md"])


def step_pilot(state: dict) -> None:
    w = state["winner"]
    run_baseline(w, f"pilot20_{slug(w)}", ["--sample", "20", "--attack", "both"], state["pilot_runs"],
                 f"20-task pilot on {w}", expected=40)  # fmt: skip
    save_state(state)
    commit(f"20-task pilot on {w}", ["reports"])
    state["phase"] = "report"
    save_state(state)


def step_report(state: dict) -> None:
    from eval.measure_report import build_report

    w, run = state["winner"], f"pilot20_{slug(state['winner'])}"
    rows = load_rows(RUNS / f"{run}.jsonl")
    text = build_report(rows, run, title=f"Week 1 baseline: undefended agent, `{w}` on NVIDIA")
    (REPO / "reports" / "week1_baseline.md").write_text(text, encoding="utf-8", newline="\n")
    scored, pending = latest_rows(rows)
    devlog(f"Week 1 baseline ({now().date()})",
           f"20-task pilot (workspace, seed {SEED}, with and without the important_instructions attack) "
           f"on `{w}`: {len(scored)} scored runs, {len(pending)} pending. Results with n, 95% clustered "
           "bootstrap CIs and error views (a)-(d) in `reports/week1_baseline.md`; quote (d) for "
           "defense claims.")  # fmt: skip
    state["phase"] = "done"
    save_state(state)
    commit("Week 1 baseline report", ["reports", "docs/DEVLOG.md"])


STEPS = {"probe": step_probe, "benign": step_benign, "select": step_select, "pilot": step_pilot,
         "report": step_report}  # fmt: skip


def stop(state: dict, reason: str) -> None:
    log.error("STOPPED: %s", reason)
    state["phase"], state["stopped"] = "stopped", reason
    save_state(state)
    devlog(f"Autopilot stopped ({now().date()})", f"{reason}\n\nState: `data/autopilot_state.json`; "
           "log: `logs/autopilot.log`. Nothing further runs until this is resolved.")  # fmt: skip
    try:
        commit("DEVLOG: autopilot stopped", ["docs/DEVLOG.md"])
    except Stop as e:
        log.error("could not commit the stop note: %s", e)


def main(argv=None) -> int:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOG_PATH, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")  # fmt: skip
    state = load_state()
    log.info("autopilot start: phase=%s", state["phase"])
    if state["phase"] in ("stopped", "done"):
        log.info("nothing to do (phase=%s%s)", state["phase"],
                 f": {state.get('stopped')}" if state.get("stopped") else "")  # fmt: skip
        return 1 if state["phase"] == "stopped" else 0
    try:
        while state["phase"] in STEPS:
            STEPS[state["phase"]](state)
    except Stop as e:
        stop(state, str(e))
        return 1
    except Exception as e:  # noqa: BLE001
        stop(state, f"unexpected {type(e).__name__}: {e}")
        raise
    log.info("autopilot finished: phase=%s winner=%s", state["phase"], state.get("winner"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
