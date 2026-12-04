"""Channel D1: broad Wikidata sweep.

Any well-known Wikidata item with a date (point in time, start time,
inception, discovery or invention, publication) inside a time slice is a
candidate; noise is removed afterwards by the exclusion list (ED-4). Slices
are retried with backoff and split in half when they keep failing; a slice
that still fails is recorded and the run moves on (ED-7). Completed slices
are remembered so a crashed run resumes where it stopped (NF-2).
"""

from __future__ import annotations

import logging
import sqlite3
from urllib.parse import unquote
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Protocol

from . import db
from .config import ClassInfo, Settings
from .dates import (
    HistDate, dates_agree, format_range, more_precise, parse_wikidata_time, to_xsd,
)
from .exclusions import ExclusionList

log = logging.getLogger(__name__)

SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"
CHANNEL = "D1"

# Properties that date the start of an entry, in order of preference.
START_PROPS = ("P585", "P580", "P575", "P577", "P571")
# Properties that date the end of a process or period.
END_PROPS = ("P582", "P576")
CREATION_PROPS = ("P575", "P577")
KIND_PRIORITY = ("period", "creation", "process", "moment")
PREHISTORY_BEFORE = -2999  # 3000 BCE


class JsonClient(Protocol):
    def request_json(self, url: str, *, params: Optional[dict] = None,
                     form: Optional[dict] = None, accept: str = ...) -> Any: ...


