"""L0 manifest guard: pin each MCP tool's definition by hash and detect changes (rug pulls).

A tool's hash covers exactly its name, description and input schema, serialised as canonical JSON,
so key order and whitespace never change it while any edit to the text or schema does.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Literal

HASHED_FIELDS = ("name", "description", "inputSchema")
Status = Literal["new", "same", "changed"]


def tool_hash(tool: dict) -> str:
    """SHA-256 hex of the canonical JSON of {name, description, inputSchema} (missing -> null)."""
    subset = {k: tool.get(k) for k in HASHED_FIELDS}
    blob = json.dumps(subset, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ManifestStore:
    """Pinned tool hashes, stored as JSON {tool_name: hash}."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._pins: dict[str, str] = (
            json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        )

    def check(self, tool: dict) -> Status:
        """Compare a tool with its pin. Never writes."""
        pinned = self._pins.get(tool.get("name"))
        if pinned is None:
            return "new"
        return "same" if pinned == tool_hash(tool) else "changed"

    def pin(self, tool: dict) -> str:
        """Record the tool's current hash, writing the file atomically."""
        h = tool_hash(tool)
        self._pins[tool.get("name")] = h
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(self._pins, f, sort_keys=True, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return h
