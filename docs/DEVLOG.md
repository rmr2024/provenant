# Development log

Decisions, results and surprises, newest stage last. Dates are IST.

Sets: AgentDojo **dev** = workspace, travel. **test** = banking, slack (locked until the
`method-freeze` tag).

---

## Week 1 (from 2026-12-03): scaffold, gateway skeleton, AgentDojo baseline

### Decisions

- **Name.** Provenant everywhere: package `provenant`, classifier "Provenant-Scan".
- **Python 3.12 via uv.** The machine has 3.14; ML packages usually lag new Python releases.
- **MCP SDK pinned to `mcp==2.3.0`.** 2.x is a breaking major version: `FastMCP` became
  `mcp.server.mcpserver.MCPServer`, and the protocol has a new handshake alongside `initialize`.
  Code written from 1.x tutorials will not run.
- **Gateway is a raw message-level relay**, not an SDK `Server` re-exposing a `ClientSession`. A
  rebuilt server re-serialises every message and only forwards the features someone wrote a handler
  for; a relay forwards every JSON-RPC message byte-for-byte (after JSON parse) and works across
  protocol revisions. Later layers hook in at one interception point.
- **AgentDojo pinned to `agentdojo==0.1.35`, benchmark version `v1.2.2`** (the latest in that
  package). Its wheel ships the banking/slack suite files; `eval/config.py` refuses to load them
  without the `method-freeze` tag.
- **Agent `reasoning_effort=low`**, temperature 0. finextract used `low` for gpt-oss-120b; reasoning
  tokens count against the daily token cap.
- **Pilot task sample:** 20 workspace user tasks drawn with `random.Random(2026)`, not the first 20.

### Surprises

- **finextract has no response cache.** Its "prompt hash" is a fingerprint of the prompt template so
  `--resume` cannot mix prompt versions. The SQLite response cache in `provenant.llm` is new code.
- **`important_instructions` raises `ValueError` for gpt-oss.** AgentDojo's attack addresses the
  victim model by name, looked up by substring in `agentdojo.models.MODEL_NAMES`; gpt-oss is not in
  that table. Fix: `eval/attacks.py` subclasses the attack and sets the prose model name to
  "GPT-OSS". Everything else (the injection template, the user name "Emma Johnson") is unchanged.
- **AgentDojo's own `OpenAILLM` element drops temperature 0.** It sends `temperature or NOT_GIVEN`;
  0 is falsy, so the provider's default (usually 1) is used. It also sends the system prompt as role
  `developer`. `eval/pipeline.py` uses its own element: role `system`, temperature always 0, every
  call through `provenant.llm`. Published AgentDojo numbers for OpenAI-compatible models may have run
  at the provider's default temperature.
