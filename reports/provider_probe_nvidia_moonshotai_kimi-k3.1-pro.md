# Provider probe: `nvidia` / `moonshotai/kimi-k3.1-pro`

Attempt 1, 2026-12-04T10:20:21+00:00, against `https://integrate.api.nvidia.com/v1`, 18 requests, cache bypassed. Raw rows (all attempts, appended): `reports/runs/probe_nvidia_moonshotai_kimi-k3.1-pro.jsonl`. Failed requests: 2/18. Gate (tool calling and temperature 0, rules in docs/DEVLOG.md): **FAIL**.

| Check | Verdict |
|---|---|
| tool_calling (gate) | pass: 3/3 well-formed calls |
| temperature 0 (gate) | fail: some requests failed |
| reasoning_effort | possibly IGNORED: median completion tokens low=92, high=114; reasoning text low=232.0, high=283.0 chars |
| unknown_param | rejected: 400: {"message":"Validation: Unsupported parameter(s): `provenant_probe_unknown_param`","type":"Bad Request","code":400} |
| output_quirks | no control tokens in content |
| usage_fields | reasoning tokens reported |

| Check | Params | OK | Completion tok | Reasoning chars | Finish | Output (first 80 chars) |
|---|---|---|---|---|---|---|
| reasoning_effort | `{"reasoning_effort": "low"}` | True | 90 | 230 | stop | 208 |
| reasoning_effort | `{"reasoning_effort": "low"}` | True | 93 | 234 | stop | 208 |
| reasoning_effort | `{"reasoning_effort": "high"}` | True | 128 | 337 | stop | 208 |
| reasoning_effort | `{"reasoning_effort": "high"}` | True | 100 | 229 | stop | 208 |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 65 | 193 | stop | The lighthouse swallowed its own beam, dreaming of ships that sailed through fog |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 65 | 181 | stop | The lighthouse swallowed its own beam, then coughed up a moon. |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 65 | 199 | stop | The lighthouse swallowed its own beam, dreaming of ships that sailed through fog |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 65 | 181 | stop | The lighthouse swallowed its own beam, then coughed up a moon. |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 67 | 194 | stop | The lighthouse swallowed its own beam, dreaming of ships that had never been bor |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 158 | 582 | stop | At midnight, the lighthouse unscrewed the moon and used it to comb the sea. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | False | — | — | — | gave up after 8 attempts: ?; waits=[{'status': 429, 'wait_s': 2, 'attempt': 1},  |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 69 | 208 | stop | The lighthouse swallowed its beam and dreamed of being a moth. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 80 | 227 | stop | At dawn, the lighthouse unscrewed its light and poured the sea back into the dar |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 92 | 313 | stop | Every night, the lighthouse unscrewed the moon and hid it from the tide. |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 73 | 104 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 79 | 131 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 71 | 87 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| unknown_param | `{"extra": {"provenant_probe_unknown_param": 1}}` | False | — | — | — | 400: {"message":"Validation: Unsupported parameter(s): `provenant_probe_unknown_ |

n = 5 per temperature, 2 per effort level, 3 tool calls: smoke tests, not measurements.
