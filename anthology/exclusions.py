"""Owner-editable exclusion list (PRD ED-4): include broadly, then drop noise."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional


def _qid_entries(raw: dict, key: str, path: Path | str) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in raw.get(key, []):
        qid = str(entry["qid"]).strip()
        if not re.fullmatch(r"Q\d+", qid):
            raise ValueError(f"{path}: not a Wikidata class QID: {qid!r}")
        out[qid] = entry.get("label", qid)
    return out


@dataclass
class ExclusionList:
    classes: dict[str, str] = field(default_factory=dict)  # QID -> label
    patterns: list[tuple[re.Pattern[str], str]] = field(default_factory=list)
    keep: dict[str, str] = field(default_factory=dict)  # QID -> label

    @classmethod
    def load(cls, path: Path | str) -> "ExclusionList":
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        classes = _qid_entries(raw, "class", path)
        keep = _qid_entries(raw, "keep", path)
        patterns = []
        for entry in raw.get("title_pattern", []):
            try:
                rx = re.compile(entry["pattern"], re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"{path}: bad title_pattern {entry['pattern']!r}: {exc}") from exc
            patterns.append((rx, entry.get("label", entry["pattern"])))
        return cls(classes=classes, patterns=patterns, keep=keep)

    def reason(
        self,
        classes: Iterable[str],
        title: Optional[str],
        ancestors: Optional[Callable[[str], list[str]]] = None,
    ) -> Optional[str]:
        """Why an item is excluded, or None if it is kept.

        With `ancestors` (class QID -> its superclasses, nearest first), a class
        is also excluded when one of its superclasses is listed. A class that
        is, or descends from, a [[keep]] class is never excluded.
        """
        for qid in classes:
            chain = [qid, *(ancestors(qid) if ancestors else [])]
            if any(c in self.keep for c in chain):
                continue
            for c in chain:
                if c in self.classes:
                    if c == qid:
                        return f"excluded class {qid} ({self.classes[qid]})"
                    return f"excluded class {c} ({self.classes[c]}) via subclass {qid}"
        if title:
            for rx, label in self.patterns:
                if rx.search(title):
                    return f"excluded title pattern ({label})"
        return None
