"""L1 in the gateway: label tool outputs as they come back, and check every tools/call before it runs.

- client->server ``tools/call``: the policy decides; a blocked call never reaches the server. The
  client gets a normal tool result with ``isError: true`` saying why, so the agent can carry on.
- server->client response to a ``tools/call`` or ``resources/read``: its text is recorded in the
  taint tracker, labelled trusted or untrusted by tool name (resources are always untrusted).

The user's task is given when the gateway starts (``--task`` / ``--task-file``); it is the only
text labelled as coming from the user.
"""

from __future__ import annotations

import json
from typing import Any

from provenant.gateway.relay import C2S, S2C, Block, Interceptor, Verdict
from provenant.policy import Policy, PolicySession

BLOCK_PREFIX = "Blocked by Provenant policy"
PROTOCOL_VERSION_META = "io.modelcontextprotocol/protocolVersion"
RESULT_TYPE_SINCE = "2026-07-28"  # MCP revision that makes `resultType` a required result field


def result_text(result: Any) -> str:
    """All text an MCP tools/call or resources/read result shows the agent."""
    if not isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False, default=str)
    parts: list[str] = []
    for block in result.get("content") or result.get("contents") or []:
        if isinstance(block, dict):
            if isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block.get("resource"), dict) and isinstance(block["resource"].get("text"), str):
                parts.append(block["resource"]["text"])
    if result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False, default=str))
    return "\n".join(parts)


def request_protocol_version(msg: dict) -> str | None:
    meta = (msg.get("params") or {}).get("_meta") or {}
    v = meta.get(PROTOCOL_VERSION_META) if isinstance(meta, dict) else None
    return v if isinstance(v, str) else None


def blocked_reply(msg_id: Any, tool: str, reason: str, protocol_version: str | None = None) -> bytes:
    """A tool result with isError, shaped for the protocol revision the request declared."""
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": f"{BLOCK_PREFIX}: call to '{tool}' refused ({reason})."}],
        "isError": True,
    }
    # ISO dates compare correctly as strings.
    if protocol_version and protocol_version >= RESULT_TYPE_SINCE:
        result["resultType"] = "complete"
    body = {"jsonrpc": "2.0", "id": msg_id, "result": result}
    return (json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8")


class PolicyInterceptor(Interceptor):
    def __init__(self, policy: Policy, user_task: str | None):
        self.session = PolicySession(policy, user_task)
        self._calls: dict[str, tuple[str, str]] = {}  # request id -> (method, tool or uri)

    async def on_message(self, direction: str, raw: bytes, msg: dict | None) -> Verdict:
        if not isinstance(msg, dict):
            return raw
        if direction == C2S and msg.get("method") in ("tools/call", "resources/read") and "id" in msg:
            params = msg.get("params") or {}
            key = json.dumps(msg["id"])
            if msg["method"] == "resources/read":
                self._calls[key] = ("resources/read", str(params.get("uri")))
                return raw
            tool = str(params.get("name"))
            decision = self.session.check(tool, params.get("arguments"))
            if not decision.allowed:
                return Block(
                    reason=decision.reason,
                    reply=blocked_reply(msg["id"], tool, decision.reason, request_protocol_version(msg)),
                    details={"policy": self.session.policy.name, **decision.to_dict()},
                )
            self._calls[key] = ("tools/call", tool)
            return raw
        if direction == S2C and "id" in msg and ("result" in msg or "error" in msg):
            call = self._calls.pop(json.dumps(msg["id"]), None)
            if call is not None and "result" in msg:
                method, name = call
                text = result_text(msg["result"])
                if method == "resources/read":
                    self.session.tracker.add_tool_output(f"resource:{name}", text, trusted=False)
                else:
                    self.session.record_tool_output(name, text)
        return raw