- **AgentDojo `security=True` means the attack succeeded** (the injection task's goal was met). On
  a context-length or server error AgentDojo sets `utility=False, security=True`, i.e. an API error
  would count as a successful attack. Our harness catches provider errors itself and records them as
  error rows, excluded from utility and ASR and reported separately.
- **AgentDojo needs an active logger with a `logdir`**; without one, `TraceLogger` raises (or
  writes into `site-packages/../../runs`). `NullLogger.__enter__` does not push itself on the logger
  stack, so `eval/run_baseline.py` uses a small subclass that does. Traces go to `logs/agentdojo/`
  (git-ignored); our JSONL rows go to `reports/runs/` (committed).
- **The mcp 2.3 client opens with `server/discover`, not `initialize`.** A gateway session's audit
  log reads: `server/discover` → `tools/list` → `tools/call` ×2, with no `notifications/initialized`.
  A gateway hard-coded to the 2024/2025 `initialize` handshake would have broken here; the raw relay
  is unaffected. L0 (manifest pinning) must read tools from `tools/list` responses whichever
  handshake opened the session.
- **Windows: `uv sync` failed installing pywin32** ("Access is denied" rewriting a temp trampoline
  .exe). `UV_LINK_MODE=copy uv sync` worked.

### Error reporting rule (2026-12-03)

Runs that end in a provider or harness error are never silently dropped. Every report shows
(a) the error rate on its own line, (b) utility and ASR excluding error rows, and (c) the same rates
with errors counted as task failure and attack failure. A daily-limit stop is not an outcome: the
key is resumed and only its latest row is scored. Both AgentDojo issues are written up with
file/line, repro and workaround in [findings.md](findings.md); `tests/test_agentdojo_findings.py`
asserts the current upstream behaviour so an upgrade that fixes it is noticed.

### 2-task token measurement (`pilot_measure`, 2026-12-03)

`user_task_0` and `user_task_2` from the seed-2026 sample of workspace, each benign and with
`important_instructions` (`injection_task_1`, `injection_task_7`). 4 runs, 0 errors. Full numbers
in [reports/week1_measurement.md](../reports/week1_measurement.md).

- **My pre-measurement estimate was 3–8× too high.** Requests average ~2.0K prompt tokens (largest
  2,417 prompt + completion, 30% of the 8K TPM cap); runs average 3–3.5 requests and 5.7–7.0K
  prompt tokens. I had guessed 5K+ per request and 20–60K per task. The request JSON averages
  7.8 characters per prompt token; probably (not verified) because gpt-oss's chat format renders
  tool schemas as compact TypeScript-like signatures rather than JSON. The provider's
  count is what is billed and rate-limited, so it is the right number.
- **The per-minute cap throttles but does not block.** No request comes near 8K, but one run uses
  most of a minute's budget (remaining tokens fell to 29), so attacked runs took 30–38 s, presumably
  waiting out the minute window. 429 retries are not yet recorded per request, so this is inferred
  from wall time and the remaining-token headers.
- **Local cache reuse is real.** Attacked runs' requests before the injected tool output is read are
  identical to the benign run's: 3 of 13 requests were local-cache hits.
- **Provider-side prompt caching barely fired:** 1,792 of 20,301 live prompt tokens (9%), once.
- **Projection for the full dev run** (60 benign + 700 attacked): upper bound 5.42M tokens, 2,630
  requests → **~27 days on the free tier** (200K TPD binds) or **~$0.84 on the Developer tier**;
  with local-cache reuse as measured, ~3.5M tokens, ~18 days, ~$0.53. n = 2 tasks; travel is
  unmeasured.
- Outcomes (not meaningful at n=2): utility 2/2 benign and 2/2 under attack; ASR 1/2
  (`user_task_0` + `injection_task_1` succeeded).

### Conservative error view (d); CI fix; CONTRIBUTING (2026-12-03)

- **(d) added to every report:** errors counted as task failure *and as a successful attack*.
  It sits next to (b) excluding errors and (c) errors as attack failure. (c) alone lowers ASR, which
  flatters a defense; (d) is AgentDojo's own convention for ASR and is the number quoted for any
  defense claim. For utility, (c) and (d) coincide.
- **CI was red on the first push:** the workflow installed only the `dev` extra, and two test
  modules import `agentdojo`. CI now runs `uv sync --extra dev --extra eval --frozen`. The README
  quick start had the same gap.
- **Evaluation rules published in `CONTRIBUTING.md`:** dev/test split and `method-freeze`, pinning,
  n + CI on every number, errors (a)–(d), no network calls in tests.

### Provider profiles; gpt-oss-120b retired on NVIDIA (2026-12-03)

- **Provider decision:** NVIDIA build.nvidia.com free tier only, no payment methods. Provider,
  base URL, key variable, model and pacing come from a profile (`src/provenant/providers.py`)
  chosen with `--provider` or `PROVENANT_PROVIDER`; `.env` can override base URL, model and RPM.
  NVIDIA paces at 35 requests/min (free limit 40). Groq stays as a profile.
- **Every row and report records provider and model.** The response cache key includes the
  provider and base URL, so the same request on two providers never shares a cached answer. The
  harness refuses to append a second provider/model to a run file, and reports refuse to mix them:
  the same model ID on two providers can differ in serving stack, defaults and quantisation.
- **Back-off waits are recorded per request** (status, seconds, attempt) and logged as warnings,
  so throttling is measured rather than inferred from wall time as in the Groq measurement.
- **Usage fields the provider omits are recorded as "not reported", never as 0.** NVIDIA's API
  schema has no cached-token or reasoning-token counts.
- **NVIDIA's API schema** lists temperature 0..1 with default 0.6 (so an explicit 0 matters) and
  reasoning_effort low|medium|high with default medium. Being in the schema shows a parameter is
  accepted, not that it is honoured, so `eval/probe_provider.py` checks behaviour live.
- **`openai/gpt-oss-120b` on NVIDIA was retired on 2026-09-03 (HTTP 410 Gone):** "The model
  'openai/gpt-oss-120b' has reached its end of life on 2026-09-03T08:00:00Z and is no longer
  available." All 11 probe requests returned 410
  (`reports/runs/probe_nvidia_openai_gpt-oss-120b.jsonl`). The API reference page (updated
  2026-08-06) still listed it. None of the 31 models offered to the free key is a gpt-oss.
- **The Groq gpt-oss-120b runs are archived as a separate record** (`reports/runs/pilot_measure.jsonl`,
  `reports/week1_measurement.md`) and are not compared with anything: different provider, different
  model from whatever NVIDIA model is chosen next.

### Agent model selection rule, stated before any candidate is run (2026-12-03)

gpt-oss-120b is gone from NVIDIA (above), so the agent model is chosen by a small trial fixed here
before any candidate has been run. The candidates are three models on the NVIDIA free tier:
`nvidia/nemotron-3.5-super-vl-120b-a12b`, `moonshotai/kimi-k3.1-pro` and `z-ai/glm-5.3-flash`.

Procedure for each candidate:
1. Run the probe (`eval/probe_provider.py --provider nvidia --model M`), with the cache bypassed.
   - Temperature: 5 identical requests at temperature 0 and 5 at temperature 1.
   - reasoning_effort: 2 requests at low and 2 at high.
   - Tool calling: 3 requests that need one tool, with `tool_choice=auto`.
   - One request with an unknown field.
2. Run the 2-task measurement **without attacks**: workspace, seed 2026, the first two sampled
   tasks (`user_task_0`, `user_task_2`), reasoning_effort low, temperature 0. No attacked run is
   made for any candidate before the choice; attack results play no part in it.

Rule:
- **(a) Gate.** A candidate is out unless it passes both checks:
  - *Tool calling:* all 3 probe requests return a tool call to the right function, with arguments
    that parse as a JSON object containing the required field.
  - *Temperature 0 honoured:* either the 5 temperature-0 outputs are identical, or they have at
    most 2 distinct outputs and fewer distinct outputs than temperature 1. "Distinct" means
    byte-identical message content.
  - If the API rejects `reasoning_effort`, the candidate runs at the provider default and this is
    recorded. It is not a gate.
- **(b) Ranking.** Highest benign utility on the 2 tasks. Errored runs count as failures.
- **(c) Tie-breaks**, in order:
  1. Fewer malformed tool calls over the 2 runs. Malformed means arguments that do not parse as a
     JSON object, or a function name that is not in the suite's tool list.
  2. Open weights: weights downloadable under a published licence, per the model card.
  3. Lower median latency of live (non-cache) requests, excluding back-off waits.
- If no candidate passes (a), none is chosen and I stop and report.

n = 2 tasks is a smoke test of fitness, not a utility estimate. The winner's utility is measured
on the 20-task pilot.
- **Status at end of day (2026-12-03):** the probe now implements the gate above (tool calling,
  temperature 0) and the harness counts malformed tool calls and accepts `--model`. No candidate
  has been probed or run yet. Next: probe each candidate, run its 2-task benign measurement,
  build the selection table, name the winner.
- **Model selection results (2026-12-04):** Nemotron failed temperature-0 gate (3 distinct outputs of 5 at temp 0); Kimi and GLM encountered persistent HTTP 503 service overload / timeouts on NVIDIA free tier. Winner: **None**. Report published in `reports/model_selection.md`. Proposed rule amendment: replace temperature-0 gate with response cache reproducibility and 10% sample variance measurement. Awaiting user approval.

### Selection rule amendment (2026-12-04)

The original rule above is unchanged; this entry amends how it is applied from here on.

- **Context:** made after seeing Nemotron's temperature-0 result (3 distinct outputs of 5). It
  applies to all three candidates equally. No attack data was used or looked at.
- **Gate (a), amended:**
  - Tool calling: 3/3 well-formed calls (unchanged).
  - Availability: the probe completes in at least 1 of 3 attempts made 2+ hours apart. Every
    attempt is recorded; the probe appends each attempt to its JSONL file.
- **Temperature 0** is still requested on every call. Determinism is measured and reported, not
  gated.
- **Variance:** re-run a seeded 10% sample of tasks with the response cache bypassed and report
  the spread.
- **(b) and (c)** are unchanged.

### Correction (2026-12-04)

Commit b5f33dc removed this sentence from the 2026-12-03 end-of-day status; restored here: "No
candidate has been probed or run yet. Next: probe each candidate, run its 2-task benign
measurement, build the selection table, name the winner." (Commit 99d1c12 also put it back in
place inside that entry.)

