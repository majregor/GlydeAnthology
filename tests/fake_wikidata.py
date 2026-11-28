"""An in-memory stand-in for the Wikidata Query Service, driven by query text."""

from __future__ import annotations

import re

from anthology.httpclient import HttpError
from anthology.wikidata import END_PROPS, START_PROPS

E = "http://www.wikidata.org/entity/"


def item(qid, title, *, classes=(), dates=None, sitelinks=50, languages=40,
         continents=(), part_of=(), coords=None, enwiki=None, description=None):
    """dates: {pid: [(wdqs_time, precision, sourced), ...]}"""
    return {
        "qid": qid, "title": title, "classes": list(classes), "dates": dates or {},
        "sitelinks": sitelinks, "languages": languages, "continents": list(continents),
        "part_of": list(part_of), "coords": coords, "enwiki": enwiki or title,
        "description": description,
    }


def _year(time: str) -> int:
    m = re.match(r"([+-]?)(\d+)-", time)
    y = int(m.group(2))
    return -y if m.group(1) == "-" else y


class FakeWikidata:
    def __init__(self, items, *, fail_slices=(), fail_detail_for=()):
        self.items = {i["qid"]: i for i in items}
        self.fail_slices = set(fail_slices)  # {(start_year, end_year)}
        self.fail_detail_for = set(fail_detail_for)
        self.slice_calls: list[tuple[int, int]] = []

    def request_json(self, url, *, params=None, form=None, accept=None):
        q = form["query"]
        if q.startswith("SELECT DISTINCT ?item"):
            return self._slice(q)
        qids = re.findall(r"wd:(Q\d+)", q)
        if self.fail_detail_for & set(qids):
            raise HttpError("HTTP 504", 504)
        if "GROUP_CONCAT" in q:
            return self._info(qids)
        if "timePrecision" in q:
            return self._dates(qids)
        if "COUNT(DISTINCT ?site)" in q:
            return self._languages(qids)
        raise AssertionError(f"unexpected query: {q[:80]}")

    def _slice(self, q):
        years = [_year(t) for t in re.findall(r'"([+-]?\d+-01-01T00:00:00Z)"', q)]
        lo, hi = years[0], years[1]
        min_sl = int(re.search(r"\?sitelinks >= (\d+)", q).group(1))
        self.slice_calls.append((lo, hi))
        if (lo, hi) in self.fail_slices:
            raise HttpError("HTTP 504", 504)
        rows = []
        for it in self.items.values():
            if it["sitelinks"] < min_sl:
                continue
            for pid in START_PROPS:
                if any(lo <= _year(t) < hi for t, _p, _s in it["dates"].get(pid, [])):
                    rows.append({"item": {"type": "uri", "value": E + it["qid"]}})
                    break
        return {"results": {"bindings": rows}}

    def _info(self, qids):
        rows = []
        for q in qids:
            it = self.items.get(q)
            if not it:
                continue
            row = {
                "item": E + q,
                "itemLabel": it["title"] or q,
                "sitelinks": str(it["sitelinks"]),
                "classes": " ".join(it["classes"]),
                "partOfs": " ".join(it["part_of"]),
                "continents": " ".join(it["continents"]),
            }
            if it["description"]:
                row["itemDescription"] = it["description"]
            if it["coords"]:
                lat, lon = it["coords"]
                row["coords"] = f"Point({lon} {lat})"
            if it["enwiki"]:
                row["article"] = "https://en.wikipedia.org/wiki/" + it["enwiki"].replace(" ", "_")
            rows.append({k: {"type": "literal", "value": v} for k, v in row.items()})
        return {"results": {"bindings": rows}}

    def _dates(self, qids):
        rows = []
        for q in qids:
            it = self.items.get(q)
            if not it:
                continue
            for pid in (*START_PROPS, *END_PROPS):
                for t, prec, sourced in it["dates"].get(pid, []):
                    rows.append({
                        "item": {"value": E + q}, "pid": {"value": pid}, "time": {"value": t},
                        "precision": {"value": str(prec)}, "sourced": {"value": "true" if sourced else "false"},
                    })
        return {"results": {"bindings": rows}}

    def _languages(self, qids):
        rows = [
            {"item": {"value": E + q}, "languages": {"value": str(self.items[q]["languages"])}}
            for q in qids if q in self.items and self.items[q]["languages"]
        ]
        return {"results": {"bindings": rows}}
