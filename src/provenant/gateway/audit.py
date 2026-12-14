"""Append-only JSONL audit log of every relayed message.

Week 1: plain append-only JSONL with a SHA-256 of each raw message. Hash-chaining and HMAC
signatures (proposal, audit layer) come later in `provenant.audit`.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class AuditLog:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = None
        self.seq = 0

    def __enter__(self) -> AuditLog:
        # "a": the gateway never rewrites or truncates earlier entries.
        self._f = open(self.path, "a", encoding="utf-8", newline="\n")  # noqa: SIM115
        return self

    def __exit__(self, *exc) -> None:
        if self._f:
            self._f.close()
            self._f = None

    def _write(self, record: dict[str, Any]) -> None:
        self.seq += 1
        record = {"seq": self.seq, "ts": datetime.now(UTC).isoformat(timespec="microseconds"), **record}
        self._f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        self._f.flush()

    def append(self, *, direction, kind, method, msg_id, raw: bytes, msg, action, **extra) -> None:
        """One relayed message. `extra` (e.g. a block's `reason` and `policy`) is added when not None."""
        self._write(
            {
                "type": "message",
                "direction": direction,
                "kind": kind,
                "method": method,
                "id": msg_id,
                "action": action,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "message": msg if msg is not None else raw.decode("utf-8", "replace"),
                **{k: v for k, v in extra.items() if v is not None},
            }
        )

    def event(self, name: str, **fields) -> None:
        self._write({"type": "event", "event": name, **fields})
