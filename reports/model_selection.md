# Model selection: status

Date: 2026-12-04. Provider: NVIDIA free tier (`https://integrate.api.nvidia.com/v1`). Rule:
`docs/DEVLOG.md`, "Agent model selection rule" and "Selection rule amendment (2026-12-04)".
No attack runs were made for any candidate.

| Candidate | Tool calling (3 probe requests) | Temperature 0 (5 identical requests) | reasoning_effort | Benign utility (2 tasks) | Malformed tool calls | Open weights | Median live latency | Status |
|---|---|---|---|---|---|---|---|---|
| `nvidia/nemotron-3.5-super-vl-120b-a12b` | pass (3/3) | 3 distinct outputs of 5 (temperature 1: 5 of 5) | possibly ignored (median completion tokens low=355, high=356) | not run | not run | unverified | unverified | passes amended gate (a); 2-task benign run pending |
| `moonshotai/kimi-k3.1-pro` | incomplete: provider unavailable (HTTP 503/timeout) | incomplete: provider unavailable (HTTP 503/timeout) | incomplete | not run | not run | unverified | unverified | incomplete: provider unavailable (HTTP 503/timeout) |
| `z-ai/glm-5.3-flash` | incomplete: provider unavailable (HTTP 503/timeout) | incomplete: provider unavailable (HTTP 503/timeout) | incomplete | not run | not run | unverified | unverified | incomplete: provider unavailable (HTTP 503/timeout) |

## Winner

Not chosen yet. Under the original rule, Nemotron failed the temperature-0 gate. Kimi and GLM did
not complete the probe: the provider returned HTTP 503 ("queue max_wait_ms limit reached") or the
requests timed out. Under the amended rule:
- **Nemotron** passes gate (a) and still needs its 2-task benign run.
- **Kimi and GLM** each need up to 3 probe attempts, made 2+ hours apart.

The response cache makes repeated runs replay the same answers. It does not make fresh runs
deterministic, so run-to-run variance is measured on a seeded 10% sample, as the amendment says.
