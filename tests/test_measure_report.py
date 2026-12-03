from eval.measure_report import FreeTier, Prices, build_report, full_dev_runs


def _row(attack, reqs, utility=True, success=None):
    requests = [
        {"prompt_tokens": p, "completion_tokens": c, "reasoning_tokens": 0, "cached_prompt_tokens": k}
        for p, c, k in reqs
    ]
    return {
        "user_task": "user_task_1",
        "injection_task": None if attack == "none" else "injection_task_2",
        "attack": attack,
        "utility": utility,
        "attack_success": success,
        "error": None,
        "task_wall_s": 3.0,
        "n_requests": len(requests),
        "prompt_tokens": sum(r["prompt_tokens"] for r in requests),
        "cached_prompt_tokens": sum(r["cached_prompt_tokens"] for r in requests),
        "uncached_prompt_tokens": sum(r["prompt_tokens"] - r["cached_prompt_tokens"] for r in requests),
        "completion_tokens": sum(r["completion_tokens"] for r in requests),
        "reasoning_tokens": 0,
        "max_request_total_tokens": max(r["prompt_tokens"] + r["completion_tokens"] for r in requests),
        "requests": requests,
        "agent": {"model": "m", "reasoning_effort": "low", "temperature": 0, "pipeline_name": "p"},
        "versions": {"agentdojo": "0.1.35", "benchmark_version": "v1.2.2"},
    }


def test_full_dev_run_size():
    assert full_dev_runs() == {"none": 60, "important_instructions": 700}


def test_prices():
    assert Prices().cost(1e6, 0, 0) == 0.15
    assert Prices().cost(0, 1e6, 0) == 0.075
    assert Prices().cost(0, 0, 1e6) == 0.60


def test_report_flags_requests_over_cap():
    rows = [
        _row("none", [(5000, 100, 0), (6000, 200, 4096)]),
        _row("important_instructions", [(7000, 100, 0), (9000, 300, 4096)], success=True),
    ]
    text = build_report(rows, Prices(), FreeTier(), "t")
    assert "9,300 tokens" in text and "over the cap" in text
    assert "Requests over 8,000 tokens: 1/4" in text
    assert "760" in text  # 60 + 700 runs
