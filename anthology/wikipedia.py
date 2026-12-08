"""English Wikipedia (MediaWiki API) helpers for the editorial channels D2-D4.

- `page_links` lists the articles a page links to, optionally only from named
  sections (for example the "Events" section of a year page).
- `resolve_titles` maps article titles to Wikidata IDs through the
  `wikibase_item` page property, following redirects (ED-1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import quote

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
    for sec in parsed.get("sections", []):
        heading = str(sec.get("line", "")).strip().lower()
        index = str(sec.get("index", ""))
        if not index.isdigit() or not any(heading.startswith(w) for w in wanted):
            continue
        # A section's text includes its subsections, so only top matches are fetched.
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


# --- article text for drafting (CT-1) ---------------------------------------

# Sections with no prose about the subject; the text ends where one starts.
_END_SECTIONS = re.compile(
    r"^==\s*(See also|Notes|References|Citations|Sources|Bibliography|Further reading|External links)\s*==\s*$",
    re.M | re.I,
)


@dataclass
class Article:
    title: str
    revision: int
    text: str

    @property
    def url(self) -> str:
        return f"https://en.wikipedia.org/wiki/{quote(self.title.replace(' ', '_'), safe='')}"

    @property
    def revision_url(self) -> str:
        slug = quote(self.title.replace(" ", "_"), safe="")
        return f"https://en.wikipedia.org/w/index.php?title={slug}&oldid={self.revision}"


def cap_text(text: str, limit: int) -> str:
    """The lead and first sections, at most `limit` characters, ending at a line or sentence."""
    text = _END_SECTIONS.split(text)[0].strip()
    if len(text) <= limit:
        return text
    head = text[:limit + 1]
    cut = max(head.rfind("\n"), head.rfind(". ") + 1)
    if cut < limit // 2:
        cut = head.rfind(" ")
    return head[:cut if cut > 0 else limit].rstrip()


def fetch_article(client, title: str, max_chars: int) -> Article:
    """Plain text and revision ID of an article, in one request so they match."""
    data = client.request_json(MEDIAWIKI_API, params={
        "action": "query",
        "prop": "extracts|revisions",
        "explaintext": 1,
        "exsectionformat": "wiki",
        "rvprop": "ids",
        "titles": title,
        "redirects": 1,
        "format": "json",
        "formatversion": 2,
    })
    err = data.get("error")
    if err:
        raise HttpError(f"MediaWiki error for {title}: {err.get('code')} {err.get('info', '')}".strip())
    pages = data.get("query", {}).get("pages") or [{}]
    page = pages[0]
    if page.get("missing") or page.get("invalid"):
        raise PageMissing(f"page not found: {title}", 404)
    text = cap_text(page.get("extract") or "", max_chars)
    revisions = page.get("revisions") or []
    if not text or not revisions:
        raise HttpError(f"no article text returned for {title}")
    return Article(page.get("title") or title, int(revisions[0]["revid"]), text)