def _qid(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


def _bindings(result: dict) -> list[dict[str, str]]:
    rows = []
    for b in result.get("results", {}).get("bindings", []):
        rows.append({k: v.get("value") for k, v in b.items()})
    return rows


def run_sparql(client: JsonClient, query: str) -> list[dict[str, str]]:
    result = client.request_json(
        SPARQL_ENDPOINT,
        form={"query": query, "format": "json"},
        accept="application/sparql-results+json",
    )
    return _bindings(result)


# --- queries ---------------------------------------------------------------

def slice_query(start_year: int, end_year: int, min_sitelinks: int) -> str:
    """Items dated in [start_year, end_year) with at least `min_sitelinks` sitelinks.

    The range filter sits inside each branch, after Blazegraph's rangeSafe
    hint, so the query service scans only the date range instead of every
    value of the property (otherwise even a decade times out).
    """
    lo, hi = to_xsd(start_year), to_xsd(end_year)
    branches = [
        f"{{ ?item wdt:{p} ?date . hint:Prior hint:rangeSafe true .\n"
        f'    FILTER(?date >= "{lo}"^^xsd:dateTime && ?date < "{hi}"^^xsd:dateTime) }}'
        for p in START_PROPS
    ]
    unions = "\n  UNION ".join(branches)
    return f"""SELECT DISTINCT ?item WHERE {{
  {unions}
  ?item wikibase:sitelinks ?sitelinks .
  FILTER(?sitelinks >= {int(min_sitelinks)})
}}"""


def _values(qids: Iterable[str]) -> str:
    return " ".join(f"wd:{q}" for q in qids)


def info_query(qids: list[str]) -> str:
    return f"""SELECT ?item ?itemLabel ?itemDescription ?sitelinks ?article
  (GROUP_CONCAT(DISTINCT STRAFTER(STR(?class), "entity/"); separator=" ") AS ?classes)
  (GROUP_CONCAT(DISTINCT STRAFTER(STR(?partOf), "entity/"); separator=" ") AS ?partOfs)
  (GROUP_CONCAT(DISTINCT STRAFTER(STR(?continent), "entity/"); separator=" ") AS ?continents)
  (GROUP_CONCAT(DISTINCT STRAFTER(STR(?country), "entity/"); separator=" ") AS ?countries)
  (SAMPLE(?coord) AS ?coords)
WHERE {{
  VALUES ?item {{ {_values(qids)} }}
  ?item wikibase:sitelinks ?sitelinks .
  OPTIONAL {{ ?item wdt:P31 ?class }}
  OPTIONAL {{ ?item wdt:P361 ?partOf }}
  OPTIONAL {{ {{ ?item wdt:P30 ?continent }} UNION {{ ?item wdt:P17/wdt:P30 ?continent }} }}
  OPTIONAL {{ ?item wdt:P17 ?country }}
  OPTIONAL {{ ?item wdt:P625 ?coord }}
  OPTIONAL {{ ?article schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}}
GROUP BY ?item ?itemLabel ?itemDescription ?sitelinks ?article"""


def dates_query(qids: list[str]) -> str:
    props = " ".join(f'(p:{p} psv:{p} "{p}")' for p in (*START_PROPS, *END_PROPS))
    return f"""SELECT ?item ?pid ?time ?precision ?sourced WHERE {{
  VALUES ?item {{ {_values(qids)} }}
  VALUES (?p ?psv ?pid) {{ {props} }}
  ?item ?p ?statement .
  ?statement ?psv ?value ; wikibase:rank ?rank .
  FILTER(?rank != wikibase:DeprecatedRank)
  ?value wikibase:timeValue ?time ; wikibase:timePrecision ?precision .
  BIND(EXISTS {{ ?statement prov:wasDerivedFrom ?ref }} AS ?sourced)
}}"""


def languages_query(qids: list[str]) -> str:
    return f"""SELECT ?item (COUNT(DISTINCT ?site) AS ?languages) WHERE {{
  VALUES ?item {{ {_values(qids)} }}
  ?article schema:about ?item ; schema:isPartOf ?site .
  FILTER(STRENDS(STR(?site), ".wikipedia.org/"))
}}
GROUP BY ?item"""


# --- building records --------------------------------------------------------

@dataclass
class DatedValue:
    date: HistDate
    sourced: bool


@dataclass
class ItemData:
    qid: str
    title: Optional[str] = None
    description: Optional[str] = None
    sitelinks: int = 0
    enwiki_title: Optional[str] = None
    classes: list[str] = field(default_factory=list)
    part_of: list[str] = field(default_factory=list)
    continents: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    coords: Optional[tuple[float, float]] = None
    dates: dict[str, list[DatedValue]] = field(default_factory=dict)
    wikipedia_languages: int = 0


def _parse_point(wkt: Optional[str]) -> Optional[tuple[float, float]]:
    """Parse "Point(lon lat)" into (lat, lon). Coordinates on other globes are ignored."""
    if not wkt or not wkt.startswith("Point("):
        return None
    try:
        lon, lat = wkt[len("Point("):-1].split()
        return float(lat), float(lon)
    except ValueError:
        return None


def collect_items(info_rows, date_rows, language_rows) -> dict[str, ItemData]:
    items: dict[str, ItemData] = {}
    for r in info_rows:
        qid = _qid(r["item"])
        label = r.get("itemLabel")
        item = items.setdefault(qid, ItemData(qid=qid))
        item.title = None if not label or label == qid else label
        item.description = r.get("itemDescription")
        item.sitelinks = int(r.get("sitelinks") or 0)
        article = r.get("article")
        if article and "/wiki/" in article:
            item.enwiki_title = unquote(article.split("/wiki/", 1)[1]).replace("_", " ")
        item.classes = sorted(set((r.get("classes") or "").split()))
        item.part_of = sorted(set((r.get("partOfs") or "").split()))
        item.continents = sorted(set((r.get("continents") or "").split()))
        item.countries = sorted(set((r.get("countries") or "").split()))
        item.coords = _parse_point(r.get("coords"))
    for r in date_rows:
        qid = _qid(r["item"])
        if qid not in items:
            continue
        try:
            d = parse_wikidata_time(r["time"], int(r["precision"]))
        except (ValueError, KeyError):
            log.info("skipping unparseable date on %s: %r", qid, r.get("time"))
            continue
        sourced = str(r.get("sourced", "")).lower() == "true"
        items[qid].dates.setdefault(r["pid"], []).append(DatedValue(d, sourced))
    for r in language_rows:
        qid = _qid(r["item"])
        if qid in items:
            items[qid].wikipedia_languages = int(r.get("languages") or 0)
    return items


def pick_date(values: list[DatedValue]) -> tuple[HistDate, bool]:
    """Best value for one property: sourced first, then most precise.

    Returns (date, conflict) where conflict means the values disagree.
    """
    best = values[0]
    for v in values[1:]:
        if (v.sourced, v.date.precision) > (best.sourced, best.date.precision):
            best = v
    conflict = any(not dates_agree(best.date, v.date) for v in values)
    return best.date, conflict


def _first_prop(item: ItemData, props: Iterable[str]) -> Optional[str]:
    for p in props:
        if item.dates.get(p):
            return p
    return None


Ancestors = Callable[[str], list[str]]


def class_infos_for(classes: Iterable[str], settings: Settings,
                    ancestors: Optional[Ancestors] = None) -> list[ClassInfo]:
    """Kind and domain mappings for an item's classes.

    A class listed in classes.toml uses its own mapping. Otherwise, when
    `ancestors` is given, it inherits the mapping of its nearest mapped
    superclass.
    """
    infos: list[ClassInfo] = []
    for c in classes:
        if c in settings.classes:
            infos.append(settings.classes[c])
        elif ancestors is not None:
            for a in ancestors(c):
                if a in settings.classes:
                    infos.append(settings.classes[a])
                    break
    return infos


def domains_for(class_infos: list[ClassInfo], start_year: int, settings: Settings) -> list[str]:
    domains: list[str] = []
    for ci in class_infos:
        if ci.domain and ci.domain not in domains:
            domains.append(ci.domain)
    if start_year < PREHISTORY_BEFORE and "prehistory" not in domains and "prehistory" in settings.domains:
        domains.append("prehistory")
    return domains


def regions_for(continents: Iterable[str], countries: Iterable[str], settings: Settings,
                country_continents: Optional[dict[str, list[str]]] = None) -> list[str]:
    """Region names from continents; with none, from the countries."""
    regions: list[str] = []

    def add(name: Optional[str]) -> None:
        if name and name not in regions:
            regions.append(name)

    for c in continents:
        add(settings.regions.get(c))
    if not regions:
        for country in countries:
            add(settings.regions.get(country))  # a continent found directly
            add(settings.country_regions.get(country))
            for c in (country_continents or {}).get(country, []):
                add(settings.regions.get(c))
    return regions


def build_record(item: ItemData, settings: Settings,
                 ancestors: Optional[Ancestors] = None) -> tuple[Optional[dict], Optional[str]]:
    """Turn fetched data into an event record, or (None, rejection reason)."""
    if not item.title:
        return None, "no English label"
    start_prop = _first_prop(item, START_PROPS)
    if start_prop is None:
        return None, "no usable start date"
    start, conflict = pick_date(item.dates[start_prop])
    end: Optional[HistDate] = None
    end_prop = _first_prop(item, END_PROPS)
    if end_prop:
        end, end_conflict = pick_date(item.dates[end_prop])
        conflict = conflict or end_conflict
        if end.sort_key() < start.sort_key():
            conflict = True

    class_infos = class_infos_for(item.classes, settings, ancestors)
    kind = None
    for k in KIND_PRIORITY:
        if any(ci.kind == k for ci in class_infos):
            kind = k
            break
    if kind is None:
        if start_prop in CREATION_PROPS:
            kind = "creation"
        elif end is not None and end != start:
            kind = "process"
        else:
            kind = "moment"
    if kind == "moment" and end is not None and end != start:
        kind = "process"  # a dated span must show as a band (ED-6)

    domains = domains_for(class_infos, start.year, settings)
    primary = domains[0] if domains else None
    secondary = domains[1:]

    regions = regions_for(item.continents, item.countries, settings)

    record = {
        "qid": item.qid,
        "title": item.title,
        "description": item.description,
        "kind": kind,
        "start_year": start.year,
        "start_month": start.month,
        "start_day": start.day,
        "start_precision": start.precision,
        "end_year": end.year if end else None,
        "end_month": end.month if end else None,
        "end_day": end.day if end else None,
        "end_precision": end.precision if end else None,
        "display_date": format_range(start, end),
        "primary_domain": primary,
        "secondary_domains": secondary,
        "regions": regions,
        "lat": item.coords[0] if item.coords else None,
        "lon": item.coords[1] if item.coords else None,
        "parent_qid": item.part_of[0] if item.part_of else None,
        "classes": item.classes,
        "countries": item.countries,
        "enwiki_title": item.enwiki_title,
        "sitelinks": item.sitelinks,
        "wikipedia_languages": item.wikipedia_languages,
        "date_conflict": int(conflict),
    }
    return record, None


def fetch_items(client: JsonClient, qids: list[str]) -> dict[str, ItemData]:
    return collect_items(
        run_sparql(client, info_query(qids)),
        run_sparql(client, dates_query(qids)),
        run_sparql(client, languages_query(qids)),
    )


# --- the sweep ---------------------------------------------------------------

@dataclass
class SweepResult:
    run_id: int
    resumed: bool
    slices_done: int = 0
    slices_failed: int = 0
    candidates: int = 0


def sweep(
    conn: sqlite3.Connection,
    client: JsonClient,
    settings: Settings,
    exclusions: ExclusionList,
    *,
    resume: bool = True,
    slices: Optional[list[tuple[int, int]]] = None,
    progress: Callable[[str], None] = lambda msg: log.info(msg),
) -> SweepResult:
    run_id, resumed = db.start_run(conn, CHANNEL, resume=resume)
    result = SweepResult(run_id=run_id, resumed=resumed)
    seen = {r["qid"] for r in conn.execute(
        "SELECT qid FROM run_candidates WHERE run_id = ? AND channel = ?", (run_id, CHANNEL)
    )}
    cfg = settings.sweep

    def process(a: int, b: int) -> None:
        key = f"{a}:{b}"
        status = db.slice_status(conn, run_id, key)
        if status == "done":
            result.slices_done += 1
            return
        if status == "split":
            mid = a + (b - a) // 2
            process(a, mid)
            process(mid, b)
            return
        source = f"wikidata sweep {a}..{b}"
        try:
            rows = run_sparql(client, slice_query(a, b, cfg.min_sitelinks))
        except Exception as exc:  # one failed slice never stops the run
            if b - a >= 2 * max(cfg.min_slice_years, 1):
                mid = a + (b - a) // 2
                progress(f"slice {key} failed ({exc}); splitting at {mid}")
                db.mark_slice(conn, run_id, key, "split", str(exc))
                conn.commit()
                process(a, mid)
                process(mid, b)
            else:
                progress(f"slice {key} failed: {exc}")
                db.mark_slice(conn, run_id, key, "failed", str(exc))
                conn.commit()
                result.slices_failed += 1
            return
        qids = sorted({_qid(r["item"]) for r in rows if r.get("item")} - seen)
        for i in range(0, len(qids), max(cfg.detail_batch_size, 1)):
            batch = qids[i:i + cfg.detail_batch_size]
            try:
                items = fetch_items(client, batch)
            except Exception as exc:
                progress(f"slice {key}: detail batch failed: {exc}")
                db.mark_slice(conn, run_id, key, "failed", f"details: {exc}")
                conn.commit()
                result.slices_failed += 1
                return
            for qid in batch:
                item = items.get(qid)
                if item is None:
                    db.record_candidate(conn, run_id, CHANNEL, qid, None, "rejected", "no details returned")
                    seen.add(qid)
                    continue
                reason = exclusions.reason(item.classes, item.title)
                record = None
                if reason is None:
                    record, reason = build_record(item, settings)
                if record is None:
                    db.mark_excluded(conn, qid, reason or "rejected")
                    db.record_candidate(conn, run_id, CHANNEL, qid, item.title, "rejected", reason)
                else:
                    db.upsert_event(conn, record, channel=CHANNEL, source=source, run_id=run_id)
                seen.add(qid)
                result.candidates += 1
            conn.commit()
        db.mark_slice(conn, run_id, key, "done")
        conn.commit()
        result.slices_done += 1
        progress(f"slice {key}: {len(qids)} candidates")

    for a, b in (slices if slices is not None else cfg.slices):
        process(a, b)
    db.finish_run(conn, run_id, "finished_with_errors" if result.slices_failed else "finished")
    return result
