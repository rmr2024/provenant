"""Message-level MCP relay over stdio.

The agent (MCP client) launches Provenant instead of the real tool server. Provenant launches the
real server as a subprocess and relays newline-delimited JSON-RPC messages in both directions.

Week 1 is pure pass-through: every message is forwarded as the *exact bytes* received. A parsed
copy is used only for the audit log and for the interception hook later layers will use. Relaying
raw messages, rather than re-serialising them through the SDK's typed models, means no field or
protocol revision is ever dropped or rewritten by the gateway itself.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Awaitable, Callable, Sequence

import anyio
from anyio.abc import Process

from provenant.gateway.audit import AuditLog

C2S = "client->server"
S2C = "server->client"

ReadLine = Callable[[], Awaitable[bytes]]  # returns b"" at EOF
Write = Callable[[bytes], Awaitable[None]]


class Interceptor:
    """Hook for later layers (L0 manifest guard, L1 policy, L2 scan). Week 1: pass-through.

    Return the bytes to forward (normally `raw`, untouched), or None to drop the message.
    """

    async def on_message(self, direction: str, raw: bytes, msg: dict | None) -> bytes | None:
        return raw


def classify(msg: dict | None) -> str:
    if not isinstance(msg, dict):
        return "invalid"
    if "method" in msg:
        return "request" if "id" in msg else "notification"
    if "result" in msg or "error" in msg:
        return "response"
    return "unknown"


class Relay:
    def __init__(self, audit: AuditLog, interceptor: Interceptor | None = None):
        self.audit = audit
        self.interceptor = interceptor or Interceptor()
        # request id -> method, per direction of the *request*, to label responses
        self._pending: dict[str, dict] = {C2S: {}, S2C: {}}

    def _method_for(self, direction: str, kind: str, msg: dict | None) -> str | None:
        if not isinstance(msg, dict):
            return None
        if kind == "request":
            self._pending[direction][json.dumps(msg.get("id"))] = msg.get("method")
            return msg.get("method")
        if kind == "notification":
            return msg.get("method")
        if kind == "response":
            requester = S2C if direction == C2S else C2S
            return self._pending[requester].pop(json.dumps(msg.get("id")), None)
        return None

    async def pump(self, direction: str, read_line: ReadLine, write: Write) -> None:
        """Forward lines from `read_line` to `write` until EOF."""
        while True:
            raw = await read_line()
            if not raw:
                return
            try:
                msg = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                msg = None
            kind = classify(msg)
            method = self._method_for(direction, kind, msg)
            out = await self.interceptor.on_message(direction, raw, msg)
            self.audit.append(
                direction=direction,
                kind=kind,
                method=method,
                msg_id=msg.get("id") if isinstance(msg, dict) else None,
                raw=raw,
                msg=msg,
                action="forward" if out == raw else ("drop" if out is None else "modify"),
            )
            if out is not None:
                await write(out)


async def run_stdio_gateway(
    upstream_cmd: Sequence[str],
    audit_path: str,
    interceptor: Interceptor | None = None,
) -> int:
    """Serve on this process's stdin/stdout, relaying to `upstream_cmd` over its stdin/stdout."""
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    async def read_client() -> bytes:
        # A thread blocked in readline cannot be interrupted; abandon it on cancel.
        return await anyio.to_thread.run_sync(stdin.readline, abandon_on_cancel=True)

    async def write_client(data: bytes) -> None:
        stdout.write(data)
        stdout.flush()

    with AuditLog(audit_path) as audit:
        audit.event("gateway_start", upstream=list(upstream_cmd), transport="stdio")
        process: Process = await anyio.open_process(
            list(upstream_cmd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None
        )
        relay = Relay(audit, interceptor)
        up_out = _LineReader(process.stdout)

        async def write_upstream(data: bytes) -> None:
            await process.stdin.send(data)

        async with anyio.create_task_group() as tg:

            async def client_to_server() -> None:
                await relay.pump(C2S, read_client, write_upstream)
                await process.stdin.aclose()  # client hung up: let the server exit

            async def server_to_client() -> None:
                await relay.pump(S2C, up_out.readline, write_client)
                tg.cancel_scope.cancel()  # server exited: nothing left to relay

            tg.start_soon(client_to_server)
            tg.start_soon(server_to_client)

        with anyio.move_on_after(5):
            await process.wait()
        if process.returncode is None:
            process.terminate()
            await process.wait()
        audit.event("gateway_stop", upstream_returncode=process.returncode)
        return process.returncode or 0


class _LineReader:
    """Newline-delimited reads from an anyio byte stream, keeping the newline (exact bytes)."""

    def __init__(self, stream):
        self.stream = stream
        self.buf = b""

    async def readline(self) -> bytes:
        while b"\n" not in self.buf:
            try:
                chunk = await self.stream.receive()
            except (anyio.EndOfStream, anyio.ClosedResourceError, anyio.BrokenResourceError):
                rest, self.buf = self.buf, b""
                return rest
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        return line + b"\n"
