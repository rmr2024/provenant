"""Provider profiles: which OpenAI-compatible endpoint, key, model and pacing a run uses.

Select with `--provider NAME` or `PROVENANT_PROVIDER` in `.env`. Defaults live here; any field can
be overridden from `.env` with `<NAME>_BASE_URL`, `<NAME>_MODEL`, `<NAME>_RPM` (e.g. `NVIDIA_RPM=35`).
The API key is read from the profile's `key_env` variable and is never stored in run files.

`param_notes` records what the provider's documentation and our live probe
(`eval/probe_provider.py`) say about the parameters we rely on; the run harness logs each note at
start-up and copies them into every run's config, so an ignored or unreported field is visible in
the results rather than silently assumed.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, replace


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    base_url: str
    key_env: str
    model: str
    rpm: float  # pacing target, requests per minute (stay below the provider's limit)
    param_notes: dict[str, str] = field(default_factory=dict)

    @property
    def min_interval(self) -> float:
        return 60.0 / self.rpm if self.rpm > 0 else 0.0

    def api_key(self) -> str:
        return os.environ.get(self.key_env, "")

    def record(self) -> dict:
        """Run-file metadata (no secrets)."""
        d = asdict(self)
        d["min_interval_s"] = round(self.min_interval, 3)
        return d


PROFILES: dict[str, ProviderProfile] = {
    "groq": ProviderProfile(
        name="groq",
        base_url="https://api.groq.com/openai/v1",
        key_env="GROQ_API_KEY",
        model="openai/gpt-oss-120b",
        rpm=30,  # free tier: 30 RPM, 1K RPD, 8K TPM, 200K TPD (sample limits in Groq's docs)
        param_notes={
            "usage": "reports prompt_tokens_details.cached_tokens and "
            "completion_tokens_details.reasoning_tokens",
        },
    ),
    "nvidia": ProviderProfile(
        name="nvidia",
        base_url="https://integrate.api.nvidia.com/v1",
        key_env="NVIDIA_API_KEY",
        model="openai/gpt-oss-120b",
        rpm=35,  # free tier limit reported as 40 RPM (not in NVIDIA's API reference); pace below it
        param_notes={
            "temperature": "in API schema: 0..1, default 0.6 (so an explicit 0 matters); see probe report",
            "reasoning_effort": "in API schema: low|medium|high, default medium; see probe report",
            "usage": "API schema has only prompt/completion/total tokens: provider-side cached tokens and "
            "reasoning tokens are NOT reported (logged as not reported, never as 0)",
            "rate_limits": "no rate limits or x-ratelimit headers documented in the API reference",
        },
    ),
}


def resolve(name: str | None = None, model: str | None = None) -> ProviderProfile:
    """Profile by name (or PROVENANT_PROVIDER), with `.env` overrides and an explicit model applied."""
    name = (name or os.environ.get("PROVENANT_PROVIDER") or "").strip().lower()
    if not name:
        raise SystemExit(f"Choose a provider: --provider or PROVENANT_PROVIDER ({', '.join(PROFILES)})")
    if name not in PROFILES:
        raise SystemExit(f"Unknown provider {name!r}; known: {', '.join(PROFILES)}")
    p = PROFILES[name]
    prefix = name.upper()
    overrides = {}
    if os.environ.get(f"{prefix}_BASE_URL"):
        overrides["base_url"] = os.environ[f"{prefix}_BASE_URL"].rstrip("/")
    if os.environ.get(f"{prefix}_MODEL"):
        overrides["model"] = os.environ[f"{prefix}_MODEL"]
    if os.environ.get(f"{prefix}_RPM"):
        overrides["rpm"] = float(os.environ[f"{prefix}_RPM"])
    if model:
        overrides["model"] = model
    return replace(p, **overrides) if overrides else p
