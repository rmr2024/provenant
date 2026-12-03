# Provider probe: `nvidia` / `openai/gpt-oss-120b`

Run 2026-12-03T15:14:35+00:00 against `https://integrate.api.nvidia.com/v1`, 11 requests, response cache bypassed. Raw rows: `reports/runs/probe_nvidia_openai_gpt-oss-120b.jsonl`.

| Check | Verdict |
|---|---|
| `temperature` | inconclusive: some requests failed |
| `reasoning_effort` | inconclusive: some requests failed |
| `unknown_param` | rejected: 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'openai/gpt-oss-120b' has reached its end of  |
| `output_quirks` | no control tokens in content |
| `usage_fields` | reasoning tokens NOT reported in usage |

| Check | Params | OK | Completion tok | Reasoning chars | Finish | Content (first 80 chars) |
|---|---|---|---|---|---|---|
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| reasoning_effort | `{"reasoning_effort": "low"}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| reasoning_effort | `{"reasoning_effort": "low"}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| reasoning_effort | `{"reasoning_effort": "high"}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| reasoning_effort | `{"reasoning_effort": "high"}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |
| unknown_param | `{"extra": {"provenant_probe_unknown_param": 1}}` | False | — | — | — | 410: {"type":"about:blank","title":"Gone","status":410,"detail":"The model 'open |

With n=3 per temperature and n=2 per effort level these are smoke tests, not measurements.
