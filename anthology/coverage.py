"""Coverage report: event counts by era x region and era x domain.

Thin cells (fewer events than `thin_cell_min`) are flagged so later
gap-filling channels (D5, D6) know where to look, and the PRD's starting
coverage targets are checked against the current tiers.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from . import db
from .config import Settings
from .dates import ERAS, era_of

UNKNOWN_REGION = "Unknown"
UNASSIGNED_DOMAIN = "unassigned"


def _active(conn: sqlite3.Connection) -> list[dict]:
    """Events that passed the exclusion list and were not rejected."""
    return [e for e in db.iter_events(conn) if not e["excluded_reason"] and e["status"] != "rejected"]


def _regions(settings: Settings) -> list[str]:
    out: list[str] = []
    for name in settings.regions.values():
        if name not in out:
            out.append(name)
    if settings.global_region and settings.global_region not in out:
        out.append(settings.global_region)  # its own column; not a continent
    return out


def _grid(events: list[dict], columns: list[str], extra: str, key) -> dict[str, dict[str, int]]:
    grid = {slug: {c: 0 for c in [*columns, extra]} for slug, *_ in ERAS}
    for e in events:
        if e["start_year"] is None:
            continue
        row = grid[era_of(e["start_year"])]
        for col in key(e):
            row[col if col in row else extra] += 1
    return grid


def _thin(grid: dict[str, dict[str, int]], name: str, columns: list[str], minimum: int) -> list[dict]:
    return [
        {"grid": name, "era": era, "column": col, "count": grid[era][col]}
        for era in grid for col in columns
        if grid[era][col] < minimum
    ]


def _share(n: int, total: int) -> Optional[float]:
    return round(n / total, 4) if total else None


def coverage_report(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    cfg = settings.coverage
    events = _active(conn)
    regions = _regions(settings)
    domains = list(settings.domains)
    inhabited = [r for r in regions if r not in cfg.uninhabited_regions and r != settings.global_region]

    by_region = _grid(events, regions, UNKNOWN_REGION, lambda e: e["regions"] or [UNKNOWN_REGION])
    by_domain = _grid(events, domains, UNASSIGNED_DOMAIN, lambda e: [e["primary_domain"] or UNASSIGNED_DOMAIN])
    thin = (
        _thin(by_region, "era_region", inhabited, cfg.thin_cell_min)
        + _thin(by_domain, "era_domain", domains, cfg.thin_cell_min)
    )

    tier1 = [e for e in events if e["tier"] == 1]
    tier12 = [e for e in events if e["tier"] in (1, 2)]
    targets: list[dict[str, Any]] = []

    region_counts = Counter(r for e in tier12 for r in set(e["regions"] or []))
    for r in inhabited:
        share = _share(region_counts[r], len(tier12))
        targets.append({
            "id": f"region_share:{r}",
            "description": f"{r} has at least {cfg.min_region_share_tier12:.0%} of Tier 1 and 2 events",
            "target": cfg.min_region_share_tier12,
            "actual": share,
            "count": region_counts[r],
            "met": None if share is None else share >= cfg.min_region_share_tier12,
        })

    early = sum(1 for e in tier1 if e["start_year"] is not None and e["start_year"] < cfg.early_before_year)
    share = _share(early, len(tier1))
    targets.append({
        "id": "early_share_tier1",
        "description": f"Events before {cfg.early_before_year} make up at least {cfg.min_early_share_tier1:.0%} of Tier 1",
        "target": cfg.min_early_share_tier1,
        "actual": share,
        "count": early,
        "met": None if share is None else share >= cfg.min_early_share_tier1,
    })

    domain_counts = Counter(e["primary_domain"] for e in tier1)
    for d in domains:
        targets.append({
            "id": f"domain_tier1:{d}",
            "description": f"{settings.domains[d]} has at least {cfg.min_domain_tier1} Tier 1 events",
            "target": cfg.min_domain_tier1,
            "actual": domain_counts[d],
            "count": domain_counts[d],
            "met": domain_counts[d] >= cfg.min_domain_tier1 if tier1 else None,
        })

    with_media = db.events_with_media(conn)
    approved = [e for e in events if e["status"] in ("approved", "auto_approved")]
    covered = sum(1 for e in approved if e["qid"] in with_media)
    share = _share(covered, len(approved))
    tier1_missing = sum(1 for e in tier1 if e["qid"] not in with_media)
    targets.append({
        "id": "media",
        "description": f"{cfg.min_media_share:.0%} of approved events and every Tier 1 event have approved media",
        "target": cfg.min_media_share,
        "actual": share,
        "count": covered,
        "tier1_without_media": tier1_missing,
        "met": None if not (approved or tier1) else (
            (share is None or covered / len(approved) >= cfg.min_media_share) and tier1_missing == 0
        ),
        "note": f"{covered} of {len(approved)} approved events have media; "
                f"{tier1_missing} of {len(tier1)} Tier 1 events have none",
    })

    return {
        "generated_at": db.now(),
        "totals": {
            "events": len(events),
            "undated": sum(1 for e in events if e["start_year"] is None),
            "tier1": len(tier1),
            "tier2": sum(1 for e in events if e["tier"] == 2),
        },
        "thin_cell_min": cfg.thin_cell_min,
        "eras": [{"slug": slug, "label": label} for slug, label, *_ in ERAS],
        "regions": regions,
        "domains": domains,
        "era_region": by_region,
        "era_domain": by_domain,
        "thin_cells": thin,
        "targets": targets,
        "targets_missed": [t["id"] for t in targets if t["met"] is False],
    }


def _table(grid: dict[str, dict[str, int]], columns: list[str], flagged: list[str], minimum: int) -> list[str]:
    lines = ["| Era | " + " | ".join(columns) + " |", "| --- |" + " ---: |" * len(columns)]
    for era, row in grid.items():
        cells = [f"{row[c]}*" if c in flagged and row[c] < minimum else str(row[c]) for c in columns]
        lines.append(f"| {era} | " + " | ".join(cells) + " |")
    return lines


def render_markdown(report: dict[str, Any], settings: Settings) -> str:
    cfg = settings.coverage
    regions = report["regions"]
    domains = report["domains"]
    inhabited = [r for r in regions if r not in cfg.uninhabited_regions and r != settings.global_region]
    t = report["totals"]
    out = [
        "# Coverage report",
        "",
        f"Generated {report['generated_at']}. {t['events']} events ({t['tier1']} Tier 1, {t['tier2']} Tier 2, "
        f"{t['undated']} undated). Cells marked * have fewer than {report['thin_cell_min']} events.",
        "",
        "## Era x region",
        "",
        *_table(report["era_region"], [*regions, UNKNOWN_REGION], inhabited, report["thin_cell_min"]),
        "",
        "## Era x domain",
        "",
        *_table(report["era_domain"], [*domains, UNASSIGNED_DOMAIN], domains, report["thin_cell_min"]),
        "",
        "## Targets",
        "",
    ]
    for tgt in report["targets"]:
        mark = {True: "met", False: "MISSED", None: "n/a"}[tgt["met"]]
        actual = tgt["actual"]
        if isinstance(actual, float):
            actual = f"{actual:.1%}"
        note = f" ({tgt['note']})" if tgt.get("note") else ""
        out.append(f"- [{mark}] {tgt['description']}: {actual if actual is not None else '-'}{note}")
    out.append("")
    return "\n".join(out)


def write_coverage(conn: sqlite3.Connection, settings: Settings, out_dir: Path | str | None = None) -> tuple[Path, dict]:
    """Write coverage.json and coverage.md; return the JSON path and the report."""
    report = coverage_report(conn, settings)
    d = Path(out_dir) if out_dir else settings.report_dir
    d.mkdir(parents=True, exist_ok=True)
    path = d / "coverage.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    (d / "coverage.md").write_text(render_markdown(report, settings))
    return path, report
