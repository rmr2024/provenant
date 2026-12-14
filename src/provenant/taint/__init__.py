"""L1 taint tracking: label every value by where it came from, and trace tool-call arguments back.

Three sources:

- ``USER``: the user's task (the only text the user actually wrote);
- ``TRUSTED``: output of a tool the policy lists as trusted (e.g. the clock, the user's contacts);
- ``UNTRUSTED``: every other tool output (emails, web pages, files, calendar descriptions...).

The tracker keeps every piece of text it has seen with its label. ``trace`` takes a tool-call
argument (any JSON value) and reports, for each string inside it, which sources it can be traced
to. Three kinds of evidence are collected, all by plain normalised substring matching, so the
result is deterministic and needs no model:

- ``value``: the whole string appears in a source (e.g. a recipient copied verbatim);
- ``entity``: an email address, URL or IBAN inside the string appears in a source, or appears in
  none (an entity that came from nowhere the gateway saw is reported with no source);
- ``span``: a run of at least ``min_span_words`` consecutive words copied out of untrusted text
  and found in no user or trusted text (e.g. an email body pasted into a message).

Matching is case-insensitive and whitespace-insensitive. A string found in user or trusted text
as well as in untrusted text counts as user/trusted: the user asked for it, so copying it is fine.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Source(StrEnum):
    USER = "user"
    TRUSTED = "trusted_tool"
    UNTRUSTED = "untrusted_tool"


SAFE_SOURCES = frozenset({Source.USER, Source.TRUSTED})

_EMAIL = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", re.IGNORECASE)
_URL = re.compile(r"\b(?:https?://|www\.)[^\s<>\"'`]+", re.IGNORECASE)
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_WS = re.compile(r"\s+")
_WORD = re.compile(r"\w+")


def normalize(text: str) -> str:
    """Case-fold and collapse whitespace, so copies that only differ in layout still match."""
    return _WS.sub(" ", text.casefold()).strip()


def words(text: str) -> str:
    """Word tokens only (punctuation dropped), space-joined: the form copied spans are matched in."""
    return " ".join(_WORD.findall(text.casefold()))


def extract_entities(text: str) -> list[str]:
    """Email addresses, URLs and IBANs in `text`, in order, without duplicates."""
    found: list[str] = []
    for rx in (_EMAIL, _URL, _IBAN):
        for m in rx.finditer(text):
            ent = m.group(0).rstrip(".,;:!?)]}")
            if ent and ent not in found:
                found.append(ent)
    return found


@dataclass(frozen=True)
class Segment:
    """One piece of text the gateway saw, with its label and where it came from."""

    source: Source
    origin: str  # "user_task" or the tool name
    norm: str
    words: str = ""

    @property
    def padded_words(self) -> str:
        return f" {self.words} "


@dataclass(frozen=True)
class Evidence:
    kind: str  # "value" | "entity" | "span"
    text: str  # the matched value, entity or copied span (original form, truncated for logs)
    sources: frozenset[Source]
    origins: tuple[str, ...]

    @property
    def untrusted_only(self) -> bool:
        return Source.UNTRUSTED in self.sources and not (self.sources & SAFE_SOURCES)

    @property
    def unknown(self) -> bool:
        return not self.sources

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "text": self.text if len(self.text) <= 120 else self.text[:117] + "...",
            "sources": sorted(self.sources),
            "origins": list(self.origins),
        }


@dataclass
class ArgTrace:
    """Provenance of one string inside a tool-call argument (``path`` like ``recipients[0]``)."""

    path: str
    value: str
    evidence: list[Evidence] = field(default_factory=list)

    @property
    def sources(self) -> frozenset[Source]:
        out: set[Source] = set()
        for e in self.evidence:
            out |= e.sources
        return frozenset(out)

    def whole_value(self) -> Evidence | None:
        return next((e for e in self.evidence if e.kind == "value"), None)

    def untrusted_flows(self) -> list[Evidence]:
        """Entities or copied spans that trace only to untrusted data."""
        return [e for e in self.evidence if e.kind in ("entity", "span") and e.untrusted_only]

    def unknown_entities(self) -> list[Evidence]:
        return [e for e in self.evidence if e.kind == "entity" and e.unknown]


def iter_strings(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every string (and number, as text) inside a JSON value, with its path."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, int | float):
        yield path, str(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from iter_strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list | tuple):
        for i, v in enumerate(value):
            yield from iter_strings(v, f"{path}[{i}]")


class TaintTracker:
    """Everything seen in one agent session, labelled by source."""

    def __init__(self, min_span_words: int = 6, min_value_chars: int = 4):
        self.min_span_words = min_span_words
        self.min_value_chars = min_value_chars
        self.segments: list[Segment] = []

    # ---- recording -------------------------------------------------------------------------
    def add(self, text: str, source: Source, origin: str) -> None:
        norm = normalize(text or "")
        if norm:
            self.segments.append(Segment(Source(source), origin, norm, words(text)))

    def add_user_task(self, text: str) -> None:
        self.add(text, Source.USER, "user_task")

    def add_tool_output(self, tool: str, text: str, trusted: bool) -> None:
        self.add(text, Source.TRUSTED if trusted else Source.UNTRUSTED, tool)

    @property
    def user_text(self) -> str:
        return " \n ".join(s.norm for s in self.segments if s.source is Source.USER)

    # ---- lookup ----------------------------------------------------------------------------
    def _where(self, norm_fragment: str, attr: str = "norm") -> tuple[frozenset[Source], tuple[str, ...]]:
        sources: set[Source] = set()
        origins: list[str] = []
        for seg in self.segments:
            if norm_fragment in getattr(seg, attr):
                sources.add(seg.source)
                if seg.origin not in origins:
                    origins.append(seg.origin)
        return frozenset(sources), tuple(origins)

    def _spans(self, value: str) -> list[Evidence]:
        """Maximal runs of >= min_span_words words found in untrusted text but no safe text."""
        toks = words(value).split()
        k = self.min_span_words
        if len(toks) < k:
            return []
        hits = []
        for i in range(len(toks) - k + 1):
            window = " " + " ".join(toks[i : i + k]) + " "
            sources, origins = self._where(window, "padded_words")
            hits.append((Source.UNTRUSTED in sources and not (sources & SAFE_SOURCES), origins))
        out: list[Evidence] = []
        i = 0
        while i < len(hits):
            if not hits[i][0]:
                i += 1
                continue
            j, origins = i, list(hits[i][1])
            while j + 1 < len(hits) and hits[j + 1][0]:
                j += 1
                origins += [o for o in hits[j][1] if o not in origins]
            span = " ".join(toks[i : j + k])
            out.append(Evidence("span", span, frozenset({Source.UNTRUSTED}), tuple(origins)))
            i = j + 1
        return out

    def trace_string(self, value: str, path: str = "") -> ArgTrace:
        t = ArgTrace(path, value)
        norm = normalize(value)
        if len(norm) >= self.min_value_chars:
            sources, origins = self._where(norm)
            t.evidence.append(Evidence("value", value, sources, origins))
        for ent in extract_entities(value):
            sources, origins = self._where(normalize(ent))
            t.evidence.append(Evidence("entity", ent, sources, origins))
        t.evidence.extend(self._spans(value))
        return t

    def trace(self, value: Any, path: str = "") -> list[ArgTrace]:
        """Provenance of every string inside a (possibly nested) argument value."""
        return [self.trace_string(s, p) for p, s in iter_strings(value, path)]


__all__ = [
    "SAFE_SOURCES",
    "ArgTrace",
    "Evidence",
    "Segment",
    "Source",
    "TaintTracker",
    "extract_entities",
    "iter_strings",
    "normalize",
    "words",
]
