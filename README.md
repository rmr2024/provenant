# Provenant

**A cost-aware firewall for AI agents.** Provenant is a drop-in security gateway that sits between an
AI agent and its tools (via the [Model Context Protocol](https://modelcontextprotocol.io), MCP) and
stops prompt-injection attacks from turning the agent against its user.

> Status: week 1 of 12. Only the pass-through gateway and the AgentDojo baseline harness exist.
> Layers L0–L3 below are the plan, not working code.

## Thesis

**A learned detector should cut cost, not serve as the security boundary.** Published adaptive attacks
have broken every detector-only defense tested so far, so Provenant puts a deterministic policy layer
underneath the detector. If the classifier is beaten, that should cost efficiency, not security, and
the evaluation measures exactly how much.

## Four layers, cheapest first

| Layer | What it does | Role |
|---|---|---|
| **L0 Manifest guard** | SHA-256 pins every tool's name, description and schema; a changed hash (rug pull) disables the tool until a human re-approves it | Catches poisoned or silently changed tools |
| **L1 Taint and policy engine** | Labels every value by where it came from; blocks high-risk calls (send, pay, delete, share) whose arguments trace back to untrusted data or fall outside the user's task | **The security floor.** Deterministic: the attacker cannot talk it out of anything |
| **L2 Provenant-Scan** | Small fine-tuned DeBERTa-v3 classifier that screens untrusted text in milliseconds and redacts injected spans | Cuts false alarms and cost |
| **L3 Judge** | Large-LLM check, called only for the uncertain cases (target ≤15% of calls) | Rarely paid for |

## Evaluation discipline

- AgentDojo **workspace** and **travel** are dev; **banking** and **slack** are test and run once,
  after a dated `method-freeze` git tag.
- Every number is reported with its n and a 95% confidence interval.
- Adaptive attackers (LLM loop, score-guided search, human red team) as well as fixed attacks.
- Errors are reported four ways; defense claims quote the conservative view.

The full rules are in [CONTRIBUTING.md](CONTRIBUTING.md).

## Quick start

```bash
uv sync --extra dev --extra eval   # Python 3.12
uv run pytest                  # offline tests, no network or LLM calls

# pass-through gateway in front of any stdio MCP server
uv run provenant gateway --audit-log logs/session.audit.jsonl -- python path/to/server.py
```

The week-1 AgentDojo baseline is in [`eval/`](eval/) and [`reports/`](reports/); decisions and
surprises are in [`docs/DEVLOG.md`](docs/DEVLOG.md).

## License

Free for individuals, research, non-profits and small businesses: use Provenant under the
PolyForm Noncommercial License 1.0.0 or the PolyForm Small Business License 1.0.0, at your option
(see [LICENSE](LICENSE)). Larger organisations need a commercial licence: see
[COMMERCIAL.md](COMMERCIAL.md). Third-party code: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Commits before this licence change were released under the MIT License; that grant still applies
to those versions.