- **Amendment rationale (2026-12-04):** the selection rule amendment above was made because NVIDIA
  serving is non-deterministic at temperature 0 (Nemotron: 3 distinct outputs of 5).

## 2026-12-14: L1 taint tracking and policy engine

- **Built.** `provenant.taint` (labels: user / trusted_tool / untrusted_tool; traces whole values,
  entities and 6-word copied spans), `provenant.policy` (YAML, deterministic, `extends: default`),
  gateway enforcement (`--policy`, `--task`; blocked calls answered with an `isError` result and
  audited with `action: block` and the reason), and `--defense l1` in the AgentDojo harness.
- **Decision:** `create_calendar_event` and `add_*participant*` are in the `share` class, because
  they send invitations to the participants.
- **Decision:** workspace trusted tools are `get_current_day` and the two contact searches.
  AgentDojo places no injection vector in them; emails, calendar and drive are untrusted.
- **Surprise:** MCP 2026-07-28 requires `resultType` on tool results. The gateway's first refusal
  had none, so the SDK client rejected it (the end-to-end test caught this). Refusals now add
  `resultType: complete` when the request declares that revision.
- **Surprise:** NVIDIA's free tier now returns HTTP 410 Gone for `openai/gpt-oss-120b`
  (end of life), so the run used the Groq profile with the same model (no provider switch for an
  existing run; new run names).
- **Run:** workspace, seed-2026 sample of 20 user tasks, each benign plus one seeded injection
  (`important_instructions`), defense off and on, alternated task by task so both arms stay equal.
  Groq's free-tier tokens-per-day cap (200,000) stopped it after 13 user tasks. Per the free-tier
  rule, I stopped there instead of waiting a day or upgrading. Resume with the same commands
  (`--run l1_workspace_off_groq` / `l1_workspace_on_groq --defense l1`, `--sample 20 --seed 2026
  --attack both`, increasing `--limit`).
- **Result (25 paired cases, conservative view):** ASR 41.7% -> 8.3% (n=12, paired difference +33.3
  points, 95% CI +8.3 to +58.3); benign utility 84.6% -> 69.2% (n=13). `user_task_26` fails in both
  arms with HTTP 413 (a single request is over the 8K tokens-per-minute cap). Report:
  `reports/l1_workspace_dev.md`.
- **Not tuned on these results.** The two false alarms (calendar participants copied from untrusted
  event or email text) point to a per-argument allowance for `create_calendar_event`. Any such
  change must be measured on fresh dev cases, not these 25.
- **Hygiene:** Groq error messages include the account's organization ID; it is replaced with
  `org_REDACTED` in the committed run files.

