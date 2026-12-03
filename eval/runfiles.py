"""Run-file helpers: which provider and model produced a row, and the no-mixing rule.

A comparison is only meaningful when every row came from the same provider serving the same model:
the same model ID on two providers can differ in serving stack, defaults and quantisation.
"""

from __future__ import annotations

import json
from pathlib import Path


class MixedProvidersError(RuntimeError):
    pass


def row_provider(row: dict) -> tuple[str, str]:
    """(provider, model) of a row. Rows written before provider profiles existed are inferred."""
    agent = row.get("agent") or {}
    provider = row.get("provider") or agent.get("provider")
    if not provider:
        base = agent.get("base_url") or ""
        provider = "groq" if "api.groq.com" in base else ("nvidia" if "nvidia.com" in base else "unknown")
    model = row.get("model") or agent.get("model") or "unknown"
    return provider, model


def assert_single_provider(rows: list[dict], context: str = "this comparison") -> tuple[str, str]:
    ids = {row_provider(r) for r in rows}
    if len(ids) > 1:
        listed = ", ".join(f"{p}/{m}" for p, m in sorted(ids))
        raise MixedProvidersError(f"refusing to mix providers in {context}: {listed}")
    return next(iter(ids)) if ids else ("unknown", "unknown")


def load_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
