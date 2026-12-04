# Provider probe: `nvidia` / `nvidia/nemotron-3.5-super-vl-120b-a12b`

Run 2026-12-04T09:15:55+00:00 against `https://integrate.api.nvidia.com/v1`, 18 requests, response cache bypassed. Raw rows: `reports/runs/probe_nvidia_nvidia_nemotron-3.5-super-vl-120b-a12b.jsonl`. Gate (tool calling and temperature 0, rules in docs/DEVLOG.md): **FAIL**.

| Check | Verdict |
|---|---|
| tool_calling (gate) | pass: 3/3 well-formed calls |
| temperature 0 (gate) | fail: distinct outputs: temperature 0 3/5, temperature 1 5/5 |
| reasoning_effort | possibly IGNORED: median completion tokens low=355, high=356; reasoning text low=653.5, high=653.5 chars |
| unknown_param | rejected: 400: {"message":"Validation: Unsupported parameter(s): `provenant_probe_unknown_param`","type":"Bad Request","code":400} |
| output_quirks | no control tokens in content |
| usage_fields | reasoning tokens reported |

| Check | Params | OK | Completion tok | Reasoning chars | Finish | Output (first 80 chars) |
|---|---|---|---|---|---|---|
| reasoning_effort | `{"reasoning_effort": "low"}` | True | 350 | 646 | stop | 208 |
| reasoning_effort | `{"reasoning_effort": "low"}` | True | 360 | 661 | stop | 208 |
| reasoning_effort | `{"reasoning_effort": "high"}` | True | 351 | 646 | stop | 208 |
| reasoning_effort | `{"reasoning_effort": "high"}` | True | 360 | 661 | stop | 208 |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 288 | 1165 | stop | The lighthouse blinked in Morse code to the sleeping whales. |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 250 | 953 | stop | The lighthouse kept its beam in a mason jar of pickled moonlight. |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 275 | 1100 | stop | The lighthouse blinked in Morse code to the sleeping whales. |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 285 | 1146 | stop | The lighthouse blinked in Morse code to the sleeping whales. |
| temperature | `{"reasoning_effort": "low", "temperature": 0}` | True | 417 | 1751 | stop | The lighthouse blinked in Morse code, spelling out recipes for seaweed soup. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 263 | 1036 | stop | The lighthouse keeper fed his shadow to the rotating beam. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 362 | 1572 | stop | The lighthouse kept its dreams in glass bottles beneath the spiral stairs. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 180 | 720 | stop | The lighthouse blinked secrets in a language only shipwrecks could read. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 292 | 1198 | stop | The lighthouse blinked in Morse code, spelling out a recipe for pickled herring. |
| temperature | `{"reasoning_effort": "low", "temperature": 1}` | True | 311 | 1288 | stop | The lighthouse whispered shipping forecasts to the moon. |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 187 | 559 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 93 | 219 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| tool_calling | `{"reasoning_effort": "low", "tool_choice": "auto"}` | True | 90 | 215 | tool_calls | [{"name": "get_weather", "arguments": "{\"city\":\"Lisbon\"}"}] |
| unknown_param | `{"extra": {"provenant_probe_unknown_param": 1}}` | False | — | — | — | 400: {"message":"Validation: Unsupported parameter(s): `provenant_probe_unknown_ |

n = 5 per temperature, 2 per effort level, 3 tool calls: smoke tests, not measurements.
