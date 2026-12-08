"""Export to JSON: per-era files for the app, and a full backup (NF-5)."""

from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from pathlib import Path
from urllib.parse import quote

from . import db
from .dates import ERAS, era_of
from .media.rules import media_caption

PUBLISHED = ("auto_approved", "approved")
BACKUP_TABLES = ("events", "discovery_records", "manual_overrides", "runs", "run_slices", "run_candidates", "review_queue",
                 "media", "media_overrides", "media_events", "texts", "text_events", "text_calls", "links")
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
    "media": "SELECT * FROM media",
    "media_overrides": "SELECT * FROM media_overrides",
    "media_events": "SELECT * FROM media_events",
    "texts": "SELECT * FROM texts",
    "text_events": "SELECT * FROM text_events",
    "text_calls": "SELECT * FROM text_calls",
    "links": "SELECT * FROM links",
}
MAX_LINKS = 5


def _date(e: dict, prefix: str) -> dict | None:
    if e.get(f"{prefix}_year") is None:
        return None
    return {p: e.get(f"{prefix}_{p}") for p in ("year", "month", "day", "precision")}


def base_links(e: dict) -> list[dict]:
    links = [{"title": "Wikidata", "url": f"https://www.wikidata.org/wiki/{e['qid']}", "kind": "encyclopedia"}]
    if e.get("enwiki_title"):
        slug = quote(e["enwiki_title"].replace(" ", "_"), safe="")
        links.insert(0, {"title": "Wikipedia", "url": f"https://en.wikipedia.org/wiki/{slug}", "kind": "encyclopedia"})
    return links


def public_text(text: dict | None) -> dict:
    """The text fields of an exported event; empty when nothing is drafted."""
    t = text or {}
    return {
        "summary": t.get("summary") or None,
        "caption": t.get("caption") or None,
        "text_status": t.get("status"),
        "contested": bool(t.get("contested")),
        "needs_check": t.get("needs_check"),
        "credit": t.get("credit"),
        "sources": t.get("sources") or [],
    }


def public_event(e: dict, channels: list[str], more_links: list[dict] = ()) -> dict:
    links = base_links(e)
    for link in more_links:
        if len(links) < MAX_LINKS and link["url"] not in {x["url"] for x in links}:
            links.append({k: link[k] for k in ("title", "url", "kind")})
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


def public_media(m: dict, media_dir: Path, out_dir: Path) -> dict:
    def relative(stored: str) -> str:
        return Path(os.path.relpath((media_dir / stored).resolve(), out_dir.resolve())).as_posix()

    return {
        "type": m["type"],
        "files": {size: relative(m[f"{size}_path"]) for size in ("thumbnail", "medium", "full")},
        "width": m["width"],
        "height": m["height"],
        "date_made": None if m["made_year"] is None else {
            p: m[f"made_{p}"] for p in ("year", "month", "day", "precision")
        },
        "depiction_label": m["depiction_label"],
        "license": m["license"],
        "license_url": m["license_url"],
        "author": m["author"],
        "attribution": m["attribution"],
        "source_url": m["source_url"],
        "sensitive": bool(m["sensitive"]),
        "caption": m["caption"] or media_caption(m["description"], m["depiction_label"], m["attribution"]),
    }


def _media_by_event(conn: sqlite3.Connection, media_dir: Path, out_dir: Path) -> dict[str, list[dict]]:
    """Selected and owner-approved items that have files, best first."""
    out: dict[str, list[dict]] = {}
    for r in conn.execute(
        "SELECT * FROM media WHERE status = 'selected' AND thumbnail_path IS NOT NULL "
        "AND medium_path IS NOT NULL AND full_path IS NOT NULL ORDER BY qid, quality_score DESC, id"
    ):
        out.setdefault(r["qid"], []).append(public_media(dict(r), media_dir, out_dir))
    return out


def export_app(
    conn: sqlite3.Connection,
    out_dir: Path | str,
    *,
    include_unreviewed: bool = False,
    media_dir: Path | str | None = None,
) -> dict:
    """Write index.json and eras/<era>.json. Returns the index.

    File paths in each event's `media` list are relative to `out_dir`. Without
    a `media_dir` the lists are empty.
    """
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

    media = _media_by_event(conn, Path(media_dir), out) if media_dir is not None else {}

    more_links: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT * FROM links WHERE origin != 'base' ORDER BY qid, origin != 'owner', position, url"):
        more_links.setdefault(r["qid"], []).append(dict(r))

    by_era: dict[str, list[dict]] = {slug: [] for slug, *_ in ERAS}
    periods = []
    for e in events:
        pe = public_event(e, channels.get(e["qid"], []), more_links.get(e["qid"], []))
        pe.update(public_text(db.text_for(conn, e["qid"])))
        pe["media"] = media.get(e["qid"], [])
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
