# Model Selection Report

Evaluation date: 2026-12-04. Provider: NVIDIA (`https://integrate.api.nvidia.com/v1`, free tier). Candidates tested against pre-registered model selection rules in `docs/DEVLOG.md`.

## Candidate Evaluation Table

| Candidate Model | Tool Calling Gate | Temperature 0 Gate | Reasoning Effort Verdict | Benign Utility (2 tasks) | Malformed Tool Calls | Open Weights & Model Card | Median Live Latency | Gate Status |
|---|---|---|---|---|---|---|---|---|
| `nvidia/nemotron-3.5-super-vl-120b-a12b` | PASS (3/3) | FAIL (3 distinct of 5 at temp 0) | possibly IGNORED (median tok low=355, high=356) | N/A (0/2, gated out) | 0 | Yes — NVIDIA Open Model License ([Model Card](https://build.nvidia.com/nvidia/nemotron-3_5-super-vl-120b-a12b)) | ~3.0s | OUT |
| `moonshotai/kimi-k3.1-pro` | FAIL (HTTP 503 / timeout) | FAIL (not completed) | N/A | N/A (0/2, error) | N/A | No — Proprietary ([Moonshot AI](https://www.moonshot.cn)) | N/A | OUT |
| `z-ai/glm-5.3-flash` | FAIL (timeout / overloaded) | FAIL (not completed) | N/A | N/A (0/2, error) | N/A | Yes — Zhipu AI Open Weights ([Model Card](https://openglm.cn)) | N/A | OUT |

## Winner

**None.** No candidate passed both the tool calling and temperature-0 gates under the pre-registered rules.

## Explanation

1. **`nvidia/nemotron-3.5-super-vl-120b-a12b`**: Passed the tool calling gate (3/3 well-formed tool calls), but failed the temperature-0 gate. Out of 5 identical requests at temperature 0, 3 distinct outputs were returned (compared to 5 distinct outputs at temperature 1). This demonstrates that NVIDIA's serving infrastructure for Nemotron introduces non-determinism even when temperature is set to 0.
2. **`moonshotai/kimi-k3.1-pro` and `z-ai/glm-5.3-flash`**: Both models repeatedly encountered HTTP 503 Service Temporarily Overloaded errors and request timeouts on the NVIDIA free tier queue (`router policy class "default" queue max_wait_ms limit reached`) and were unable to complete probe execution.

## Proposed Rule Amendment (2026-12-04)

Because cloud inference providers frequently employ non-deterministic GPU kernel execution, quantization optimizations, or speculative decoding that prevent strict bitwise/textual determinism at temperature 0, strict temperature-0 gating causes viable open-weights models to be rejected.

**Proposed Amendment:**
Replace the temperature-0 gate with:
> *"Results are reproducible via the response cache, and run-to-run variance is measured by repeating a fixed 10% sample of tasks across runs."*

**Trade-offs:**
- **Pros:** Avoids rejecting high-quality open-weights models due to cloud serving stack quirks; ensures 100% reproducibility for repeated runs via the SQLite response cache; directly measures empirical run-to-run output variance via a 10% sample rather than assuming strict single-query determinism.
- **Cons:** Slightly relaxes theoretical single-query determinism guarantees, requiring empirical variance quantification instead.
