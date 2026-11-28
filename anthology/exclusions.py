"""Owner-editable exclusion list (PRD ED-4): include broadly, then drop noise."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional


@dataclass
class ExclusionList:
    classes: dict[str, str] = field(default_factory=dict)  # QID -> label
    patterns: list[tuple[re.Pattern[str], str]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | str) -> "ExclusionList":
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
        classes: dict[str, str] = {}
        for entry in raw.get("class", []):
            qid = str(entry["qid"]).strip()
            if not re.fullmatch(r"Q\d+", qid):
                raise ValueError(f"{path}: not a Wikidata class QID: {qid!r}")
            classes[qid] = entry.get("label", qid)
        patterns = []
        for entry in raw.get("title_pattern", []):
            try:
                rx = re.compile(entry["pattern"], re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"{path}: bad title_pattern {entry['pattern']!r}: {exc}") from exc
            patterns.append((rx, entry.get("label", entry["pattern"])))
        return cls(classes=classes, patterns=patterns)

    def reason(self, classes: Iterable[str], title: Optional[str]) -> Optional[str]:
        """Why an item is excluded, or None if it is kept."""
        for qid in classes:
            if qid in self.classes:
                return f"excluded class {qid} ({self.classes[qid]})"
        if title:
            for rx, label in self.patterns:
                if rx.search(title):
                    return f"excluded title pattern ({label})"
        return None
