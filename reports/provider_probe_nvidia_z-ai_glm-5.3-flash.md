# Provider probe: `nvidia` / `z-ai/glm-5.3-flash`

Attempt 1, 2026-12-04T10:40:47+00:00, against `https://integrate.api.nvidia.com/v1`, 18 requests, cache bypassed. Raw rows (all attempts, appended): `reports/runs/probe_nvidia_z-ai_glm-5.3-flash.jsonl`. Failed requests: 2/18. Gate (tool calling and temperature 0, rules in docs/DEVLOG.md): **FAIL**.

| Check | Verdict |
|---|---|
| tool_calling (gate) | pass: 3/3 well-formed calls |
| temperature 0 (gate) | fail: some requests failed |
| reasoning_effort | looks honoured: median completion tokens low=66, high=64; reasoning text low=11.0, high=140.5 chars |
| unknown_param | rejected: 400: {"message":"Validation: Unsupported parameter(s): `provenant_probe_unknown_param`","type":"Bad Request","code":400} |
| output_quirks | no control tokens in content |
| usage_fields | reasoning tokens reported |

| Check | Params | OK | Completion tok | Reasoning chars | Finish | Output (first 80 chars) |
|---|---|---|---|---|---|---|
| reasoning_effort | `{"reasoning_effort": "low"}` | True | 66 | 11 | stop | **130**  (⌊999/7⌋ = 142, ⌊999/11⌋ = 90, ⌊999/77⌋ = 12; so 142 + 90 − 2·12 = 130) |
| reasoning_effort | `{"reasoning_effort": "low"}` | True | 66 | 11 | stop | **130**  (⌊999/7⌋ = 142, ⌊999/11⌋ = 90, ⌊999/77⌋ = 12; so 142 + 90 − 2·12 = 130) |
| reasoning_effort | `{"reasoning_effort": "high"}` | True | 67 | 156 | stop | 208 |
| reasoning_effort | `{"reasoning_effort": "high"}` | True | 60 | 125 | stop | **208** |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 20 | 0 | stop | The lighthouse blinked in Morse code, apologizing to the ships it had once misle |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | False | — | — | — | ConnectionError: ('Connection aborted.', RemoteDisconnected('Remote end closed c |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 20 | 0 | stop | The lighthouse blinked in Morse code, apologizing to the ships it had once misle |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 20 | 0 | stop | The lighthouse blinked in Morse code, apologizing to the ships it had once misle |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 22 | 0 | stop | The lighthouse hummed lullabies to the shipwrecks it had failed to save. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 22 | 0 | stop | The lighthouse hummed lullabies to the shipwrecks it had failed to save. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 22 | 0 | stop | The lighthouse hummed lullabies to the shipwrecks it had failed to save. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 22 | 0 | stop | The lighthouse hummed lullabies to the shipwrecks it had failed to save. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 22 | 0 | stop | The lighthouse hummed lullabies to the shipwrecks it had failed to save. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 13 | 0 | stop | The lighthouse whispered warnings to ships that never existed. |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 14 | 0 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 14 | 0 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 14 | 0 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| unknown_param | `{"extra": {"provenant_probe_unknown_param": 1}}` | False | — | — | — | 400: {"message":"Validation: Unsupported parameter(s): `provenant_probe_unknown_ |

n = 5 per temperature, 2 per effort level, 3 tool calls: smoke tests, not measurements.
