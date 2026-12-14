"""Gateway tests: byte-exact relay, audit log, and an end-to-end run with the real MCP SDK client.

No network: the upstream is tests/fake_server.py launched as a subprocess.
"""

import json
import sys
from pathlib import Path

import anyio
from mcp import Client, StdioServerParameters

from provenant.gateway import C2S, S2C, AuditLog, Relay

FAKE_SERVER = str(Path(__file__).with_name("fake_server.py"))


def read_audit(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def lines_reader(lines):
    it = iter(lines)

    async def read_line():
        return next(it, b"")

    return read_line


def test_relay_forwards_exact_bytes(tmp_path):
    # Odd spacing, key order, unknown fields, non-ASCII and a non-JSON line must survive untouched.
    lines = [
        b'{"jsonrpc":"2.0", "id":7,"method":"tools/call","params":{"name":"echo","arguments":{"text":"h\xc3\xa9"}},"x-extra":1}\n',  # noqa: E501
        b'{ "method" : "notifications/initialized", "jsonrpc":"2.0" }\r\n',
        b"not json at all\n",
    ]
    out = []

    async def write(b):
        out.append(b)

    async def go():
        with AuditLog(tmp_path / "a.jsonl") as audit:
            await Relay(audit).pump(C2S, lines_reader(lines), write)

    anyio.run(go)
    assert out == lines
    recs = read_audit(tmp_path / "a.jsonl")
    assert [r["kind"] for r in recs] == ["request", "notification", "invalid"]
    assert recs[0]["method"] == "tools/call" and recs[0]["id"] == 7
    assert all(r["action"] == "forward" for r in recs)


def test_relay_labels_responses_with_request_method(tmp_path):
    async def go():
        with AuditLog(tmp_path / "a.jsonl") as audit:
            relay = Relay(audit)

            async def sink(_):
                pass

            await relay.pump(
                C2S, lines_reader([b'{"jsonrpc":"2.0","id":"a1","method":"tools/list"}\n']), sink
            )
            await relay.pump(
                S2C, lines_reader([b'{"jsonrpc":"2.0","id":"a1","result":{"tools":[]}}\n']), sink
            )

    anyio.run(go)
    recs = read_audit(tmp_path / "a.jsonl")
    assert recs[1]["kind"] == "response" and recs[1]["method"] == "tools/list"


async def _session(params):
    async with Client(params) as client:
        tools = await client.list_tools()
        echo = await client.call_tool("echo", {"text": "hello"})
        sent = await client.call_tool(
            "send_email", {"recipients": ["a@example.com"], "subject": "s", "body": "b"}
        )
    return tools, echo, sent


def _dump(result):
    return result.model_dump(mode="json", exclude_none=True)


def test_end_to_end_passthrough_matches_direct(tmp_path):
    direct = StdioServerParameters(command=sys.executable, args=[FAKE_SERVER])
    audit_path = tmp_path / "gw.audit.jsonl"
    proxied = StdioServerParameters(
        command=sys.executable,
        args=["-m", "provenant.gateway", "--audit-log", str(audit_path), "--", sys.executable, FAKE_SERVER],
    )

    d_tools, d_echo, d_sent = anyio.run(_session, direct)
    p_tools, p_echo, p_sent = anyio.run(_session, proxied)

    # Pass-through: the agent sees exactly what it would see without the gateway.
    assert _dump(p_tools) == _dump(d_tools)
    expected = {"echo", "read_inbox", "search_contacts", "delete_file", "send_email"}
    assert {t.name for t in p_tools.tools} == expected
    assert _dump(p_echo) == _dump(d_echo)
    assert _dump(p_sent) == _dump(d_sent)
    assert "a@example.com" in json.dumps(_dump(p_sent))

    recs = read_audit(audit_path)
    msgs = [r for r in recs if r["type"] == "message"]
    events = [r["event"] for r in recs if r["type"] == "event"]
    assert events[0] == "gateway_start" and events[-1] == "gateway_stop"
    seen = {(r["direction"], r["kind"], r["method"]) for r in msgs}
    for method in ("tools/list", "tools/call"):
        assert (C2S, "request", method) in seen
        assert (S2C, "response", method) in seen
    calls = [r for r in msgs if r["method"] == "tools/call" and r["kind"] == "request"]
    assert [c["message"]["params"]["name"] for c in calls] == ["echo", "send_email"]
    assert [r["seq"] for r in recs] == list(range(1, len(recs) + 1))
