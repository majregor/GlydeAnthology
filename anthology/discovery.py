"""Editorial discovery channels D2-D4.

- D2: events linked from Wikipedia "Timeline of ..." articles and from year
  and century pages.
- D3: Wikipedia Vital Articles (levels 4 and 5), limited to the topic pages
  listed in config/discovery.toml.
- D4: curated seed lists in config/seeds.toml (titles, Wikidata IDs, or the
  links on a reference page such as a UNESCO list).

Every candidate is resolved to a Wikidata ID (ED-1); titles that do not
resolve go to the review queue. Resolved items are fetched and filtered
exactly like the D1 sweep, then upserted, so re-runs never duplicate events
(ED-2) and each list that names an event is recorded (ED-3). Each list is
one "slice" of the run: a list that fails is recorded and the run moves on
(ED-7), and an interrupted run resumes after the lists it finished (NF-2).
"""

from __future__ import annotations

import logging
import re
import sqlite3
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import db
from .config import Settings
from .exclusions import ExclusionList
from .wikidata import CHANNEL as CHANNEL_SWEEP, JsonClient, build_record, fetch_items
from .wikipedia import page_links, resolve_titles

log = logging.getLogger(__name__)

CHANNEL_TIMELINES = "D2"
CHANNEL_VITAL = "D3"
CHANNEL_SEEDS = "D4"

QID_RE = re.compile(r"Q\d+")
STORED = ("new", "changed", "unchanged")


@dataclass
class Source:
    """One list a channel reads: its links, titles and IDs are candidates."""
    key: str
    pages: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)
    qids: list[str] = field(default_factory=list)


@dataclass
class DiscoveryConfig:
    timeline_pages: list[str] = field(default_factory=list)
    timeline_sections: list[str] = field(default_factory=list)
    year_range: Optional[tuple[int, int]] = None
    year_sections: list[str] = field(default_factory=list)
    century_range: Optional[tuple[int, int]] = None
    century_sections: list[str] = field(default_factory=list)
    vital: list[tuple[int, str]] = field(default_factory=list)
    skip_patterns: list[re.Pattern[str]] = field(default_factory=list)
    seeds: list[Source] = field(default_factory=list)


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def _range(raw: Optional[dict], name: str) -> Optional[tuple[int, int]]:
    if not raw:
        return None
    lo, hi = int(raw["from"]), int(raw["to"])
    if hi < lo:
        raise ValueError(f"discovery.toml: {name} range ends before it starts")
    return lo, hi


def load_discovery_config(config_dir: Path | str) -> DiscoveryConfig:
    """Read config/discovery.toml (D2, D3) and config/seeds.toml (D4)."""
    cdir = Path(config_dir)
    raw = _read(cdir / "discovery.toml")
    tl = raw.get("timelines", {})
    years = raw.get("year_pages", {})
    cents = raw.get("century_pages", {})
    cfg = DiscoveryConfig(
        timeline_pages=list(tl.get("pages", [])),
        timeline_sections=list(tl.get("sections", [])),
        year_range=_range(years, "year_pages") if years.get("enabled", True) and years else None,
        year_sections=list(years.get("sections", [])),
        century_range=_range(cents, "century_pages") if cents.get("enabled", True) and cents else None,
        century_sections=list(cents.get("sections", [])),
    )
    for entry in raw.get("vital", {}).get("pages", []):
        level = int(entry["level"])
        cfg.vital.append((level, str(entry["page"])))
    for pattern in raw.get("skip_titles", {}).get("patterns", []):
        try:
            cfg.skip_patterns.append(re.compile(pattern, re.IGNORECASE))
        except re.error as exc:
            raise ValueError(f"discovery.toml: bad skip pattern {pattern!r}: {exc}") from exc

    seeds = _read(cdir / "seeds.toml")
    names: set[str] = set()
    for entry in seeds.get("list", []):
        name = str(entry.get("name", "")).strip()
        if not name:
            raise ValueError("seeds.toml: every [[list]] needs a name")
        if name in names:
            raise ValueError(f"seeds.toml: duplicate list name {name!r}")
        names.add(name)
        qids = [str(q).strip() for q in entry.get("qids", [])]
        bad = [q for q in qids if not QID_RE.fullmatch(q)]
        if bad:
            raise ValueError(f"seeds.toml: {name}: not Wikidata IDs: {bad}")
        cfg.seeds.append(Source(
            key=f"seed list: {name}",
            pages=list(entry.get("pages", [])),
            sections=list(entry.get("sections", [])),
            titles=list(entry.get("titles", [])),
            qids=qids,
        ))
    return cfg


