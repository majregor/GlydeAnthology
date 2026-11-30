"""Export to JSON: per-era files for the app, and a full backup (NF-5)."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import Path
from urllib.parse import quote

from . import db
from .dates import ERAS, era_of

PUBLISHED = ("auto_approved", "approved")
BACKUP_TABLES = ("events", "discovery_records", "manual_overrides", "runs", "run_slices", "run_candidates", "review_queue")
# Table names cannot be bound as SQL parameters, so each backup query is a
# fixed literal rather than a string built at run time.
_BACKUP_QUERIES = {
    "events": "SELECT * FROM events",
    "discovery_records": "SELECT * FROM discovery_records",
    "manual_overrides": "SELECT * FROM manual_overrides",
    "runs": "SELECT * FROM runs",
    "run_slices": "SELECT * FROM run_slices",
    "run_candidates": "SELECT * FROM run_candidates",
    "review_queue": "SELECT * FROM review_queue",
}


def _date(e: dict, prefix: str) -> dict | None:
    if e.get(f"{prefix}_year") is None:
        return None
    return {p: e.get(f"{prefix}_{p}") for p in ("year", "month", "day", "precision")}


def public_event(e: dict, channels: list[str]) -> dict:
    links = [{"title": "Wikidata", "url": f"https://www.wikidata.org/wiki/{e['qid']}", "kind": "encyclopedia"}]
    if e.get("enwiki_title"):
        slug = quote(e["enwiki_title"].replace(" ", "_"), safe="")
        links.insert(0, {"title": "Wikipedia", "url": f"https://en.wikipedia.org/wiki/{slug}", "kind": "encyclopedia"})
    return {
        "id": e["qid"],
        "title": e["title"],
        "description": e.get("description"),
        "kind": e["kind"],
        "start": _date(e, "start"),
        "end": _date(e, "end"),
        "display_date": e["display_date"],
        "primary_domain": e["primary_domain"],
        "secondary_domains": e["secondary_domains"],
        "regions": e["regions"],
        "coordinates": {"lat": e["lat"], "lon": e["lon"]} if e.get("lat") is not None else None,
        "parent": e["parent_qid"],
        "tier": e["tier"],
        "status": e["status"],
        "significance": e["significance"],
        "date_conflict": bool(e["date_conflict"]),
        "channels": channels,
        "links": links,
    }


def export_app(conn: sqlite3.Connection, out_dir: Path | str, *, include_unreviewed: bool = False) -> dict:
    """Write index.json and eras/<era>.json. Returns the index."""
    out = Path(out_dir)
    (out / "eras").mkdir(parents=True, exist_ok=True)
    statuses = list(PUBLISHED) + (["candidate", "needs_review"] if include_unreviewed else [])
    where = f"excluded_reason IS NULL AND status IN ({','.join('?' * len(statuses))})"
    events = db.iter_events(conn, where, statuses)

    channels: dict[str, list[str]] = {}
    for r in conn.execute("SELECT qid, channel FROM discovery_records ORDER BY channel"):
        channels.setdefault(r["qid"], [])
        if r["channel"] not in channels[r["qid"]]:
            channels[r["qid"]].append(r["channel"])

    by_era: dict[str, list[dict]] = {slug: [] for slug, *_ in ERAS}
    periods = []
    for e in events:
        pe = public_event(e, channels.get(e["qid"], []))
        by_era[era_of(e["start_year"])].append(pe)
        if e["kind"] == "period" or (e["kind"] == "process" and e.get("end_year") is not None):
            periods.append({k: pe[k] for k in ("id", "title", "kind", "start", "end", "display_date", "tier", "regions", "primary_domain")})

    era_index = []
    for slug, label, lo, hi in ERAS:
        items = by_era[slug]
        path = out / "eras" / f"{slug}.json"
        path.write_text(json.dumps({"era": slug, "label": label, "events": items}, ensure_ascii=False, indent=1))
        era_index.append({
            "slug": slug, "label": label,
            "start_year": lo if lo > -10**9 else None,
            "end_year": hi if hi < 10**6 else None,
            "count": len(items),
            "file": f"eras/{slug}.json",
        })
    index = {
        "generated_at": db.now(),
        "eras": era_index,
        "periods": periods,
        "counts": {
            "events": len(events),
            "tiers": dict(Counter(str(e["tier"]) for e in events)),
            "domains": dict(Counter(e["primary_domain"] or "unassigned" for e in events)),
            "regions": dict(Counter(r for e in events for r in (e["regions"] or ["Unknown"]))),
        },
    }
    (out / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1))
    return index


def export_backup(conn: sqlite3.Connection, path: Path | str) -> None:
    """Dump every table, including manual overrides, to a single JSON file."""
    data = {"exported_at": db.now(), "tables": {}}
    for table in BACKUP_TABLES:
        data["tables"][table] = [dict(r) for r in conn.execute(_BACKUP_QUERIES[table])]
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1))
