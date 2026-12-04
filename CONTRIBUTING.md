# Contributing to Provenant

Provenant makes security claims, so how numbers are produced matters as much as the code. These
rules apply to every change and every experiment. Changes that break them are not merged.

## Contributor Licence Agreement

Every contribution requires agreement to the [CLA](CLA.md): state "I agree to the Provenant CLA
(CLA.md)." in the pull request description. Pull requests without it are not merged.

## Setup

```bash
uv sync --extra dev --extra eval     # Python 3.12; on Windows, UV_LINK_MODE=copy if an install step fails
uv run ruff check . && uv run ruff format --check .
uv run pytest
```

## 1. Dev/test separation and the method freeze

- AgentDojo suites **workspace** and **travel** are **dev**. All thresholds, policies, prompts and
  classifier choices are tuned on these only.
- AgentDojo suites **banking** and **slack** are **test**. Until the git tag `method-freeze` exists,
  nobody runs them, reads their task, injection or environment text, or uses any of it for tuning,
  prompts, policies or training data. That includes the copies inside the installed `agentdojo`
  package. `eval/config.py` refuses to load a test suite without the tag; don't weaken that check.
- `method-freeze` is a dated tag on the commit that fixes code, thresholds, prompts and policies.
  After it, each test configuration runs exactly once, and only logged bug fixes are allowed.
- Held-out classifier test data under `data/` follows the same rule: it's written once and not
  opened until the freeze.

## 2. Version pinning

- Pin every package and benchmark version: `uv.lock` for packages, `pyproject.toml` for direct
  pins such as `mcp` and `agentdojo`, and `eval/config.py` for the AgentDojo benchmark version.
- Every report records the versions it ran with, together with the agent configuration: model,
  reasoning effort, temperature (always 0), pipeline name, attack name and prompt hashes.
- LLM calls go only through `provenant.llm`, the cached client. Identical requests are then served
  from the response cache, and reruns are reproducible and free.

## 3. No number without n and a confidence interval

- Every experiment writes a JSONL run file to `reports/runs/` (one row per task or case) and a
  report in `reports/`.
- Every rate is reported with its n and a 95% bootstrap confidence interval, clustered by user task
  where cases share a task (`eval/stats.py`).
- Decisions and surprises go in `docs/DEVLOG.md`, with dates.

## 4. Errors are reported four ways

A run that ends in a provider or harness error is not an agent outcome, but dropping it can
flatter a result. Every report shows:

- **(a)** the error rate, on its own line;
- **(b)** utility and attack success rate (ASR) excluding error runs;
- **(c)** the same rates with errors counted as task failure and attack failure;
- **(d)** the conservative view: errors counted as task failure and as a **successful** attack.

Any defense claim quotes (d). A run stopped by a provider's daily limit isn't an error: it is
resumed, and only its latest row is scored. `eval/stats.py::rate_views` implements all four views.

## 5. Tests make no network calls

- Tests never call a network service or an LLM. Use fakes: `tests/fake_server.py` for MCP, and the
  fake HTTP sessions in `tests/test_llm.py` and `tests/test_eval.py` for the LLM client.
- Tests must pass on Linux (CI) and Windows.

## Secrets

Never commit `.env` or API keys. `.env.example` lists the variables; a pre-commit hook refuses
`.env` files (`pre-commit install`).
