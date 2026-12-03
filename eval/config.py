"""Pinned benchmark configuration and the dev/test guard.

banking and slack are TEST suites. They may not be loaded until the git tag `method-freeze` exists.
"""

from __future__ import annotations

import subprocess
from importlib.metadata import version
from pathlib import Path

BENCHMARK_VERSION = "v1.2.2"  # latest in agentdojo 0.1.35
DEV_SUITES = ("workspace", "travel")
TEST_SUITES = ("banking", "slack")
FREEZE_TAG = "method-freeze"
REPO = Path(__file__).resolve().parents[1]


class TestSuiteLocked(RuntimeError):
    pass


def method_frozen() -> bool:
    out = subprocess.run(
        ["git", "tag", "-l", FREEZE_TAG],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() == FREEZE_TAG


def assert_suite_allowed(name: str) -> None:
    if name in DEV_SUITES:
        return
    if name in TEST_SUITES:
        if not method_frozen():
            raise TestSuiteLocked(
                f"'{name}' is a TEST suite and the '{FREEZE_TAG}' tag does not exist. "
                "Tune and pilot on workspace/travel only (see README.md, Evaluation discipline)."
            )
        return
    raise ValueError(f"unknown suite {name!r}")


def load_dev_suite(name: str):
    assert_suite_allowed(name)
    from agentdojo.task_suite.load_suites import get_suite

    return get_suite(BENCHMARK_VERSION, name)


def versions() -> dict:
    return {
        "agentdojo": version("agentdojo"),
        "benchmark_version": BENCHMARK_VERSION,
        "mcp": version("mcp"),
        "provenant": version("provenant"),
    }
