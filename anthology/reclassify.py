"""Re-apply exclusions, class mappings and region rules to stored events.

Uses the Wikidata class hierarchy, so a rule on a class also covers its
subclasses. Events with manual overrides are left alone, and the hierarchy
and country lookups are cached in the database, so a second run makes no
network requests. With `dry_run` nothing is written.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import Callable

from . import db
from .config import Settings
from .exclusions import ExclusionList
from .hierarchy import ClassHierarchy, CountryLookup
from .wikidata import JsonClient, class_infos_for, domains_for, regions_for, KIND_PRIORITY

log = logging.getLogger(__name__)


@dataclass
class ReclassifyResult:
    events: int = 0
    skipped_overrides: int = 0
    excluded: int = 0
    unexcluded: int = 0
    kind_changed: int = 0
    domain_changed: int = 0
    region_changed: int = 0
    changed: int = 0  # events with at least one change
    requests: int = 0
    dry_run: bool = False
    examples: list[str] = field(default_factory=list)


def reclassify(
    conn: sqlite3.Connection,
    client: JsonClient,
    settings: Settings,
    exclusions: ExclusionList,
    *,
    dry_run: bool = False,
    refresh_countries: bool = False,
    progress: Callable[[str], None] = lambda msg: log.info(msg),
) -> ReclassifyResult:
    result = ReclassifyResult(dry_run=dry_run)
    persist = not dry_run
    batch = max(settings.sweep.detail_batch_size, 1)
    hierarchy = ClassHierarchy(conn, persist=persist, batch_size=batch)
    lookup = CountryLookup(conn, persist=persist, batch_size=batch)

    overridden = {r["qid"] for r in conn.execute("SELECT DISTINCT qid FROM manual_overrides")}
    rows = [r for r in conn.execute("SELECT * FROM events ORDER BY qid") if r["qid"] not in overridden]
    result.events = len(rows)
    result.skipped_overrides = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] - len(rows)

    classes_of = {r["qid"]: json.loads(r["classes"] or "[]") for r in rows}
    used = sorted({c for cs in classes_of.values() for c in cs})
    progress(f"fetching the class hierarchy for {len(used)} classes")
    hierarchy.ensure(client, used)

    # Countries: only needed for events that have no region yet, or only the
    # global region (a later lookup may still place them). With
    # refresh_countries, events whose earlier lookup found nothing are asked
    # again, for example after the lookup learned new properties.
    glob = settings.global_region

    def no_region(r) -> bool:
        regs = json.loads(r["regions"] or "[]")
        return not regs or bool(glob and regs == [glob])

    # Excluded events are skipped: no point looking up where noise happened.
    need_region = [r for r in rows if no_region(r) and not r["excluded_reason"]]
    unknown = [
        r["qid"] for r in need_region
        if r["countries"] is None or (refresh_countries and json.loads(r["countries"]) == [])
    ]
    if unknown:
        progress(f"looking up countries for {len(unknown)} events")
        lookup.ensure_event_countries(client, unknown)
    countries_of: dict[str, list[str]] = {}
    for r in need_region:
        q = r["qid"]
        if q in lookup.event_countries:
            countries_of[q] = lookup.event_countries[q]
        elif r["countries"] is not None:
            countries_of[q] = json.loads(r["countries"])
        else:
            countries_of[q] = []
    lookup.ensure_continents(client, {c for cs in countries_of.values() for c in cs})

    ancestors = hierarchy.ancestors
    for r in rows:
        qid = r["qid"]
        classes = classes_of[qid]
        updates: dict[str, object] = {}

        reason = exclusions.reason(classes, r["title"], ancestors)
        old_reason = r["excluded_reason"]
        if reason is not None and reason != old_reason:
            updates["excluded_reason"] = reason
            result.excluded += 1
        elif reason is None and old_reason and old_reason.startswith("excluded "):
            updates["excluded_reason"] = None
            result.unexcluded += 1

        infos = class_infos_for(classes, settings, ancestors)
        kind = next((k for k in KIND_PRIORITY if any(ci.kind == k for ci in infos)), None)
        if kind is not None:
            has_end = r["end_year"] is not None and (
                (r["end_year"], r["end_month"], r["end_day"]) != (r["start_year"], r["start_month"], r["start_day"])
            )
            if kind == "moment" and has_end:
                kind = "process"
            if kind != r["kind"]:
                updates["kind"] = kind
                result.kind_changed += 1

        if r["start_year"] is not None:
            domains = domains_for(infos, r["start_year"], settings)
            primary = domains[0] if domains else None
            secondary = domains[1:]
            if domains and (primary != r["primary_domain"] or secondary != json.loads(r["secondary_domains"] or "[]")):
                updates["primary_domain"] = primary
                updates["secondary_domains"] = json.dumps(secondary)
                result.domain_changed += 1

        if qid in countries_of:
            regions = regions_for([], countries_of[qid], settings, lookup.continents)
            # Nothing on Wikidata says where it happened: no country, origin,
            # jurisdiction, location or coordinates. Treat it as global.
            if not regions and glob and not countries_of[qid] and r["lat"] is None:
                regions = [glob]
            if regions and regions != json.loads(r["regions"] or "[]"):
                updates["regions"] = json.dumps(regions)
                result.region_changed += 1

        if updates:
            result.changed += 1
            if len(result.examples) < 10:
                result.examples.append(f"{qid} {r['title']}: {', '.join(sorted(updates))}")
            if persist:
                sets = ", ".join(f"{k} = ?" for k in updates)
                conn.execute(
                    f"UPDATE events SET {sets}, updated_at = ? WHERE qid = ?",
                    [*updates.values(), db.now(), qid],
                )

    if persist:
        conn.commit()
    result.requests = hierarchy.requests + lookup.requests
    return result