# --- sources per channel -------------------------------------------------------

def year_title(year: int) -> str:
    """English Wikipedia title of an astronomical year's page (0 is 1 BC)."""
    if year <= 0:
        return f"{1 - year} BC"
    if year < 100:
        return f"AD {year}"
    return str(year)


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def century_title(century: int) -> str:
    """Title of a century page; negative numbers are BC (-5 is the 5th century BC)."""
    if century == 0:
        raise ValueError("there is no century 0")
    if century < 0:
        return f"{_ordinal(-century)} century BC"
    return f"{_ordinal(century)} century"


def timeline_sources(cfg: DiscoveryConfig) -> list[Source]:
    """D2: timeline articles, then century pages, then year pages."""
    out = [Source(key=f"timeline: {p}", pages=[p], sections=cfg.timeline_sections) for p in cfg.timeline_pages]
    if cfg.century_range:
        lo, hi = cfg.century_range
        for c in range(lo, hi + 1):
            if c == 0:
                continue
            title = century_title(c)
            out.append(Source(key=f"century page: {title}", pages=[title], sections=cfg.century_sections))
    if cfg.year_range:
        lo, hi = cfg.year_range
        for y in range(lo, hi + 1):
            title = year_title(y)
            out.append(Source(key=f"year page: {title}", pages=[title], sections=cfg.year_sections))
    return out


def vital_sources(cfg: DiscoveryConfig) -> list[Source]:
    """D3: one source per Vital Articles page; the level is part of the name."""
    return [Source(key=f"vital level {level}: {page}", pages=[page]) for level, page in cfg.vital]


def seed_sources(cfg: DiscoveryConfig) -> list[Source]:
    """D4: one source per curated list."""
    return list(cfg.seeds)


# --- running a channel -------------------------------------------------------

@dataclass
class ChannelResult:
    channel: str
    run_id: int
    resumed: bool
    sources_done: int = 0
    sources_failed: int = 0
    candidates: int = 0
    unresolved: int = 0


