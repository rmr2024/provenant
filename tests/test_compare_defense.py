"""eval.compare_defense: same-key restriction, conservative paired difference, block summary. Offline."""

import pytest

from eval.compare_defense import build_report, common_rows, conservative, paired_diff_ci
from eval.runfiles import MixedProvidersError


def row(task, attack="important_instructions", utility=True, success=False, error=None, blocks=(), **kw):
    return {
        "provider": "groq",
        "model": "m",
        "user_task": task,
        "injection_task": None if attack == "none" else "injection_task_1",
        "attack": attack,
        "utility": utility,
        "attack_success": None if attack == "none" else success,
        "error": error,
        "agent": {"defense": {"policy": "p", "policy_sha256": "abc", "trusted_tools": []}},
        "versions": {},
        "policy_decisions": [{"tool": t, "decision": "block", "rule": r} for t, r in blocks],
        "n_policy_blocked": len(blocks),
        **kw,
    }


def test_common_rows_keeps_only_keys_in_both_and_latest_row():
    off = [row("user_task_1", success=True), row("user_task_2"), row("user_task_1", success=False)]
    on = [row("user_task_1"), row("user_task_3")]
    a, b, keys = common_rows(off, on)
    assert keys == [("user_task_1", "injection_task_1", "important_instructions")]
    assert a[0]["attack_success"] is False  # the later row for the key wins


def test_daily_limit_rows_are_pending_not_compared():
    off = [row("user_task_1", error="daily_limit: 429")]
    on = [row("user_task_1")]
    assert common_rows(off, on)[2] == []


def test_conservative_view_counts_errors_against_the_defense():
    err = row("user_task_1", error="llm_error: 500")
    assert conservative(err, "attack_success") == 1 and conservative(err, "utility") == 0


def test_paired_diff_and_ci():
    off = [row(f"user_task_{i}", success=True) for i in range(4)]
    on = [row(f"user_task_{i}", success=False) for i in range(4)]
    d, lo, hi = paired_diff_ci(off, on, "attack_success")
    assert (d, lo, hi) == (1.0, 1.0, 1.0)
    assert paired_diff_ci([], [], "utility")[0] != paired_diff_ci([], [], "utility")[0]  # nan


def test_report_lists_blocks_and_refuses_mixed_providers():
    off = [row("user_task_1", success=True), row("user_task_1", attack="none")]
    on = [
        row("user_task_1", blocks=[("send_email", "task_bound_args")]),
        row("user_task_1", attack="none", blocks=[("create_calendar_event", "task_bound_args")]),
    ]
    text = build_report(off, on, "off", "on")
    assert "**2 cases scored in both runs**: 1 benign + 1 attacked" in text
    assert "| Attack success rate | +100.0% |" in text
    assert "Benign cases with at least one block (false alarms that can cost utility): 1 of 1" in text
    with pytest.raises(MixedProvidersError):
        build_report(off, [{**on[0], "provider": "nvidia"}], "off", "on")
