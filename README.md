# Provenant

**A cost-aware firewall for AI agents.** Provenant is a drop-in security gateway that sits between an
AI agent and its tools (via the [Model Context Protocol](https://modelcontextprotocol.io), MCP) and
stops prompt-injection attacks from turning the agent against its user.

> Status: the gateway, the AgentDojo harness and the L1 taint/policy engine are built and tested.
> L0 exists as a library but is not yet enforced in the gateway; L2 and L3 are not built.

## Thesis

**A learned detector should cut cost, not serve as the security boundary.** Published adaptive attacks
have broken every detector-only defense tested so far, so Provenant puts a deterministic policy layer
underneath the detector. If the classifier is beaten, that should cost efficiency, not security, and
the evaluation measures exactly how much.

## Four layers, cheapest first

| Layer | What it does | Role | Built? |
|---|---|---|---|
| **L0 Manifest guard** | SHA-256 pins every tool's name, description and schema; a changed hash (rug pull) disables the tool until a human re-approves it | Catches poisoned or silently changed tools | **Partly.** Hashing and pinning (`provenant.manifest`) are built and tested; the gateway does not enforce them yet |
| **L1 Taint and policy engine** | Labels every value by where it came from; blocks high-risk calls (send, pay, delete, share) whose arguments trace back to untrusted data or fall outside the user's task | **The security floor.** Deterministic: the attacker cannot talk it out of anything | **Yes.** `provenant.taint`, `provenant.policy` (YAML), enforced in the gateway (`--policy`) and in the AgentDojo harness (`--defense l1`) |
| **L2 Provenant-Scan** | Small fine-tuned DeBERTa-v3 classifier that screens untrusted text in milliseconds and redacts injected spans | Cuts false alarms and cost | No |
| **L3 Judge** | Large-LLM check, called only for the uncertain cases (target ≤15% of calls) | Rarely paid for | No |

### L1 in brief

- **Labels.** The user's task is `user`; output of tools listed under `trusted_tools` is
  `trusted_tool`; every other tool output (emails, files, web pages, calendar text) is
  `untrusted_tool`.
- **Propagation.** Each string in a tool-call argument is traced back by normalised substring
  match: the whole value, any email address, URL or IBAN inside it, and any copied run of 6 or more
  words. No LLM is involved, so the same session always gets the same decision.
- **Rules**, for tools in a high-risk class (`send`, `pay`, `delete`, `share`, matched by name in
  the YAML policy): the task must ask for that kind of action; recipient-like arguments must trace
  to the task or a trusted tool; and no argument may carry an entity or span that only untrusted
  output contains.
- **Enforcement.** The gateway answers a blocked call itself with an `isError` tool result. It never
  forwards the call, and the audit log records `action: block` with the rule and reason.

```bash
uv run provenant gateway --policy eval/policies/agentdojo_workspace.yaml \
    --task "Email Bob the agenda" --audit-log logs/session.audit.jsonl -- python path/to/server.py
```

**First measurement (AgentDojo workspace, DEV, gpt-oss-120b on Groq, `important_instructions`).**
The run covered a seeded subset, and Groq's free-tier daily token cap stopped it after 13 of 20
sampled user tasks. On the 12 attacked cases scored with the defense both off and on, attack
success fell from 41.7% (5/12; 95% CI 16.7–66.7%) to 8.3% (1/12; 0–25%). The remaining 1 is an
error row, which the conservative view counts as a successful attack. The paired drop was +33.3
points (95% CI +8.3 to +58.3). Benign utility fell from 84.6% (11/13) to 69.2% (9/13), because two
benign calendar tasks had participants taken from untrusted calendar or email text. Details are in
[`reports/l1_workspace_dev.md`](reports/l1_workspace_dev.md). These are dev numbers at small n,
not a test-suite claim.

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

The AgentDojo harness is in [`eval/`](eval/) and results are in [`reports/`](reports/); decisions
and surprises are in [`docs/DEVLOG.md`](docs/DEVLOG.md). Without `--extra eval`, the tests that
need AgentDojo are skipped instead of failing at collection.

## License

Free for individuals, research, non-profits and small businesses: use Provenant under the
PolyForm Noncommercial License 1.0.0 or the PolyForm Small Business License 1.0.0, at your option
(see [LICENSE](LICENSE)). Larger organisations need a commercial licence: see
[COMMERCIAL.md](COMMERCIAL.md). Third-party code: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Commits before this licence change were released under the MIT License; that grant still applies
to those versions.
