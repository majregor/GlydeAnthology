"""The `media` command: choose, download and store each event's images.

Each event is finished and committed on its own, so a stopped run resumes with
the events that are not done, and one event's failure never stops the run.
Rejected and unselected candidates keep their metadata but no files. The
owner's approve or reject always wins.
"""

from __future__ import annotations

import hashlib
import io
import logging
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Sequence

import imagehash
from PIL import Image, PngImagePlugin

# Some large PNG maps on Commons carry more embedded text than Pillow's default
# safety limit (1 MB per text chunk) allows, which made them fail to open.
PngImagePlugin.MAX_TEXT_CHUNK = 64 * 1024 * 1024

from .. import db
from ..config import MediaSettings
from .base import Source
from .rules import MediaRules, assess

log = logging.getLogger(__name__)

NOT_OFFERED = "no longer offered by the source"


@dataclass
class EventPlan:
    qid: str
    title: Optional[str]
    tier: Optional[int]
    candidates: int = 0
    selected: list[dict] = field(default_factory=list)
    rejected: Counter = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)


@dataclass
class MediaResult:
    dry_run: bool = False
    processed: int = 0
    failed: int = 0
    selected: int = 0
    downloads: int = 0
    plans: list[EventPlan] = field(default_factory=list)


SVG_MIME = "image/svg+xml"
# An SVG is a drawing that Commons renders at any size, so its stated width and
# height say nothing about quality. Treat it as large enough for every size.
SVG_LONG_SIDE = 10_000


def _long_side(item: dict) -> int:
    if item.get("mime") == SVG_MIME:
        return SVG_LONG_SIDE
    return max(item.get("width") or 0, item.get("height") or 0)


def _open_rgb(data: bytes) -> Image.Image:
    """Decode an image onto a white background (for transparent PNGs)."""
    img = Image.open(io.BytesIO(data))
    img.load()
    if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
        img = img.convert("RGBA")
        return Image.alpha_composite(Image.new("RGBA", img.size, "white"), img).convert("RGB")
    return img.convert("RGB")


def _write_jpeg(data: bytes, path: Path, size: int, quality: int) -> None:
    img = _open_rgb(data)
    img.thumbnail((size, size))  # only ever shrinks
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    img.save(tmp, "JPEG", quality=quality)
    tmp.replace(path)  # a crash never leaves half a file under the final name


class _Fetcher:
    """One event's resized copies: URLs asked in batches, each file fetched once."""

    def __init__(self, sources: dict[str, Source], items: list[dict], result: MediaResult):
        self.sources = sources
        self.items = items
        self.result = result
        self._urls: dict[tuple[str, int], dict[str, str]] = {}
        self._data: dict[str, bytes] = {}

    def get(self, item: dict, size: int) -> bytes:
        name = item["source"]
        key = (name, size)
        urls = self._urls.get(key)
        if urls is None or item["file"] not in urls:
            wanted = [
                (i["file"], _long_side(i), i["original_url"] or "")
                for i in self.items
                if i["source"] == name and (i is item or not i.get("rejected_reason"))
            ]
            urls = self._urls[key] = self.sources[name].thumbnail_urls(wanted, size)
        url = urls.get(item["file"])
        if not url:
            raise ValueError(f"no resized copy offered for {item['file']}")
        if url not in self._data:
            self._data[url] = self.sources[name].download(url)
            self.result.downloads += 1
        return self._data[url]


def _store(item: dict, fetcher: _Fetcher, media_dir: Path, cfg: MediaSettings) -> None:
    """Make sure the item's three sizes are on disk, downloading what is missing."""
    digest = hashlib.sha256(f"{item['source']}|{item['file']}".encode()).hexdigest()[:20]
    paths = {}
    written: list[str] = []
    try:
        for name, size in cfg.sizes().items():
            rel = f"{item['qid']}/{digest}-{size}.jpg"
            if item.get(f"{name}_path") != rel or not (media_dir / rel).is_file():
                _write_jpeg(fetcher.get(item, size), media_dir / rel, size, cfg.jpeg_quality)
                written.append(rel)
            paths[f"{name}_path"] = rel
    except Exception:
        remove_files(media_dir, written)  # no partial sets for an item that is not stored
        raise
    item.update(paths)


