"""Short names for the things the assistant talks about.

A UUID costs a small model ~25 tokens and it copies them badly. Every
course, source, passage, deadline and note the assistant sees gets a short
handle instead (c1, s4, p2, a3, n1), valid for the thread: a handle shown in
one reply still names the same passage in the next turn's "read p2".
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Literal
from uuid import UUID

Kind = Literal["course", "source", "passage", "assessment", "note"]
PREFIX: dict[Kind, str] = {
    "course": "c",
    "source": "s",
    "passage": "p",
    "assessment": "a",
    "note": "n",
}
_KIND_BY_PREFIX = {prefix: kind for kind, prefix in PREFIX.items()}
REF_RE = re.compile(r"\b([cspan])(\d{1,3})\b")
# Passages a reply cites, written by the model as [p3] or [p3, p5].
CITED_RE = re.compile(r"\[(p\d{1,3}(?:\s*,\s*p\d{1,3})*)\]")


@dataclass(frozen=True)
class Passage:
    """A passage the assistant read: enough to cite it and to open it."""

    chunk_id: UUID
    course_id: UUID
    course_name: str
    source_id: UUID
    filename: str
    label: str
    text: str

    def as_json(self) -> dict[str, Any]:
        return {
            key: str(value) if isinstance(value, UUID) else value
            for key, value in asdict(self).items()
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Passage:
        return cls(
            chunk_id=UUID(str(raw["chunk_id"])),
            course_id=UUID(str(raw["course_id"])),
            course_name=str(raw.get("course_name", "")),
            source_id=UUID(str(raw["source_id"])),
            filename=str(raw.get("filename", "")),
            label=str(raw.get("label", "")),
            text=str(raw.get("text", "")),
        )


class Handles:
    def __init__(self) -> None:
        self._values: dict[str, Any] = {}
        self._refs: dict[tuple[Kind, Any], str] = {}
        self._next: dict[Kind, int] = dict.fromkeys(PREFIX, 0)

    def add(self, kind: Kind, key: Any, value: Any) -> str:
        """The handle for `key`, minting the next one for a new key."""
        ref = self._refs.get((kind, key))
        if ref is None:
            self._next[kind] += 1
            ref = f"{PREFIX[kind]}{self._next[kind]}"
            self._refs[(kind, key)] = ref
        self._values[ref] = value
        return ref

    def restore(self, ref: str, kind: Kind, key: Any, value: Any) -> None:
        """Bring back a handle from an earlier turn under its old name."""
        match = REF_RE.fullmatch(ref)
        if match is None or _KIND_BY_PREFIX[match.group(1)] != kind:
            return
        if ref in self._values or (kind, key) in self._refs:
            return
        self._values[ref] = value
        self._refs[(kind, key)] = ref
        self._next[kind] = max(self._next[kind], int(match.group(2)))

    def get(self, ref: str, kind: Kind) -> Any | None:
        cleaned = ref.strip().lower()
        match = REF_RE.fullmatch(cleaned)
        if match is None or _KIND_BY_PREFIX[match.group(1)] != kind:
            return None
        return self._values.get(cleaned)

    def kind_of(self, ref: str) -> Kind | None:
        match = REF_RE.fullmatch(ref.strip().lower())
        if match is None or ref.strip().lower() not in self._values:
            return None
        return _KIND_BY_PREFIX[match.group(1)]

    def passages(self) -> dict[str, Passage]:
        return {
            ref: value
            for ref, value in self._values.items()
            if isinstance(value, Passage)
        }
