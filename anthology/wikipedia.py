"""English Wikipedia (MediaWiki API) helpers for the editorial channels D2-D4.

- `page_links` lists the articles a page links to, optionally only from named
  sections (for example the "Events" section of a year page).
- `resolve_titles` maps article titles to Wikidata IDs through the
  `wikibase_item` page property, following redirects (ED-1).
"""

from __future__ import annotations

from typing import Iterable, Optional

from .httpclient import HttpError

MEDIAWIKI_API = "https://en.wikipedia.org/w/api.php"
TITLES_PER_QUERY = 50  # MediaWiki's limit for anonymous clients


class PageMissing(HttpError):
    """The requested page does not exist on Wikipedia."""


def _parse(client, page: str, prop: str, section: Optional[int] = None) -> dict:
    params = {
        "action": "parse",
        "page": page,
        "prop": prop,
        "redirects": 1,
        "format": "json",
        "formatversion": 2,
    }
    if section is not None:
        params["section"] = section
    data = client.request_json(MEDIAWIKI_API, params=params)
    err = data.get("error") if isinstance(data, dict) else None
    if err:
        if err.get("code") == "missingtitle":
            raise PageMissing(f"page not found: {page}", 404)
        raise HttpError(f"MediaWiki error for {page}: {err.get('code')} {err.get('info', '')}".strip())
    return data.get("parse", {})


def _article_links(parsed: dict) -> list[str]:
    out: list[str] = []
    for link in parsed.get("links", []):
        if link.get("ns", 0) != 0:
            continue
        title = link.get("title")
        if title and title not in out:
            out.append(title)
    return out


def page_links(client, page: str, sections: Optional[Iterable[str]] = None) -> list[str]:
    """Article titles linked from `page`, in page order, without duplicates.

    With `sections`, only links inside sections whose heading starts with one
    of the given names (case-insensitive) are returned, including their
    subsections. A page without any matching section yields no links.
    """
    if not sections:
        return _article_links(_parse(client, page, "links"))
    wanted = [s.strip().lower() for s in sections if s.strip()]
    parsed = _parse(client, page, "sections")
    out: list[str] = []
    fetched: list[str] = []  # section numbers ("1", "2.3") already fetched
    for sec in parsed.get("sections", []):
        heading = str(sec.get("line", "")).strip().lower()
        index = str(sec.get("index", ""))
        if not index.isdigit() or not any(heading.startswith(w) for w in wanted):
            continue
        # A section's text includes its subsections, so only top matches are
        # fetched: a wanted section inside one already fetched is skipped.
        number = str(sec.get("number", ""))
        if number and any(number.startswith(f + ".") for f in fetched):
            continue
        if number:
            fetched.append(number)
        for title in _article_links(_parse(client, page, "links", int(index))):
            if title not in out:
                out.append(title)
    return out


def resolve_titles(client, titles: list[str]) -> dict[str, Optional[str]]:
    """Map each requested title to its Wikidata ID, or None when it has none.

    Titles are normalized and redirects followed, so "Printing press" and its
    redirects resolve to the same item. Missing pages map to None.
    """
    result: dict[str, Optional[str]] = {}
    for i in range(0, len(titles), TITLES_PER_QUERY):
        batch = titles[i:i + TITLES_PER_QUERY]
        data = client.request_json(MEDIAWIKI_API, params={
            "action": "query",
            "prop": "pageprops",
            "ppprop": "wikibase_item",
            "titles": "|".join(batch),
            "redirects": 1,
            "format": "json",
            "formatversion": 2,
        })
        q = data.get("query", {})
        renamed: dict[str, str] = {}
        for key in ("normalized", "redirects"):
            for r in q.get(key, []):
                renamed[r["from"]] = r["to"]
        by_title = {}
        for p in q.get("pages", []):
            qid = (p.get("pageprops") or {}).get("wikibase_item")
            by_title[p.get("title")] = None if p.get("missing") or p.get("invalid") else qid
        for t in batch:
            final = t
            hops = 0
            while final in renamed and hops < 5:
                final = renamed[final]
                hops += 1
            result[t] = by_title.get(final)
    return result