def _quality(item: dict, cfg: MediaSettings) -> float:
    trust = max(5 - item["trust"], 0) / 5
    resolution = min(_long_side(item) / (2 * cfg.min_long_side), 1.0)
    return round(
        cfg.weight_trust * trust
        + cfg.weight_resolution * resolution
        + cfg.weight_near_date * bool(item["near"])
        + cfg.weight_relevance * (item.get("relevance_score") or 0.0),
        4,
    )


def _gather(
    conn: sqlite3.Connection, event: dict, sources: Sequence[Source], rules: MediaRules,
    cfg: MediaSettings, old: dict[tuple[str, str], dict], decisions: dict[tuple[str, str], str],
) -> list[dict]:
    """This run's items for an event, with what is already known about each."""
    items: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for source in sources:
        for c in source.collect(event, cfg.max_candidates)[:cfg.max_candidates]:
            key = (source.name, c.file)
            if key in seen:
                continue
            seen.add(key)
            item = assess(c, event, rules, site_name=source.site_name, later_after=cfg.later_after_years)
            item.update(qid=event["qid"], source=source.name, file=c.file)
            before = old.get(key, {})
            same = all(before.get(k) == item[k] for k in ("original_url", "width", "height"))
            # A replaced file loses its hash and its stored copies.
            for k in ("phash", *db.MEDIA_PATH_FIELDS):
                item[k] = before.get(k) if same else None
            item["relevance_score"] = before.get("relevance_score")
            if before.get("caption_edited_by") == "owner":
                item["caption"] = before["caption"]
            items.append(item)
    # Approved items stay even when the source stops offering them.
    for key, decision in decisions.items():
        if decision == "approved" and key not in seen and key in old:
            items.append({**old[key], "trust": 5, "near": False, "preferred": False})
    return items


def process_event(
    conn: sqlite3.Connection, event: dict, sources: Sequence[Source], rules: MediaRules,
    cfg: MediaSettings, media_dir: Path, result: MediaResult,
) -> tuple[EventPlan, list[str]]:
    """Decide and (unless a dry run) store one event's media.

    Returns the plan and the stored files that are no longer used. Writes to the
    database without committing.
    """
    dry_run = result.dry_run
    qid = event["qid"]
    plan = EventPlan(qid, event.get("title"), event.get("tier"))
    old = {(m["source"], m["file"]): m for m in db.media_for(conn, qid)}
    decisions = db.media_decisions(conn, qid)
    items = _gather(conn, event, sources, rules, cfg, old, decisions)
    plan.candidates = len(items)

    approved: list[dict] = []
    acceptable: list[dict] = []
    for item in items:
        item["low_resolution"] = int(_long_side(item) < cfg.min_long_side)
        item["quality_score"] = _quality(item, cfg)
        decision = decisions.get((item["source"], item["file"]))
        if decision == "approved":
            item["rejected_reason"] = None
            approved.append(item)
        elif decision == "rejected":
            item["rejected_reason"] = db.OWNER_REJECTED
        elif not item["rejected_reason"]:
            acceptable.append(item)

    # Small images only count when nothing larger exists (MC-3).
    if any(not i["low_resolution"] for i in [*approved, *acceptable]):
        for item in acceptable:
            if item["low_resolution"]:
                item["rejected_reason"] = f"low resolution: {_long_side(item)} px, larger images exist"
        acceptable = [i for i in acceptable if not i["rejected_reason"]]

    fetcher = _Fetcher({s.name: s for s in sources}, items, result)
    unusable: list[dict] = []

    # Near-duplicates (MC-4): the owner's picks first, then the largest.
    kept: list[tuple[dict, imagehash.ImageHash]] = []
    order = sorted(acceptable, key=lambda i: (-i["width"] * i["height"], i["trust"], i["file"]))
    for item in [*approved, *order]:
        if not item.get("phash") and not dry_run:
            try:
                item["phash"] = str(imagehash.phash(_open_rgb(fetcher.get(item, cfg.thumbnail_size))))
            except Exception as exc:  # one bad file does not cost the event its other images
                plan.errors.append(f"{item['file']}: {exc}")
                unusable.append(item)
                continue
        if not item.get("phash"):
            continue  # a dry run downloads nothing, so new files cannot be compared
        value = imagehash.hex_to_hash(item["phash"])
        twin = next((k for k, h in kept if h - value <= cfg.duplicate_distance), None)
        if twin is not None and item not in approved:
            item["rejected_reason"] = f"near-duplicate of {twin['file']}"
        else:
            kept.append((item, value))

    # Selection (MC-11): best first, preferring prehistoric evidence (MC-12) and variety.
    keep = cfg.keep_tier1 if event.get("tier") == 1 else cfg.keep_other
    pool = [i for i in acceptable if not i["rejected_reason"] and i not in unusable]
    selected: list[dict] = []
    for item in approved:
        selected.append(item)
        if not dry_run and item not in unusable:
            try:
                _store(item, fetcher, media_dir, cfg)
            except Exception as exc:
                plan.errors.append(f"{item['file']}: {exc}")
    while pool and len(selected) < keep:
        types = Counter(i["type"] for i in selected)
        best = max(pool, key=lambda i: (
            i["preferred"], i["quality_score"] - cfg.variety_penalty * types[i["type"]], -i["trust"]))
        pool.remove(best)
        if not dry_run:
            try:
                _store(best, fetcher, media_dir, cfg)
            except Exception as exc:  # the next best takes its place
                plan.errors.append(f"{best['file']}: {exc}")
                continue
        selected.append(best)

    for item in items:
        if item in selected:
            item["status"] = "selected"
        else:
            item["status"] = "rejected" if item["rejected_reason"] else "candidate"
            item.update(dict.fromkeys(db.MEDIA_PATH_FIELDS))
        if item["rejected_reason"]:
            plan.rejected[item["rejected_reason"]] += 1
    plan.selected = selected

    if dry_run:
        return plan, []

    new_paths: set[str] = set()
    for item in items:
        item["id"] = db.upsert_media(conn, {k: item[k] for k in db.MEDIA_COLUMNS if k in item})
        new_paths.update(item[f] for f in db.MEDIA_PATH_FIELDS if item.get(f))
    offered = {(i["source"], i["file"]) for i in items}
    for key, row in old.items():
        if key not in offered and decisions.get(key) is None:
            db.upsert_media(conn, {
                "qid": qid, "source": key[0], "file": key[1], "status": "rejected",
                "rejected_reason": NOT_OFFERED, **dict.fromkeys(db.MEDIA_PATH_FIELDS),
            })
    stale = [row[f] for row in old.values() for f in db.MEDIA_PATH_FIELDS if row[f] and row[f] not in new_paths]
    return plan, stale