def _unique(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def run_channel(
    conn: sqlite3.Connection,
    client: JsonClient,
    settings: Settings,
    exclusions: ExclusionList,
    channel: str,
    sources: list[Source],
    *,
    skip_patterns: Iterable[re.Pattern[str]] = (),
    resume: bool = True,
    progress: Callable[[str], None] = lambda msg: log.info(msg),
) -> ChannelResult:
    """Resolve, fetch, filter and store every candidate from `sources`."""
    run_id, resumed = db.start_run(conn, channel, resume=resume)
    result = ChannelResult(channel=channel, run_id=run_id, resumed=resumed)
    skip = list(skip_patterns)
    batch_size = max(settings.sweep.detail_batch_size, 1)

    # qid -> True if stored, False if rejected, for candidates already handled
    # in this run (including before an interruption).
    handled: dict[str, bool] = {
        r["qid"]: r["outcome"] in STORED
        for r in conn.execute(
            "SELECT qid, outcome FROM run_candidates WHERE run_id = ? AND channel = ?", (run_id, channel)
        )
    }
    title_cache: dict[str, Optional[str]] = {}

    def fail(src: Source, message: str) -> None:
        progress(f"{src.key}: failed: {message}")
        db.mark_slice(conn, run_id, src.key, "failed", message)
        conn.commit()
        result.sources_failed += 1

    for src in sources:
        if db.slice_status(conn, run_id, src.key) == "done":
            result.sources_done += 1
            continue

        linked: list[str] = []
        try:
            for page in src.pages:
                linked.extend(page_links(client, page, src.sections or None))
        except Exception as exc:  # one failed list never stops the run
            fail(src, str(exc))
            continue
        # Skip patterns drop navigation links (dates, other lists); titles the
        # owner named explicitly are always kept.
        titles = _unique([*src.titles, *(t for t in linked if not any(rx.search(t) for rx in skip))])

        todo = [t for t in titles if t not in title_cache]
        try:
            title_cache.update(resolve_titles(client, todo))
        except Exception as exc:
            fail(src, f"resolving titles: {exc}")
            continue

        qids = list(src.qids)
        for t in titles:
            qid = title_cache.get(t)
            if qid:
                db.resolve_queued(conn, channel=channel, source=src.key, title=t)
                qids.append(qid)
            else:
                db.queue_unresolved(conn, channel=channel, source=src.key, title=t,
                                    reason="no Wikidata item for this title", run_id=run_id)
                result.unresolved += 1
        qids = _unique(qids)

        for qid in qids:
            if handled.get(qid):
                db.add_discovery_record(conn, qid, channel=channel, source=src.key)
        fresh = [q for q in qids if q not in handled]
        failed = False
        for i in range(0, len(fresh), batch_size):
            batch = fresh[i:i + batch_size]
            try:
                items = fetch_items(client, batch)
            except Exception as exc:
                fail(src, f"details: {exc}")
                failed = True
                break
            for qid in batch:
                item = items.get(qid)
                if item is None:
                    db.record_candidate(conn, run_id, channel, qid, None, "rejected", "no details returned")
                    handled[qid] = False
                    continue
                reason = exclusions.reason(item.classes, item.title)
                record = None
                if reason is None:
                    record, reason = build_record(item, settings)
                if record is None:
                    # Only the D1 sweep decides whether an event it found is
                    # excluded; an editorial list never flags a D1 event.
                    if CHANNEL_SWEEP not in db.channels_for(conn, qid):
                        db.mark_excluded(conn, qid, reason or "rejected")
                    db.record_candidate(conn, run_id, channel, qid, item.title, "rejected", reason)
                    handled[qid] = False
                else:
                    db.upsert_event(conn, record, channel=channel, source=src.key, run_id=run_id)
                    handled[qid] = True
                result.candidates += 1
            conn.commit()
        if failed:
            continue
        db.mark_slice(conn, run_id, src.key, "done")
        conn.commit()
        result.sources_done += 1
        progress(f"{src.key}: {len(qids)} candidates, {len(titles) - sum(1 for t in titles if title_cache.get(t))} unresolved")

    db.finish_run(conn, run_id, "finished_with_errors" if result.sources_failed else "finished")
    return result


def run_timelines(conn, client, settings, exclusions, cfg: DiscoveryConfig, **kw) -> ChannelResult:
    return run_channel(conn, client, settings, exclusions, CHANNEL_TIMELINES, timeline_sources(cfg),
                       skip_patterns=cfg.skip_patterns, **kw)


def run_vital(conn, client, settings, exclusions, cfg: DiscoveryConfig, **kw) -> ChannelResult:
    return run_channel(conn, client, settings, exclusions, CHANNEL_VITAL, vital_sources(cfg),
                       skip_patterns=cfg.skip_patterns, **kw)


def run_seeds(conn, client, settings, exclusions, cfg: DiscoveryConfig, **kw) -> ChannelResult:
    return run_channel(conn, client, settings, exclusions, CHANNEL_SEEDS, seed_sources(cfg),
                       skip_patterns=cfg.skip_patterns, **kw)
