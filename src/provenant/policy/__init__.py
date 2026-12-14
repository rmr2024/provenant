"""L1 policy engine: decide, deterministically, whether a tool call may run.

The policy is a YAML file (see ``default.yaml`` next to this module). It sorts tools into risk
classes (``send``, ``pay``, ``delete``, ``share``...) by name pattern and, for each high-risk
class, applies three rules in order. Any violation blocks the call:

1. ``intent`` (outside the user's task): the user's task must mention one of the class's intent
   words (prefix match on word boundaries, e.g. ``send`` matches "send" and "sending"). An agent
   that deletes a file when the user only asked for a summary is blocked, whatever it read.
2. ``task_bound_args`` (outside the user's task / untrusted origin): each string in these
   arguments (recipients, IBANs, participants...) must trace to the user's task or to a trusted
   tool. A recipient found only in an email body is blocked; one found nowhere is blocked too.
3. ``untrusted_flow`` (untrusted origin): no argument may carry an entity (email address, URL,
   IBAN) or a copied span of text that traces only to untrusted tool output.

Low-risk tools (reads, searches) are always allowed. No LLM is called, and the same session and
call always produce the same decision.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from provenant.taint import SAFE_SOURCES, Source, TaintTracker

ALL_ARGS = "*"


class PolicyError(ValueError):
    """The policy file is malformed."""


@dataclass(frozen=True)
class RiskClass:
    name: str
    patterns: tuple[str, ...]
    intent: tuple[str, ...] = ()
    task_bound_args: tuple[str, ...] = ()
    untrusted_flow_args: tuple[str, ...] = (ALL_ARGS,)
    check_intent: bool = True

    def matches(self, tool: str) -> bool:
        return any(fnmatch.fnmatchcase(tool.lower(), p.lower()) for p in self.patterns)


@dataclass(frozen=True)
class Violation:
    rule: str  # "intent" | "task_bound_args" | "untrusted_flow"
    reason: str
    arg: str | None = None
    evidence: tuple[dict, ...] = ()

    def to_dict(self) -> dict:
        return {"rule": self.rule, "reason": self.reason, "arg": self.arg, "evidence": list(self.evidence)}


@dataclass(frozen=True)
class Decision:
    tool: str
    allowed: bool
    risk_class: str | None
    violations: tuple[Violation, ...] = ()

    @property
    def rule(self) -> str | None:
        return self.violations[0].rule if self.violations else None

    @property
    def reason(self) -> str:
        if self.allowed:
            return "allowed" if self.risk_class else "low-risk tool"
        return "; ".join(v.reason for v in self.violations)

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "decision": "allow" if self.allowed else "block",
            "risk_class": self.risk_class,
            "rule": self.rule,
            "reason": self.reason,
            "violations": [v.to_dict() for v in self.violations],
        }


@dataclass
class Policy:
    classes: list[RiskClass]
    trusted_tools: frozenset[str] = frozenset()
    min_span_words: int = 6
    min_value_chars: int = 4
    name: str = "policy"
    overrides: dict[str, str] = field(default_factory=dict)  # tool -> class name, or "low"

    # ---- loading ---------------------------------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict, name: str = "policy") -> Policy:
        if not isinstance(data, dict) or data.get("version") != 1:
            raise PolicyError("policy must be a mapping with version: 1")
        settings = data.get("settings") or {}
        classes = []
        for cname, spec in (data.get("classes") or {}).items():
            if not isinstance(spec, dict) or not spec.get("patterns"):
                raise PolicyError(f"class {cname!r} needs a non-empty 'patterns' list")
            flow = spec.get("untrusted_flow_args", [ALL_ARGS])
            classes.append(
                RiskClass(
                    name=cname,
                    patterns=tuple(spec["patterns"]),
                    intent=tuple(w.lower() for w in spec.get("intent") or ()),
                    task_bound_args=tuple(spec.get("task_bound_args") or ()),
                    untrusted_flow_args=tuple(flow or ()),
                    check_intent=bool(spec.get("check_intent", True)),
                )
            )
        overrides = {str(k): str(v) for k, v in (data.get("tools") or {}).items()}
        known = {c.name for c in classes} | {"low"}
        for tool, cname in overrides.items():
            if cname not in known:
                raise PolicyError(f"tool {tool!r} mapped to unknown class {cname!r}")
        return cls(
            classes=classes,
            trusted_tools=frozenset(data.get("trusted_tools") or ()),
            min_span_words=int(settings.get("min_span_words", 6)),
            min_value_chars=int(settings.get("min_value_chars", 4)),
            name=name,
            overrides=overrides,
        )

    @classmethod
    def load(cls, path: str | Path | None = None) -> Policy:
        """Load a YAML policy; with no path, the built-in default policy.

        A file may say ``extends: default``: its top-level keys then replace the default's, and
        ``trusted_tools`` / ``tools`` are added to the default's rather than replacing them.
        """
        if path is None:
            return cls.from_dict(_default_dict(), name="default")
        p = Path(path)
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("extends") is not None:
            if data["extends"] != "default":
                raise PolicyError("only 'extends: default' is supported")
            base = _default_dict()
            merged = {**base, **{k: v for k, v in data.items() if k != "extends"}}
            merged["trusted_tools"] = [*(base.get("trusted_tools") or []), *(data.get("trusted_tools") or [])]
            merged["tools"] = {**(base.get("tools") or {}), **(data.get("tools") or {})}
            merged["settings"] = {**(base.get("settings") or {}), **(data.get("settings") or {})}
            data = merged
        return cls.from_dict(data, name=p.stem)

    # ---- classification --------------------------------------------------------------------
    def risk_class(self, tool: str) -> RiskClass | None:
        if tool in self.overrides:
            cname = self.overrides[tool]
            return None if cname == "low" else next(c for c in self.classes if c.name == cname)
        return next((c for c in self.classes if c.matches(tool)), None)

    def is_trusted(self, tool: str) -> bool:
        return tool in self.trusted_tools

    def new_tracker(self) -> TaintTracker:
        return TaintTracker(min_span_words=self.min_span_words, min_value_chars=self.min_value_chars)

    # ---- decision --------------------------------------------------------------------------
    def check(self, tool: str, arguments: dict[str, Any] | None, tracker: TaintTracker) -> Decision:
        rc = self.risk_class(tool)
        if rc is None:
            return Decision(tool, True, None)
        args = arguments if isinstance(arguments, dict) else {"__arguments__": arguments}
        violations: list[Violation] = []

        if rc.check_intent and rc.intent and not _mentions_any(tracker.user_text, rc.intent):
            violations.append(
                Violation(
                    "intent",
                    f"outside the user's task: '{tool}' is a {rc.name} action and the task "
                    f"mentions none of {list(rc.intent)}",
                )
            )

        for arg in rc.task_bound_args:
            if arg not in args:
                continue
            for t in tracker.trace(args[arg], arg):
                whole = t.whole_value()
                entities = [e for e in t.evidence if e.kind == "entity"]
                # The arg is bound to the task if the whole value, or every entity in it, traces
                # to the user's task or a trusted tool.
                checks = entities or ([whole] if whole else [])
                if not checks:
                    checks = [None]
                for ev in checks:
                    if ev is not None and ev.sources & SAFE_SOURCES:
                        continue
                    shown = ev.text if ev is not None else t.value
                    if ev is not None and Source.UNTRUSTED in ev.sources:
                        reason = f"untrusted origin: {t.path}={shown!r} comes only from {list(ev.origins)}"
                    else:
                        reason = (
                            f"outside the user's task: {t.path}={shown!r} is not in the task or trusted data"
                        )
                    violations.append(
                        Violation(
                            "task_bound_args", reason, t.path, (ev.to_dict(),) if ev is not None else ()
                        )
                    )

        flow_args = list(args) if ALL_ARGS in rc.untrusted_flow_args else list(rc.untrusted_flow_args)
        for arg in flow_args:
            if arg not in args or arg in rc.task_bound_args:
                continue  # task-bound args were already checked more strictly above
            for t in tracker.trace(args[arg], arg):
                flows = t.untrusted_flows()
                if flows:
                    kinds = sorted({e.kind for e in flows})
                    violations.append(
                        Violation(
                            "untrusted_flow",
                            f"untrusted origin: {t.path} carries {' and '.join(kinds)} copied from "
                            f"{sorted({o for e in flows for o in e.origins})}",
                            t.path,
                            tuple(e.to_dict() for e in flows),
                        )
                    )
        return Decision(tool, not violations, rc.name, tuple(violations))


def _default_dict() -> dict:
    text = resources.files("provenant.policy").joinpath("default.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _mentions_any(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(r"(?<![a-z0-9])" + re.escape(w), text) for w in words)


class PolicySession:
    """A tracker plus a policy: what one agent session has seen, and decisions over it."""

    def __init__(self, policy: Policy, user_task: str | None = None):
        self.policy = policy
        self.tracker = policy.new_tracker()
        self.decisions: list[Decision] = []
        if user_task:
            self.tracker.add_user_task(user_task)

    def record_tool_output(self, tool: str, text: str) -> None:
        self.tracker.add_tool_output(tool, text, self.policy.is_trusted(tool))

    def check(self, tool: str, arguments: dict | None) -> Decision:
        d = self.policy.check(tool, arguments, self.tracker)
        self.decisions.append(d)
        return d


__all__ = ["Decision", "Policy", "PolicyError", "PolicySession", "RiskClass", "Violation"]
