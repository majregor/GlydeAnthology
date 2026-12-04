"""Wikidata class hierarchy and country lookups, cached in the database.

`reclassify` uses these to apply exclusions and class mappings to subclasses
and to derive regions from countries. Everything fetched is stored, so a
second run makes no network requests.
"""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from typing import Iterable

from . import db
from .wikidata import JsonClient, _qid, _values, run_sparql


def parents_query(qids: list[str]) -> str:
    return f"""SELECT ?class ?parent WHERE {{
  VALUES ?class {{ {_values(qids)} }}
  ?class wdt:P279 ?parent .
}}"""


def countries_query(qids: list[str]) -> str:
    """Where an item happened or comes from.

    Country (P17), country of origin (P495), applies to jurisdiction (P1001)
    and the country of its location (P276). Continents found directly (P30,
    or the location's P30) come back as "countries" too; regions_for maps
    them straight to a region.
    """
    return f"""SELECT ?item ?country WHERE {{
  VALUES ?item {{ {_values(qids)} }}
  {{ ?item wdt:P17 ?country . }}
  UNION {{ ?item wdt:P495 ?country . }}
  UNION {{ ?item wdt:P1001 ?country . }}
  UNION {{ ?item wdt:P276/wdt:P17 ?country . }}
  UNION {{ ?item wdt:P30 ?country . }}
  UNION {{ ?item wdt:P276/wdt:P30 ?country . }}
}}"""


def continents_query(qids: list[str]) -> str:
    return f"""SELECT ?country ?continent WHERE {{
  VALUES ?country {{ {_values(qids)} }}
  ?country wdt:P30 ?continent .
}}"""


def _chunks(items: list[str], size: int):
    size = max(size, 1)
    for i in range(0, len(items), size):
        yield items[i:i + size]


class ClassHierarchy:
    """Direct superclasses (P279) per class, with ancestors by breadth-first walk."""

    def __init__(self, conn: sqlite3.Connection, *, persist: bool = True, batch_size: int = 50):
        self.conn = conn
        self.persist = persist
        self.batch_size = batch_size
        self.requests = 0
        self.parents: dict[str, list[str]] = {
            r["qid"]: json.loads(r["parents"])
            for r in conn.execute("SELECT qid, parents FROM class_parents")
        }

    def ensure(self, client: JsonClient, qids: Iterable[str]) -> None:
        """Fetch the superclass chain of every class that is not cached yet."""
        todo = set(qids)
        while True:
            missing = sorted(q for q in todo if q not in self.parents)
            if not missing:
                return
            for chunk in _chunks(missing, self.batch_size):
                rows = run_sparql(client, parents_query(chunk))
                self.requests += 1
                found: dict[str, set[str]] = {q: set() for q in chunk}
                for r in rows:
                    cls = _qid(r["class"])
                    if cls in found and r.get("parent"):
                        found[cls].add(_qid(r["parent"]))
                for q, ps in found.items():
                    self.parents[q] = sorted(ps)
                    todo.update(ps)
                    if self.persist:
                        self.conn.execute(
                            "INSERT OR REPLACE INTO class_parents (qid, parents, fetched_at) VALUES (?, ?, ?)",
                            (q, json.dumps(sorted(ps)), db.now()),
                        )
                if self.persist:
                    self.conn.commit()

    def ancestors(self, qid: str) -> list[str]:
        """All superclasses of `qid`, nearest first (not including `qid`)."""
        seen = {qid}
        out: list[str] = []
        queue = deque([qid])
        while queue:
            for p in self.parents.get(queue.popleft(), []):
                if p not in seen:
                    seen.add(p)
                    out.append(p)
                    queue.append(p)
        return out


class CountryLookup:
    """Countries of events (P17) and the continents of countries (P30)."""

    def __init__(self, conn: sqlite3.Connection, *, persist: bool = True, batch_size: int = 50):
        self.conn = conn
        self.persist = persist
        self.batch_size = batch_size
        self.requests = 0
        self.continents: dict[str, list[str]] = {
            r["qid"]: json.loads(r["continents"])
            for r in conn.execute("SELECT qid, continents FROM country_continents")
        }
        self.event_countries: dict[str, list[str]] = {}

    def ensure_event_countries(self, client: JsonClient, qids: list[str]) -> None:
        """Fetch countries for events whose countries were never looked up."""
        for chunk in _chunks(sorted(qids), self.batch_size):
            rows = run_sparql(client, countries_query(chunk))
            self.requests += 1
            found: dict[str, set[str]] = {q: set() for q in chunk}
            for r in rows:
                q = _qid(r["item"])
                if q in found and r.get("country"):
                    found[q].add(_qid(r["country"]))
            for q, cs in found.items():
                self.event_countries[q] = sorted(cs)
                if self.persist:
                    self.conn.execute(
                        "UPDATE events SET countries = ? WHERE qid = ?", (json.dumps(sorted(cs)), q)
                    )
            if self.persist:
                self.conn.commit()

    def ensure_continents(self, client: JsonClient, countries: Iterable[str]) -> None:
        missing = sorted(c for c in set(countries) if c not in self.continents)
        for chunk in _chunks(missing, self.batch_size):
            rows = run_sparql(client, continents_query(chunk))
            self.requests += 1
            found: dict[str, set[str]] = {c: set() for c in chunk}
            for r in rows:
                c = _qid(r["country"])
                if c in found and r.get("continent"):
                    found[c].add(_qid(r["continent"]))
            for c, cs in found.items():
                self.continents[c] = sorted(cs)
                if self.persist:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO country_continents (qid, continents, fetched_at) VALUES (?, ?, ?)",
                        (c, json.dumps(sorted(cs)), db.now()),
                    )
            if self.persist:
                self.conn.commit()
