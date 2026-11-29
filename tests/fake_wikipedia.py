"""An in-memory stand-in for the English Wikipedia API, combined with FakeWikidata."""

from __future__ import annotations

from anthology.httpclient import HttpError
from anthology.wikidata import SPARQL_ENDPOINT
from anthology.wikipedia import MEDIAWIKI_API
from tests.fake_wikidata import FakeWikidata


def page(links=(), sections=None):
    """links: titles on the whole page; sections: {heading: [titles]} (added to links)."""
    sections = dict(sections or {})
    all_links = list(links) + [t for ts in sections.values() for t in ts]
    return {"links": all_links, "sections": sections}


class FakeWiki(FakeWikidata):
    """pages: {title: page(...)}; articles: {article title: qid or None};
    redirects: {from: to}; fail_pages: titles whose parse request fails."""

    def __init__(self, items, *, pages=None, articles=None, redirects=None,
                 fail_pages=(), fail_resolve=False, **kw):
        super().__init__(items, **kw)
        self.pages = dict(pages or {})
        self.articles = dict(articles or {})
        self.redirects = dict(redirects or {})
        self.fail_pages = set(fail_pages)
        self.fail_resolve = fail_resolve
        self.parse_calls: list[tuple] = []
        self.resolve_calls: list[list[str]] = []

    def request_json(self, url, *, params=None, form=None, accept=None):
        if url == SPARQL_ENDPOINT:
            return super().request_json(url, params=params, form=form, accept=accept)
        assert url == MEDIAWIKI_API, url
        if params["action"] == "parse":
            return self._parse(params)
        if params["action"] == "query":
            return self._query(params)
        raise AssertionError(f"unexpected MediaWiki call: {params}")

    def _parse(self, params):
        title = self.redirects.get(params["page"], params["page"])
        self.parse_calls.append((title, params["prop"], params.get("section")))
        if title in self.fail_pages:
            raise HttpError("HTTP 503", 503)
        p = self.pages.get(title)
        if p is None:
            return {"error": {"code": "missingtitle", "info": "The page you specified doesn't exist."}}
        if params["prop"] == "sections":
            return {"parse": {"title": title, "sections": [
                {"toclevel": 1, "level": "2", "line": h, "number": str(i), "index": str(i)}
                for i, h in enumerate(p["sections"], start=1)
            ]}}
        section = params.get("section")
        if section is None:
            links = p["links"]
        else:
            links = list(p["sections"].values())[int(section) - 1]
        return {"parse": {"title": title, "links": [
            {"ns": 4 if t.startswith("Wikipedia:") else 0, "title": t, "exists": True} for t in links
        ]}}

    def _query(self, params):
        if self.fail_resolve:
            raise HttpError("HTTP 503", 503)
        titles = params["titles"].split("|")
        assert len(titles) <= 50
        self.resolve_calls.append(titles)
        normalized, redirects, pages = [], [], []
        for t in titles:
            norm = t[:1].upper() + t[1:]
            if norm != t:
                normalized.append({"from": t, "to": norm})
            final = norm
            if final in self.redirects:
                redirects.append({"from": final, "to": self.redirects[final]})
                final = self.redirects[final]
            if final in self.articles:
                qid = self.articles[final]
                entry = {"pageid": 1, "ns": 0, "title": final}
                if qid:
                    entry["pageprops"] = {"wikibase_item": qid}
                pages.append(entry)
            else:
                pages.append({"ns": 0, "title": final, "missing": True})
        return {"batchcomplete": True, "query": {"normalized": normalized, "redirects": redirects, "pages": pages}}