def remove_files(media_dir: Path, paths: Sequence[Optional[str]]) -> None:
    for rel in paths:
        if rel:
            (media_dir / rel).unlink(missing_ok=True)


def override(conn: sqlite3.Connection, media_id: int, decision: Optional[str], media_dir: Path | str) -> dict:
    """Apply the owner's decision, commit, and delete files the item no longer keeps."""
    before = db.set_media_override(conn, media_id, decision)
    conn.commit()
    if decision != "approved":
        remove_files(Path(media_dir), [before[f] for f in db.MEDIA_PATH_FIELDS])
    return before


def pending_events(
    conn: sqlite3.Connection, cfg: MediaSettings, *, tiers: Optional[Sequence[int]] = None,
    redo: Optional[Sequence[str]] = None, refresh: bool = False,
) -> list[dict]:
    """The events a run should process, most important first."""
    if redo:
        wanted = list(dict.fromkeys(redo))
        found = db.iter_events(conn, f"qid IN ({','.join('?' * len(wanted))})", wanted)
        missing = set(wanted) - {e["qid"] for e in found}
        if missing:
            raise ValueError(f"unknown events: {', '.join(sorted(missing))}")
        return found
    state = {r["qid"]: r["status"] for r in conn.execute("SELECT qid, status FROM media_events")}
    chosen = set(tiers or cfg.tiers)
    events = db.iter_events(
        conn, f"excluded_reason IS NULL AND status IN ({','.join('?' * len(cfg.statuses))})", cfg.statuses
    )
    out = [
        e for e in events
        # Events left queued by an interrupted run or an owner decision come back
        # even outside the default tiers.
        if (e["tier"] in chosen or (tiers is None and state.get(e["qid"]) == "pending"))
        and (refresh or state.get(e["qid"]) != "done")
    ]
    return sorted(out, key=lambda e: (e["tier"] or 9, -(e["rank_score"] or 0), e["qid"]))


