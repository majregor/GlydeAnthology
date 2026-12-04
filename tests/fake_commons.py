"""In-memory stand-ins for the Wikidata, Wikipedia and Commons APIs used by `media`."""

from __future__ import annotations

import io
import random
from urllib.parse import quote

from PIL import Image

from anthology.httpclient import HttpError
from anthology.media.commons import COMMONS_API
from anthology.wikidata import SPARQL_ENDPOINT
from anthology.wikipedia import MEDIAWIKI_API


def picture(seed, width=320, height=240) -> Image.Image:
    """A blocky random image: the same seed looks the same at every size."""
    rng = random.Random(str(seed))
    small = Image.new("L", (8, 8))
    small.putdata([rng.randrange(256) for _ in range(64)])
    return small.resize((width, height), Image.Resampling.BICUBIC).convert("RGB")


def media_file(width=2400, height=1800, *, license="CC BY-SA 4.0", license_url=None, author="Jane Doe",
               date="", categories=(), description="", mime="image/jpeg", seed=None, non_free=False):
    return {
        "width": width, "height": height, "mime": mime, "seed": seed,
        "meta": {
            "LicenseShortName": license,
            "LicenseUrl": license_url if license_url is not None else (
                "https://creativecommons.org/licenses/by-sa/4.0" if license.startswith("CC BY-SA") else ""),
            "Artist": f'<a href="//commons.wikimedia.org/wiki/User:J">{author}</a>' if author else "",
            "DateTimeOriginal": date,
            "Categories": "|".join(categories),
            "ImageDescription": description,
            "NonFree": "true" if non_free else "",
        },
    }


class FakeCommons:
    """files: {"File:x.jpg": media_file()}; claims: {qid: {image, map, category}};
    articles: {title: (lead or None, [titles])}; categories: {name: [titles]};
    fail_categories: category names whose listing fails."""

    def __init__(self, files, *, claims=None, articles=None, categories=None, fail_categories=(),
                 fail_downloads=()):
        self.files = dict(files)
        self.claims = dict(claims or {})
        self.articles = dict(articles or {})
        self.categories = dict(categories or {})
        self.fail_categories = set(fail_categories)
        self.fail_downloads = set(fail_downloads)
        self.calls: list[tuple[str, str]] = []
        self.downloads: list[str] = []

    def request_json(self, url, *, params=None, form=None, accept=None):
        args = form or params
        if url == SPARQL_ENDPOINT:
            self.calls.append(("sparql", args["query"]))
            return self._claims(args["query"])
        if url == MEDIAWIKI_API:
            self.calls.append(("wikipedia", args["titles"]))
            return self._article_images(args["titles"].split("|"))
        assert url == COMMONS_API, url
        if args.get("list") == "categorymembers":
            name = args["cmtitle"].removeprefix("Category:")
            self.calls.append(("category", name))
            if name in self.fail_categories:
                raise HttpError("HTTP 503", 503)
            titles = self.categories.get(name, [])[:args["cmlimit"]]
            return {"query": {"categorymembers": [{"title": t} for t in titles]}}
        self.calls.append(("imageinfo", args["titles"]))
        return {"query": {"pages": [self._info(t, args) for t in args["titles"].split("|")]}}

    def _claims(self, query):
        rows = []
        for qid, claims in self.claims.items():
            if f"wd:{qid} " not in query and f"wd:{qid} }}" not in query:
                continue
            row = {"item": {"value": f"http://www.wikidata.org/entity/{qid}"}}
            for key in ("image", "map"):
                if claims.get(key):
                    name = quote(claims[key].removeprefix("File:"))
                    row[key] = {"value": f"http://commons.wikimedia.org/wiki/Special:FilePath/{name}"}
            if claims.get("category"):
                row["category"] = {"value": claims["category"]}
            rows.append(row)
        return {"results": {"bindings": rows}}

    def _article_images(self, titles):
        pages = []
        for title in titles:
            lead, images = self.articles.get(title, (None, []))
            page = {"title": title, "images": [{"ns": 6, "title": t} for t in images]}
            if lead:
                page["pageimage"] = lead.removeprefix("File:").replace(" ", "_")
            pages.append(page)
        return {"query": {"pages": pages}}

    def _info(self, title, args):
        f = self.files.get(title)
        if f is None:
            return {"title": title, "missing": True}
        slug = quote(title.removeprefix("File:").replace(" ", "_"))
        original = f"https://upload.example/original/{slug}"
        if "iiurlwidth" in args:
            scale = min(args["iiurlwidth"] / f["width"], args["iiurlheight"] / f["height"], 1)
            w, h = max(round(f["width"] * scale), 1), max(round(f["height"] * scale), 1)
            thumb = original if scale == 1 else f"https://upload.example/thumb/{w}x{h}/{slug}"
            return {"title": title, "imageinfo": [{"url": original, "thumburl": thumb}]}
        return {"title": title, "imageinfo": [{
            "url": original,
            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{slug}",
            "width": f["width"], "height": f["height"], "mime": f["mime"],
            "extmetadata": {k: {"value": v} for k, v in f["meta"].items() if v},
        }]}

    def request_bytes(self, url):
        assert "/thumb/" in url, f"an original file was requested: {url}"
        self.downloads.append(url)
        size, slug = url.split("/thumb/")[1].split("/", 1)
        title = next(t for t in self.files if quote(t.removeprefix("File:").replace(" ", "_")) == slug)
        if title in self.fail_downloads:
            raise HttpError("HTTP 500", 500)
        w, h = (int(n) for n in size.split("x"))
        buffer = io.BytesIO()
        seed = self.files[title]["seed"] or title
        picture(seed, w, h).save(buffer, "JPEG", quality=92)
        return buffer.getvalue()
