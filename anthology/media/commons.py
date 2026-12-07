"""Wikimedia Commons as a media source.

Candidates, most trusted first: the Wikidata image (P18), the locator or
detail map (P242), the English Wikipedia article's lead image and its other
images, and the files of the Commons category (P373). Metadata comes from the
Commons imageinfo API with extmetadata.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Iterable, Optional
from urllib.parse import unquote

from ..httpclient import HttpError
from ..wikidata import run_sparql
from ..wikipedia import MEDIAWIKI_API as WIKIPEDIA_API
from .base import Candidate

log = logging.getLogger(__name__)

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
TITLES_PER_QUERY = 50
# A query that is still continuing after this many requests is given up on, so
# one event can never stall the run.
MAX_CONTINUE_ROUNDS = 100

VIDEO_AUDIO_EXTENSIONS = (
    ".ogv", ".webm", ".ogg", ".oga", ".opus", ".mp3", ".mp4", ".m4a", ".mpg", ".mpeg",
    ".wav", ".flac", ".mid", ".midi",
)
EXTMETADATA = (
    "LicenseShortName", "LicenseUrl", "NonFree", "Artist", "Credit",
    "DateTimeOriginal", "Categories", "ImageDescription",
)
_TAG_RE = re.compile(r"<[^>]+>")


def file_title(name: str) -> str:
    """Canonical "File:..." title for a file name or title."""
    name = " ".join(name.replace("_", " ").split())
    if name.lower().startswith("file:"):
        name = name[5:].strip()
    return f"File:{name[:1].upper()}{name[1:]}"


def plain_text(value: object) -> str:
    """extmetadata values are HTML; keep only the text."""
    text = re.sub(r"<(style|script)\b.*?</\1>", " ", str(value or ""), flags=re.S | re.I)
    return " ".join(html.unescape(_TAG_RE.sub(" ", text)).split())


def is_video_or_audio(title: str, mime: str = "") -> bool:
    return (title.lower().endswith(VIDEO_AUDIO_EXTENSIONS)
            or mime.startswith(("video/", "audio/")) or mime == "application/ogg")


def wikidata_media_query(qids: list[str]) -> str:
    values = " ".join(f"wd:{q}" for q in qids)
    return f"""SELECT ?item ?image ?map ?category WHERE {{
  VALUES ?item {{ {values} }}
  OPTIONAL {{ ?item wdt:P18 ?image }}
  OPTIONAL {{ ?item wdt:P242 ?map }}
  OPTIONAL {{ ?item wdt:P373 ?category }}
}}"""


def _query(client, url: str, params: dict) -> tuple[list[dict], dict[str, str]]:
    """Run a MediaWiki query, following continuation.

    Returns (pages merged by title, {requested title: final title}).
    """
    base = {"action": "query", "format": "json", "formatversion": 2, **params}
    pages: dict[str, dict] = {}
    renamed: dict[str, str] = {}
    more: dict = {}
    seen: set[str] = set()
    for _round in range(MAX_CONTINUE_ROUNDS):
        data = client.request_json(url, form={**base, **more})
        err = data.get("error")
        if err:
            raise HttpError(f"MediaWiki error: {err.get('code')} {err.get('info', '')}".strip())
        q = data.get("query", {})
        for key in ("normalized", "redirects"):
            for r in q.get(key, []):
                renamed[r["from"]] = r["to"]
        for p in q.get("pages", []):
            page = pages.setdefault(p["title"], {})
            for k, v in p.items():
                if isinstance(v, list):
                    page.setdefault(k, []).extend(v)
                else:
                    page[k] = v
        if "continue" not in data:
            return list(pages.values()), renamed
        more = data["continue"]
        if set(more) <= {"continue", "iistart"}:
            # imageinfo only wants to page back through a file's older
            # versions. Every query here needs just the current version,
            # which is already in this answer, so stop.
            return list(pages.values()), renamed
        token = json.dumps(more, sort_keys=True)
        if token in seen:
            # The API answered with a continuation it already gave: following
            # it would ask the same question forever.
            raise HttpError(f"MediaWiki continuation repeated itself: {token[:200]}")
        seen.add(token)
    raise HttpError(f"MediaWiki continuation did not finish after {MAX_CONTINUE_ROUNDS} requests")


def _final(title: str, renamed: dict[str, str]) -> str:
    for _ in range(5):
        if title not in renamed:
            break
        title = renamed[title]
    return title


def _chunks(items: list, size: int = TITLES_PER_QUERY) -> Iterable[list]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def fetch_descriptions(client, titles: list[str]) -> dict[str, str]:
    """The Commons description of each file, as plain text ("" when it has none)."""
    out: dict[str, str] = {}
    for chunk in _chunks(titles):
        pages, renamed = _query(client, COMMONS_API, {
            "prop": "imageinfo",
            "iiprop": "extmetadata",
            "iiextmetadatalanguage": "en",
            "iiextmetadatafilter": "ImageDescription",
            "redirects": 1,
            "titles": "|".join(chunk),
        })
        by_title = {p["title"]: p for p in pages}
        for title in chunk:
            info = (by_title.get(_final(title, renamed), {}).get("imageinfo") or [{}])[0]
            value = ((info.get("extmetadata") or {}).get("ImageDescription") or {}).get("value")
            out[title] = plain_text(value)
    return out


class CommonsSource:
    name = "commons"
    site_name = "Wikimedia Commons"

    def __init__(self, client):
        self.client = client
        self._claims: dict[str, dict] = {}
        self._articles: dict[str, tuple[Optional[str], list[str]]] = {}

    # --- lookups that can be batched ----------------------------------------

    def prepare(self, events: list[dict]) -> None:
        self._claims, self._articles = {}, {}
        qids = [e["qid"] for e in events]
        titles = [e["enwiki_title"] for e in events if e.get("enwiki_title")]
        # A failed batch is not fatal: collect() asks again, one event at a time.
        for chunk in _chunks(qids):
            try:
                self._claims.update(self._fetch_claims(chunk))
            except Exception as exc:
                log.warning("batched Wikidata media lookup failed: %s", exc)
        for chunk in _chunks(titles):
            try:
                self._articles.update(self._fetch_articles(chunk))
            except Exception as exc:
                log.warning("batched Wikipedia image lookup failed: %s", exc)

    def _fetch_claims(self, qids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {q: {"image": [], "map": [], "category": []} for q in qids}
        for row in run_sparql(self.client, wikidata_media_query(qids)):
            entry = out.get(row["item"].rsplit("/", 1)[-1])
            if entry is None:
                continue
            for key in ("image", "map", "category"):
                value = row.get(key)
                if not value:
                    continue
                if key != "category":  # a Special:FilePath URL
                    value = file_title(unquote(value.rsplit("/", 1)[-1]))
                if value not in entry[key]:
                    entry[key].append(value)
        return out

    def _fetch_articles(self, titles: list[str]) -> dict[str, tuple[Optional[str], list[str]]]:
        pages, renamed = _query(self.client, WIKIPEDIA_API, {
            "prop": "pageimages|images",
            "piprop": "name",
            "pilicense": "any",  # licenses are judged here, from Commons metadata
            "pilimit": "max",
            "imlimit": "max",
            "redirects": 1,
            "titles": "|".join(titles),
        })
        by_title = {p["title"]: p for p in pages}
        out = {}
        for title in titles:
            page = by_title.get(_final(title, renamed), {})
            lead = page.get("pageimage")
            images = [file_title(i["title"].split(":", 1)[-1]) for i in page.get("images", [])]
            out[title] = (file_title(lead) if lead else None, images)
        return out

    def _category_files(self, category: str, limit: int) -> list[str]:
        data = self.client.request_json(COMMONS_API, form={
            "action": "query", "format": "json", "formatversion": 2,
            "list": "categorymembers", "cmtitle": f"Category:{category}",
            "cmtype": "file", "cmlimit": min(max(limit, 1), 500),
        })
        if data.get("error"):
            raise HttpError(f"MediaWiki error: {data['error'].get('code')}")
        return [file_title(m["title"].split(":", 1)[-1]) for m in data.get("query", {}).get("categorymembers", [])]

    # --- candidates -----------------------------------------------------------

    def collect(self, event: dict, limit: int) -> list[Candidate]:
        qid, article = event["qid"], event.get("enwiki_title")
        claims = self._claims.get(qid) or self._fetch_claims([qid])[qid]
        found: dict[str, tuple[str, int, Optional[str]]] = {}  # title -> (origin, trust, type hint)

        def add(title: str, origin: str, trust: int, hint: Optional[str] = None) -> None:
            if is_video_or_audio(title):
                return
            if title in found:
                if hint:
                    found[title] = (*found[title][:2], hint)
            elif len(found) < limit:
                found[title] = (origin, trust, hint)

        for title in claims["image"]:
            add(title, "p18", 0)
        for title in claims["map"]:
            add(title, "p242", 1, "map")
        if article:
            lead, images = self._articles.get(article) or self._fetch_articles([article])[article]
            if lead:
                add(lead, "lead", 2)
            # SVG and GIF files are mostly flag and interface icons; take them
            # last so they cannot use up the cap before the pictures.
            for title in sorted(images, key=lambda t: t.lower().endswith((".svg", ".gif"))):
                add(title, "article", 3)
        if len(found) < limit:
            for category in claims["category"]:
                for title in self._category_files(category, limit):
                    add(title, "category", 4)
        return self._describe(found)

    def _describe(self, found: dict[str, tuple[str, int, Optional[str]]]) -> list[Candidate]:
        out: dict[str, Candidate] = {}
        for chunk in _chunks(list(found)):
            pages, renamed = _query(self.client, COMMONS_API, {
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiextmetadatalanguage": "en",
                "iiextmetadatafilter": "|".join(EXTMETADATA),
                "redirects": 1,
                "titles": "|".join(chunk),
            })
            by_title = {p["title"]: p for p in pages}
            for requested in chunk:
                title = _final(requested, renamed)
                page = by_title.get(title)
                # No imageinfo: the file is not on Commons (e.g. a local fair-use upload).
                if not page or not page.get("imageinfo") or title in out:
                    continue
                info = page["imageinfo"][0]
                mime = info.get("mime", "")
                if is_video_or_audio(title, mime):
                    continue
                meta = {k: (v or {}).get("value") for k, v in (info.get("extmetadata") or {}).items()}
                origin, trust, hint = found[requested]
                out[title] = Candidate(
                    file=title,
                    origin=origin,
                    trust=trust,
                    type_hint=hint,
                    source_url=info.get("descriptionurl", ""),
                    original_url=info.get("url", ""),
                    width=int(info.get("width") or 0),
                    height=int(info.get("height") or 0),
                    mime=mime,
                    license=plain_text(meta.get("LicenseShortName")),
                    license_url=plain_text(meta.get("LicenseUrl")),
                    non_free=str(meta.get("NonFree") or "").lower() in ("true", "1", "yes"),
                    author=plain_text(meta.get("Artist")),
                    credit=plain_text(meta.get("Credit")),
                    date_text=plain_text(meta.get("DateTimeOriginal")),
                    categories=[c.strip() for c in str(meta.get("Categories") or "").split("|") if c.strip()],
                    description=plain_text(meta.get("ImageDescription")),
                )
        return list(out.values())

    # --- files ----------------------------------------------------------------

    def thumbnail_urls(self, files: list[tuple[str, int, str]], size: int) -> dict[str, str]:
        originals = {title: original for title, _long, original in files}
        # A box smaller than the picture, so the answer is never the original.
        boxes = {title: max(min(size, long_side - 1), 1) for title, long_side, _original in files}
        out: dict[str, str] = {}
        while boxes:
            retry: dict[str, int] = {}
            for box in sorted(set(boxes.values())):
                for chunk in _chunks([t for t, b in boxes.items() if b == box]):
                    pages, renamed = self._thumbnail_info(chunk, box)
                    by_title = {p["title"]: p for p in pages}
                    for title in chunk:
                        info = (by_title.get(_final(title, renamed), {}).get("imageinfo") or [{}])[0]
                        url = info.get("thumburl")
                        if url and url.split("?")[0] != originals[title].split("?")[0]:
                            out[title] = url
                        elif url and box > 100:
                            # Commons rounds up to standard widths; ask for less.
                            retry[title] = box * 3 // 4
            boxes = retry
        return out

    def _thumbnail_info(self, chunk: list[str], box: int) -> tuple[list[dict], dict[str, str]]:
        """imageinfo with resized URLs for a batch of files.

        Commons limits how many resized copies it prepares per request, and for
        some batches it then answers "continue" without making progress. When a
        batch fails like that, ask for its files one at a time; a file that
        still fails is left out, and the next best image takes its place.
        """
        def ask(titles: list[str]) -> tuple[list[dict], dict[str, str]]:
            return _query(self.client, COMMONS_API, {
                "prop": "imageinfo", "iiprop": "url",
                "iiurlwidth": box, "iiurlheight": box,
                "titles": "|".join(titles),
            })

        try:
            return ask(chunk)
        except HttpError as exc:
            if len(chunk) == 1:
                raise
            log.info("resized URLs for %d files failed (%s); asking one at a time", len(chunk), exc)
        pages: list[dict] = []
        renamed: dict[str, str] = {}
        for title in chunk:
            try:
                p, r = ask([title])
            except HttpError as exc:
                log.warning("no resized copy of %s: %s", title, exc)
                continue
            pages.extend(p)
            renamed.update(r)
        return pages, renamed

    def download(self, url: str) -> bytes:
        return self.client.request_bytes(url)