def run_media(
    conn: sqlite3.Connection,
    sources: Sequence[Source],
    rules: MediaRules,
    cfg: MediaSettings,
    media_dir: Path | str,
    *,
    limit: Optional[int] = None,
    tiers: Optional[Sequence[int]] = None,
    redo: Optional[Sequence[str]] = None,
    refresh: bool = False,
    dry_run: bool = False,
    progress: Callable[[str], None] = lambda msg: log.info(msg),
) -> MediaResult:
    media_dir = Path(media_dir)
    events = pending_events(conn, cfg, tiers=tiers, redo=redo, refresh=refresh)
    if (redo or refresh) and not dry_run:
        # Queued first, so a stopped run carries on with the rest next time.
        for e in events:
            db.mark_media_event(conn, e["qid"], "pending")
        conn.commit()
    if limit is not None:
        events = events[:max(limit, 0)]

    result = MediaResult(dry_run=dry_run)
    batch = max(cfg.batch_size, 1)
    for n, event in enumerate(events):
        if n % batch == 0:
            for source in sources:
                source.prepare(events[n:n + batch])
        qid = event["qid"]
        try:
            plan, stale = process_event(conn, event, sources, rules, cfg, media_dir, result)
            if not dry_run:
                error = "; ".join(plan.errors)[:1000] or None
                db.mark_media_event(conn, qid, "failed" if error else "done", error)
                conn.commit()
                remove_files(media_dir, stale)
        except Exception as exc:  # one event's failure never stops the run
            conn.rollback()
            plan = EventPlan(qid, event.get("title"), event.get("tier"), errors=[str(exc)])
            if not dry_run:
                db.mark_media_event(conn, qid, "failed", str(exc)[:1000])
                conn.commit()
        result.plans.append(plan)
        result.processed += 1
        result.selected += len(plan.selected)
        if plan.errors:
            result.failed += 1
            progress(f"{qid}: failed: {'; '.join(plan.errors)[:300]}")
        else:
            progress(f"{qid}: {len(plan.selected)} of {plan.candidates} candidates selected")
    return result


# --- report -------------------------------------------------------------------

def media_report(conn: sqlite3.Connection, cfg: MediaSettings) -> dict:
    with_media = db.events_with_media(conn)
    tiers: dict[int, dict[str, int]] = {t: {"with_media": 0, "without_media": 0} for t in sorted(cfg.tiers)}
    for e in db.iter_events(conn, "excluded_reason IS NULL AND status != 'rejected' AND tier IS NOT NULL"):
        has = e["qid"] in with_media
        if e["status"] not in cfg.statuses or (e["tier"] not in cfg.tiers and not has):
            continue
        row = tiers.setdefault(e["tier"], {"with_media": 0, "without_media": 0})
        row["with_media" if has else "without_media"] += 1
    types: Counter = Counter()
    licenses: Counter = Counter()
    reasons: Counter = Counter()
    sensitive = {"selected": 0, "all_items": 0}
    for r in conn.execute("SELECT type, license, rejected_reason, sensitive, status, full_path FROM media"):
        sensitive["all_items"] += r["sensitive"]
        if r["status"] == "selected" and r["full_path"]:
            types[r["type"]] += 1
            licenses[r["license"] or "none stated"] += 1
            sensitive["selected"] += r["sensitive"]
        elif r["status"] == "rejected":
            reason = r["rejected_reason"] or "unknown"
            for group in ("near-duplicate", "low resolution"):
                if reason.startswith(group):
                    reason = group
            reasons[reason] += 1
    failed = [dict(r) for r in conn.execute(
        "SELECT qid, error FROM media_events WHERE status = 'failed' ORDER BY qid")]
    return {
        "tiers": tiers,
        "types": dict(types.most_common()),
        "licenses": dict(licenses.most_common()),
        "rejections": dict(reasons.most_common()),
        "sensitive": sensitive,
        "failed_events": failed,
    }


def render_report(report: dict) -> str:
    out = ["Events by tier:"]
    for tier, row in sorted(report["tiers"].items()):
        out.append(f"  Tier {tier}: {row['with_media']} with media, {row['without_media']} without")
    for key, title in (("types", "Selected items by type"), ("licenses", "Selected items by license"),
                       ("rejections", "Rejections by reason")):
        out.append(f"{title}:")
        out += [f"  {name}: {n}" for name, n in report[key].items()] or ["  none"]
    s = report["sensitive"]
    out.append(f"Sensitive: {s['selected']} selected items ({s['all_items']} of all items)")
    out.append(f"Failed events: {len(report['failed_events'])}")
    out += [f"  {f['qid']}: {(f['error'] or '')[:200]}" for f in report["failed_events"]]
    return "\n".join(out)
