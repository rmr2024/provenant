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
- **The mcp 2.3 client opens with `server/discover`, not `initialize`.** A gateway session's audit
  log reads: `server/discover` → `tools/list` → `tools/call` ×2, with no `notifications/initialized`.
  A gateway hard-coded to the 2024/2025 `initialize` handshake would have broken here; the raw relay
  is unaffected. L0 (manifest pinning) must read tools from `tools/list` responses whichever
  handshake opened the session.
- **Windows: `uv sync` failed installing pywin32** ("Access is denied" rewriting a temp trampoline
  .exe). `UV_LINK_MODE=copy uv sync` worked.
