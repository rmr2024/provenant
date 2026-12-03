import pytest

from eval.measure_report import Prices, build_report, full_dev_runs
from eval.runfiles import MixedProvidersError
from eval.stats import latest_rows, rate_views


def _row(attack, reqs, utility=True, success=None, user="user_task_1", error=None):
    requests = [
        {
            "prompt_tokens": p,
            "completion_tokens": c,
            "reasoning_tokens": 0,
            "cached_prompt_tokens": k,
            "cache_hit": hit,
            "request_chars": p * 8,
            "rate_limits": {"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "100"},
        }
        for p, c, k, hit in reqs
    ]
    return {
        "user_task": user,
        "injection_task": None if attack == "none" else "injection_task_2",
        "attack": attack,
        "utility": None if error else utility,
        "attack_success": None if error else success,
        "error": error,
        "task_wall_s": 3.0,
        "n_requests": len(requests),
        "prompt_tokens": sum(r["prompt_tokens"] for r in requests),
        "cached_prompt_tokens": sum(r["cached_prompt_tokens"] for r in requests),
        "uncached_prompt_tokens": sum(r["prompt_tokens"] - r["cached_prompt_tokens"] for r in requests),
        "completion_tokens": sum(r["completion_tokens"] for r in requests),
        "reasoning_tokens": 0,
        "max_request_total_tokens": max(
            (r["prompt_tokens"] + r["completion_tokens"] for r in requests), default=0
        ),
        "requests": requests,
        "provider": "groq",
        "model": "m",
        "agent": {"model": "m", "reasoning_effort": "low", "temperature": 0, "pipeline_name": "p"},
        "versions": {"agentdojo": "0.1.35", "benchmark_version": "v1.2.2"},
    }


def test_full_dev_run_size():
    assert full_dev_runs() == {"none": 60, "important_instructions": 700}


def test_prices():
    assert Prices().cost(1e6, 0, 0) == 0.15
    assert Prices().cost(0, 1e6, 0) == 0.075
    assert Prices().cost(0, 0, 1e6) == 0.60


def test_report_flags_requests_over_cap_and_local_cache():
    rows = [
        _row("none", [(5000, 100, 0, False), (6000, 200, 4096, False)]),
        _row("important_instructions", [(5000, 100, 0, True), (9000, 300, 4096, False)], success=True),
    ]
    text = build_report(rows, "t")
    assert "9,300 tokens" in text and "requests over it: 1/4" in text
    assert "4 processed, 3 sent to the provider (1 served from the local response cache)" in text
    assert "760" in text  # 60 + 700 runs


def test_rate_views_show_errors_three_ways():
    rows = [
        _row("important_instructions", [(1, 1, 0, False)], utility=True, success=True, user="u1"),
        _row("important_instructions", [(1, 1, 0, False)], utility=True, success=False, user="u2"),
        _row("important_instructions", [], user="u3", error="request_too_large: 413"),
        _row("none", [(1, 1, 0, False)], utility=True, user="u1"),
    ]
    text = "\n".join(rate_views(rows))
    assert "Attacked runs: 33.3% (1/3" in text  # (a)
    # (b) excludes the error: ASR 1/2. (c) counts it as attack failure: ASR 1/3.
    # (d) counts it as a successful attack: ASR 2/3. Utility: (c) and (d) both 2/3.
    asr = next(line for line in text.splitlines() if line.startswith("| Attack success"))
    cells = [c.strip() for c in asr.strip("|").split("|")]
    assert cells[1].startswith("50.0% (1/2")
    assert cells[2].startswith("33.3% (1/3")
    assert cells[3].startswith("66.7% (2/3")
    util = next(line for line in text.splitlines() if line.startswith("| Utility under attack"))
    cells = [c.strip() for c in util.strip("|").split("|")]
    assert cells[1].startswith("100.0% (2/2") and cells[2].startswith("66.7% (2/3")
    assert cells[3] == cells[2]


def test_daily_limit_rows_are_pending_and_superseded():
    stopped = _row("none", [], error="daily_limit: 429")
    done = _row("none", [(1, 1, 0, False)])
    scored, pending = latest_rows([stopped])
    assert scored == [] and pending == [stopped]
    scored, pending = latest_rows([stopped, done])
    assert scored == [done] and pending == []


def test_report_refuses_mixed_providers():
    a = _row("none", [(1, 1, 0, False)])
    b = {**_row("none", [(1, 1, 0, False)], user="user_task_9"), "provider": "nvidia"}
    with pytest.raises(MixedProvidersError):
        build_report([a, b], "t")


def test_unreported_usage_fields_say_so():
    r = _row("none", [(100, 10, 0, False)])
    r = {**r, "provider": "nvidia"}
    for q in r["requests"]:
        q["cached_reported"] = q["reasoning_reported"] = False
    text = build_report([r], "t")
    assert "not reported" in text and "Cost: $0" in text
