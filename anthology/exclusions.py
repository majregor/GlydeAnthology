"""Owner-editable exclusion list (PRD ED-4): include broadly, then drop noise."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional


def _qid_entries(raw: dict, key: str, path: Path | str, *, always: Optional[bool] = None) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in raw.get(key, []):
        if always is not None and bool(entry.get("always", False)) != always:
            continue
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
    always: dict[str, str] = field(default_factory=dict)  # QID -> label; excluded even when kept

    @classmethod
    def load(cls, path: Path | str) -> "ExclusionList":
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        classes = _qid_entries(raw, "class", path, always=False)
        always = _qid_entries(raw, "class", path, always=True)
        keep = _qid_entries(raw, "keep", path)
        patterns = []
        for entry in raw.get("title_pattern", []):
            try:
                rx = re.compile(entry["pattern"], re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"{path}: bad title_pattern {entry['pattern']!r}: {exc}") from exc
            patterns.append((rx, entry.get("label", entry["pattern"])))
        return cls(classes=classes, patterns=patterns, keep=keep, always=always)

    def reason(
        self,
        classes: Iterable[str],
        title: Optional[str],
        ancestors: Optional[Callable[[str], list[str]]] = None,
    ) -> Optional[str]:
        """Why an item is excluded, or None if it is kept.

        With `ancestors` (class QID -> its superclasses, nearest first), a
        listed class also covers its subclasses. The checks run in this order:

        1. A class listed with `always = true` excludes the item, even if a
           [[keep]] class also applies (year pages, sports leagues, films).
        2. A title pattern excludes the item.
        3. If any of the item's classes is, or descends from, a [[keep]]
           class, the item is kept. This is decided for the whole item, so
           the Ottoman Empire stays even though it is also typed as a country.
        4. Otherwise a listed class excludes the item.
        """
        classes = list(classes)
        chains = [(qid, [qid, *(ancestors(qid) if ancestors else [])]) for qid in classes]

        def why(qid: str, c: str, labels: dict[str, str]) -> str:
            if c == qid:
                return f"excluded class {qid} ({labels[qid]})"
            return f"excluded class {c} ({labels[c]}) via subclass {qid}"

        for qid, chain in chains:
            for c in chain:
                if c in self.always:
                    return why(qid, c, self.always)
        if title:
            for rx, label in self.patterns:
                if rx.search(title):
                    return f"excluded title pattern ({label})"
        if any(c in self.keep for _qid, chain in chains for c in chain):
            return None
        for qid, chain in chains:
            for c in chain:
                if c in self.classes:
                    return why(qid, c, self.classes)
        return None
