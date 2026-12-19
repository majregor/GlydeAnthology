"""The `admin` command: a small local web page for reviewing the pipeline's work.

Server-rendered HTML on the standard library. Every change goes through the
same database functions as the command line, so it is stored as the owner's
and later runs keep it (NF-3). The server never runs the pipeline.

Safety: everything from the database is escaped; a change needs a POST with
this server's token from the same origin; the Host header must name this
computer, so another website cannot reach the screen through its own domain;
and only files inside the media folder are served.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import re
import secrets
import socket
import sqlite3
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from . import captions, db, discovery, export
from .config import KINDS, Settings
from .dates import ERAS
from .media import pipeline

log = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
PAGE_SIZE = 50
QUEUE_PAGE_SIZE = 100
MAX_BODY = 1_000_000
FILTERS = ("tier", "status", "era", "domain", "region", "kind", "caption",
           "check", "contested", "nomedia", "noregion", "q")
DATE_PARTS = ("year", "month", "day", "precision")
DATE_RANGES = {"month": (1, 12), "day": (1, 31), "precision": (0, 14)}


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class Redirect(Exception):
    def __init__(self, location: str):
        super().__init__(location)
        self.location = location


# --- small helpers -----------------------------------------------------------

def h(value: Any) -> str:
    """Escape any value for HTML text or a quoted attribute."""
    return "" if value is None else escape(str(value), quote=True)


def external(url: Optional[str], label: str) -> str:
    """A link to another site; anything but http(s) is shown as text."""
    if not url or urlsplit(url).scheme not in ("http", "https"):
        return h(label)
    return f'<a href="{h(url)}" target="_blank" rel="noreferrer noopener">{h(label)}</a>'


def media_url(path: str) -> str:
    return "/media/" + quote(path)


def list_query(params: dict) -> dict:
    """The known list settings in `params`, ready to put back in an address."""
    out = {k: params[k] for k in FILTERS if params.get(k)}
    if params.get("sort") in ("date", "title"):
        out["sort"] = params["sort"]
    if page_number(params) > 1:
        out["page"] = str(page_number(params))
    return out


def page_number(params: dict) -> int:
    raw = params.get("page", "")
    return max(int(raw), 1) if re.fullmatch(r"\d{1,9}", raw) else 1


def url(path: str, query: Optional[dict] = None, anchor: str = "") -> str:
    qs = urlencode(query or {})
    return path + (f"?{qs}" if qs else "") + (f"#{anchor}" if anchor else "")


def one(form: dict[str, list[str]], name: str, default: str = "") -> str:
    return form.get(name, [default])[0]


def badge(label: str, kind: str = "") -> str:
    return f'<span class="badge {kind}">{h(label)}</span>'


def options(choices: list[tuple[str, str]], current: Any) -> str:
    current = "" if current is None else str(current)
    if current and current not in {c[0] for c in choices}:
        choices = [*choices, (current, current)]
    return "".join(
        f'<option value="{h(v)}"{" selected" if v == current else ""}>{h(label)}</option>' for v, label in choices
    )


def pager(path: str, query: dict, total: int, size: int) -> str:
    page, pages = page_number(query), max((total + size - 1) // size, 1)
    parts = [f"<span>{total} found, page {page} of {pages}</span>"]
    if page > 1:
        parts.append(f'<a href="{h(url(path, {**query, "page": min(page - 1, pages)}))}">Previous page</a>')
    if page < pages:
        parts.append(f'<a href="{h(url(path, {**query, "page": page + 1}))}">Next page</a>')
    return f'<p class="pager">{" ".join(parts)}</p>'


STYLE = """
body{font:15px/1.45 system-ui,sans-serif;margin:0 auto;max-width:70rem;padding:0 1rem 4rem;color:#1b1b1b}
nav a{margin-right:1rem} a{color:#0b57a4} img{max-width:100%}
table{border-collapse:collapse;width:100%} td,th{border-bottom:1px solid #ddd;padding:.35rem;text-align:left;vertical-align:top}
.scroll{overflow-x:auto} .thumb{width:80px;height:60px;object-fit:cover}
.badge{display:inline-block;border:1px solid #bbb;border-radius:3px;padding:0 .3rem;margin:0 .2rem .2rem 0;font-size:12px}
.warn{background:#fff1c2;border-color:#c99700} .ok{background:#def3df} .bad{background:#fde0e0}
.saved{background:#def3df;padding:.5rem;border-radius:4px}
.filters label,.facts label{display:inline-block;margin:0 .8rem .5rem 0;vertical-align:top}
fieldset{border:1px solid #ddd;margin:0 0 .5rem} textarea{width:100%;box-sizing:border-box;font:inherit}
.item{display:flex;gap:1rem;flex-wrap:wrap;border-bottom:1px solid #ddd;padding:.7rem 0}
.item>div:last-child{flex:1;min-width:15rem} .item img{max-width:240px}
.pager a,.pager span{margin-right:1rem} kbd{border:1px solid #999;border-radius:3px;padding:0 .3rem}
"""

SCRIPT = """
(function () {
  var sending = null;
  function dirty(form) {
    return Array.prototype.some.call(form.elements, function (el) {
      if (el.type === 'hidden' || el.type === 'submit' || el.type === 'button') return false;
      if (el.type === 'checkbox') return el.checked !== el.defaultChecked;
      if (el.tagName === 'SELECT') return Array.prototype.some.call(el.options, function (o, i) {
        return o.selected !== (o.defaultSelected || (i === 0 && !el.querySelector('[selected]')));
      });
      return el.value !== el.defaultValue;
    });
  }
  document.addEventListener('submit', function (e) { sending = e.target; });
  window.addEventListener('beforeunload', function (e) {
    var lost = Array.prototype.some.call(document.querySelectorAll('form[data-edit]'), function (f) {
      return f !== sending && dirty(f);
    });
    sending = null;
    if (lost) { e.preventDefault(); e.returnValue = ''; }
  });
  var all = document.getElementById('select-all');
  if (all) all.addEventListener('change', function () {
    document.querySelectorAll('input[name=qid][type=checkbox]').forEach(function (c) { c.checked = all.checked; });
  });
  var keys = {a: 'approve-next', r: 'reject', n: 'next', p: 'previous'};
  document.addEventListener('keydown', function (e) {
    var t = e.target;
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) && t.type !== 'checkbox') return;
    var el = keys.hasOwnProperty(e.key) && document.getElementById(keys[e.key]);
    if (el) { e.preventDefault(); el.click(); }
  });
})();
"""
# Only this script may run: nothing that comes from the database can.
SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
CONTENT_POLICY = (f"default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'sha256-{SCRIPT_HASH}'; "
                  "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


# --- the screen --------------------------------------------------------------

class Admin:
    """What the pages need; one instance serves every request."""

    def __init__(self, settings: Settings, database: Path | str, media_dir: Path | str):
        self.settings = settings
        self.database = database
        self.media_dir = Path(media_dir)
        self.token = secrets.token_urlsafe(32)
        self.source_pages = self._source_pages()
        db.connect(database).close()  # creates or upgrades the database once

    def _source_pages(self) -> dict[str, list[str]]:
        """The Wikipedia pages behind each review-queue source name."""
        try:
            cfg = discovery.load_discovery_config(self.settings.config_dir)
            sources = [*discovery.timeline_sources(cfg), *discovery.vital_sources(cfg), *discovery.seed_sources(cfg)]
        except Exception as exc:  # links are a convenience; the queue still works
            log.warning("cannot read discovery.toml or seeds.toml: %s", exc)
            return {}
        return {s.key: list(s.pages) for s in sources}

    def regions(self) -> list[str]:
        names = list(self.settings.regions.values())
        if self.settings.global_region:
            names.append(self.settings.global_region)
        return list(dict.fromkeys(names))

    def page(self, title: str, body: str, msg: str = "") -> str:
        saved = f'<p class="saved" role="status">{h(msg)}</p>' if msg else ""
        return (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{h(title)} - Anthology admin</title><style>{STYLE}</style></head><body>"
            '<nav><a href="/">Dashboard</a><a href="/events">Events</a><a href="/media-waiting">Media</a>'
            '<a href="/queue">Review queue</a></nav>'
            f'<h1>{h(title)}</h1>{saved}{body}<script>{SCRIPT}</script></body></html>'
        )

    def hidden(self, **fields: Any) -> str:
        fields = {"token": self.token, **fields}
        return "".join(f'<input type="hidden" name="{h(k)}" value="{h(v)}">' for k, v in fields.items())

    # --- dashboard ---------------------------------------------------------

    def dashboard(self, conn: sqlite3.Connection, params: dict) -> str:
        def count(**filters: str) -> str:
            n = db.count_events(conn, filters)
            return f'<a href="{h(url("/events", filters))}">{n}</a>'

        def table(rows: list[tuple[str, str]]) -> str:
            return "<table>" + "".join(f"<tr><th>{h(k)}</th><td>{v}</td></tr>" for k, v in rows) + "</table>"

        work = [
            ("Drafts that need a check", count(check="1", status="active")),
            ("Contested drafts", count(contested="1", caption="draft", status="active")),
            ("Events with no selected media", count(nomedia="1", status="active")),
            ("Media waiting for a decision", f'<a href="/media-waiting">{db.count_waiting_media(conn)}</a>'),
            ("Open review-queue titles", f'<a href="/queue">{len(db.review_queue(conn))}</a>'),
        ]
        body = [
            "<h2>Work waiting</h2>", table(work),
            "<h2>Events by status</h2>", table([(s, count(status=s)) for s in db.STATUSES]),
            "<h2>Events by tier</h2>",
            table([("Tier 1", count(tier="1")), ("Tier 2", count(tier="2")), ("Tier 3", count(tier="3")),
                   ("No tier", count(tier="none"))]),
            "<h2>Captions by status</h2>",
            table([("Draft", count(caption="draft", status="active")),
                   ("Approved", count(caption="approved", status="active")),
                   ("No text", count(caption="none", status="active"))]),
            '<h2 id="targets">Missed coverage targets</h2>', self.missed_targets(),
        ]
        return self.page("Dashboard", "".join(body))

    def missed_targets(self) -> str:
        path = self.settings.report_dir / "coverage.json"
        try:
            report = json.loads(path.read_text())
            missed = [t for t in report["targets"] if t["met"] is False]
        except FileNotFoundError:
            return "<p>No coverage report yet; run <code>coverage</code>.</p>"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return f"<p>The coverage report cannot be read: {h(exc)}</p>"
        items = []
        for t in missed:
            kind, _, name = str(t.get("id", "")).partition(":")
            filters = {
                "region_share": {"region": name, "tier": "12", "status": "active"},
                "early_share_tier1": {"tier": "1", "status": "active", "sort": "date"},
                "domain_tier1": {"domain": name, "tier": "1", "status": "active"},
                "media": {"nomedia": "1", "status": "active"},
            }.get(kind, {})
            actual = t.get("actual")
            actual = f"{actual:.1%}" if isinstance(actual, float) else actual
            note = f" ({t['note']})" if t.get("note") else ""
            items.append(
                f'<li><a href="{h(url("/events", filters))}">{h(t.get("description"))}</a>: '
                f'{h(actual if actual is not None else "-")}{h(note)}</li>'
            )
        return (f"<p>{len(missed)} missed, report of {h(report.get('generated_at'))}.</p>"
                f"<ul>{''.join(items)}</ul>")

    # --- lists -------------------------------------------------------------

    def events(self, conn: sqlite3.Connection, params: dict) -> str:
        query = list_query(params)
        sort = query.get("sort", "rank")
        total = db.count_events(conn, query)
        rows = db.list_events(conn, query, sort=sort, limit=PAGE_SIZE,
                              offset=(page_number(query) - 1) * PAGE_SIZE)

        def select(name: str, label: str, choices: list[tuple[str, str]]) -> str:
            return (f"<label>{h(label)}<br><select name=\"{name}\">"
                    f"{options([('', 'any'), *choices], query.get(name))}</select></label>")

        def check(name: str, label: str) -> str:
            on = " checked" if query.get(name) else ""
            return f'<label><input type="checkbox" name="{name}" value="1"{on}> {h(label)}</label>'

        same = lambda values: [(v, v) for v in values]  # noqa: E731
        filters = "".join([
            f'<label>Title or Wikidata ID<br><input type="search" name="q" value="{h(query.get("q"))}"></label>',
            select("tier", "Tier", [("1", "1"), ("2", "2"), ("3", "3"), ("12", "1 or 2"), ("none", "none")]),
            select("status", "Status", [*same(db.STATUSES), ("active", "not rejected")]),
            select("era", "Era", [(slug, label) for slug, label, *_ in ERAS]),
            select("domain", "Domain", list(self.settings.domains.items())),
            select("region", "Region", same(self.regions())),
            select("kind", "Kind", same(KINDS)),
            select("caption", "Caption", [("draft", "draft"), ("approved", "approved"), ("none", "no text")]),
            f'<label>Sort<br><select name="sort">'
            f'{options([("rank", "rank"), ("date", "date"), ("title", "title")], sort)}</select></label><br>',
            check("check", "Needs a check"), check("contested", "Contested"),
            check("nomedia", "No media"), check("noregion", "No region"),
            '<button>Filter</button> <a href="/events">Clear</a>',
        ])
        back = urlencode(query)
        lines = []
        for e in rows:
            thumb = (f'<img class="thumb" loading="lazy" alt="" src="{h(media_url(e["thumbnail"]))}">'
                     if e["thumbnail"] else "")
            badges = [badge(f"text {e['text_status']}", "ok" if e["text_status"] == "approved" else "")
                      if e["text_status"] else badge("no text", "warn")]
            if e["text_needs_check"]:
                badges.append(badge("needs a check", "warn"))
            if e["text_contested"]:
                badges.append(badge("contested", "warn"))
            badges.append(badge(f"media {e['media_count']}") if e["media_count"] else badge("no media", "warn"))
            link = url(f"/event/{quote(e['qid'])}", {"back": back} if back else None)
            lines.append(
                f'<tr><td><input type="checkbox" name="qid" value="{h(e["qid"])}" aria-label="select"></td>'
                f'<td>{thumb}</td><td><a href="{h(link)}">{h(e["title"] or e["qid"])}</a></td>'
                f'<td>{h(e["display_date"])}</td><td>{h(e["tier"])}</td><td>{h(e["status"])}</td>'
                f'<td>{h(e["primary_domain"])}</td><td>{h(", ".join(e["regions"]))}</td>'
                f'<td>{"".join(badges)}</td></tr>'
            )
        table = (
            f'<form method="post" action="/bulk">{self.hidden(back=back)}<div class="scroll"><table>'
            '<tr><th><input type="checkbox" id="select-all" aria-label="select all on this page"></th><th></th>'
            "<th>Title</th><th>Date</th><th>Tier</th><th>Status</th><th>Domain</th><th>Regions</th><th></th></tr>"
            f'{"".join(lines)}</table></div><p><button>Approve selected events and texts...</button></p></form>'
        ) if rows else "<p>No events match.</p>"
        body = (f'<form class="filters" method="get" action="/events">{filters}</form>'
                f'{pager("/events", query, total, PAGE_SIZE)}{table}{pager("/events", query, total, PAGE_SIZE)}')
        return self.page("Events", body, params.get("msg", ""))

    def media_waiting(self, conn: sqlite3.Connection, params: dict) -> str:
        total = db.count_waiting_media(conn)
        query = list_query({"page": params.get("page", "")})
        rows = db.waiting_media(conn, limit=PAGE_SIZE, offset=(page_number(query) - 1) * PAGE_SIZE)
        items = []
        for m in rows:
            thumb = (f'<img loading="lazy" alt="" src="{h(media_url(m["thumbnail_path"]))}">'
                     if m["thumbnail_path"] else "<em>no stored thumbnail</em>")
            link = url(f"/event/{quote(m['qid'])}", anchor=f"media-{m['id']}")
            items.append(
                f'<div class="item"><div>{thumb}</div><div><a href="{h(link)}">{h(m["event_title"] or m["qid"])}</a>'
                f' (tier {h(m["event_tier"])})<br>{h(m["file"])}<br>{h(m["caption"])}</div></div>'
            )
        body = (pager("/media-waiting", query, total, PAGE_SIZE) + "".join(items)
                + pager("/media-waiting", query, total, PAGE_SIZE))
        return self.page("Media waiting for a decision", body)

    def queue(self, conn: sqlite3.Connection, params: dict) -> str:
        entries = db.review_queue(conn)
        query = list_query({"page": params.get("page", "")})
        start = (page_number(query) - 1) * QUEUE_PAGE_SIZE
        lines = []
        for r in entries[start:start + QUEUE_PAGE_SIZE]:
            pages = ", ".join(external(wikipedia_url(p), p) for p in self.source_pages.get(r["source"], []))
            lines.append(
                f'<tr><td>{external(wikipedia_url(r["title"]), r["title"])}</td>'
                f'<td>{h(r["channel"])}: {h(r["source"])}<br>{pages}</td><td>{h(r["reason"])}</td><td>'
                f'<form method="post" action="/queue">'
                f'{self.hidden(channel=r["channel"], source=r["source"], title=r["title"], page=page_number(query))}'
                '<button name="status" value="resolved">Resolved</button> '
                '<button name="status" value="dismissed">Dismiss</button></form></td></tr>'
            )
        body = (pager("/queue", query, len(entries), QUEUE_PAGE_SIZE)
                + '<div class="scroll"><table><tr><th>Title</th><th>Source</th><th>Reason</th><th></th></tr>'
                + "".join(lines) + "</table></div>")
        return self.page("Review queue", body, params.get("msg", ""))

    # --- one event ---------------------------------------------------------

    def event(self, conn: sqlite3.Connection, qid: str, params: dict) -> str:
        event = load_event(conn, qid)
        back = list_query(dict(parse_back(params.get("back", ""))))
        sort = back.get("sort", "rank")
        carry = {"back": urlencode(back)} if back else {}
        nav = [f'<a href="{h(url("/events", back))}">Back to the list</a>']
        for ident, label, forward in (("previous", "Previous", False), ("next", "Next", True)):
            other = db.neighbor_event(conn, back, qid, sort=sort, forward=forward)
            if other:
                nav.append(f'<a id="{ident}" href="{h(url(f"/event/{quote(other)}", carry))}">{label}</a>')
        keys = ("<p>Shortcuts: <kbd>a</kbd> approve event and text, then next; <kbd>r</kbd> reject the event; "
                "<kbd>n</kbd> next; <kbd>p</kbd> previous.</p>")
        common = self.hidden(**carry)
        action = f"/event/{quote(qid)}"
        body = "".join([
            f'<p class="pager">{" ".join(nav)}</p>{keys}',
            self._facts(conn, event, action, common),
            self._text(conn, qid, action, common),
            self._media(conn, qid, action, common, params.get("at", "")),
            self._links(conn, qid),
        ])
        return self.page(event["title"] or qid, body, params.get("msg", ""))

    def _facts(self, conn: sqlite3.Connection, event: dict, action: str, common: str) -> str:
        qid = event["qid"]
        overrides = db.get_overrides(conn, qid)

        def mark(field: str) -> str:
            if field not in overrides:
                return ""
            return (f' {badge("overridden", "warn")}<button form="clear" name="field" value="{field}" '
                    f'title="Clear the override of {field}">clear</button>')

        def was(field: str, value: str) -> str:
            return f'<input type="hidden" name="was_{field}" value="{h(value)}">'

        def text(field: str, size: int = 8) -> str:
            value = "" if event[field] is None else str(event[field])
            return (f"<label>{field}{mark(field)}<br>{was(field, value)}"
                    f'<input name="{field}" value="{h(value)}" size="{size}"></label>')

        def select(field: str, choices: list[tuple[str, str]]) -> str:
            value = "" if event[field] is None else str(event[field])
            return (f"<label>{field}{mark(field)}<br>{was(field, value)}"
                    f'<select name="{field}">{options(choices, value)}</select></label>')

        def boxes(field: str, choices: list[tuple[str, str]]) -> str:
            chosen = event[field]
            known = {c[0] for c in choices}
            choices = [*choices, *((v, v) for v in chosen if v not in known)]
            ticks = "".join(
                f'<label><input type="checkbox" name="{field}" value="{h(v)}"'
                f'{" checked" if v in chosen else ""}> {h(label)}</label>' for v, label in choices
            )
            return (f"<fieldset><legend>{field}{mark(field)}</legend>"
                    f"{was(field, json.dumps(chosen))}{ticks}</fieldset>")

        links = " | ".join(external(link["url"], link["title"]) for link in export.base_links(event))
        parent = ""
        if event["parent_qid"]:
            row = conn.execute("SELECT title FROM events WHERE qid = ?", (event["parent_qid"],)).fetchone()
            name = (row["title"] if row else None) or event["parent_qid"]
            parent = (f'<a href="/event/{h(quote(event["parent_qid"]))}">{h(name)}</a>' if row
                      else external(f"https://www.wikidata.org/wiki/{event['parent_qid']}", name))
        domains = list(self.settings.domains.items())
        tiers = [("1", "1"), ("2", "2"), ("3", "3")]
        if not event["tier"]:
            tiers.insert(0, ("", "-"))
        dates = "".join(text(f"{end}_{part}", 6) for end in ("start", "end") for part in DATE_PARTS)
        excluded = f" {badge(event['excluded_reason'], 'bad')}" if event["excluded_reason"] else ""
        return (
            f'<section id="facts"><h2>Facts</h2><p>{h(qid)} | {links} | {h(event["kind"])} | '
            f'<strong>{h(event["display_date"])}</strong> | tier {h(event["tier"])} | '
            f'status <strong>{h(event["status"])}</strong>{excluded}</p>'
            f'<p>{h(event["description"])}</p><p>Parent event: {parent or "none"}</p>'
            f'<form method="post" action="{h(action)}/status">{common}'
            '<button name="status" value="approved">Approve event</button> '
            f'<button id="reject" name="status" value="rejected">Reject event</button>{mark("status")}</form>'
            f'<form id="clear" method="post" action="{h(action)}/clear">{common}</form>'
            f'<form class="facts" data-edit method="post" action="{h(action)}/facts">{common}'
            f'{text("title", 40)}{text("display_date", 24)}'
            f'{select("kind", [("", "-"), *((k, k) for k in KINDS)])}'
            f'{select("primary_domain", [("", "-"), *domains])}'
            f'{select("tier", tiers)}'
            f'{select("status", [(s, s) for s in db.STATUSES])}{text("parent_qid", 12)}'
            f'{boxes("secondary_domains", domains)}{boxes("regions", [(r, r) for r in self.regions()])}'
            f"<details><summary>Start and end dates</summary><p>Years are astronomical (1 BCE is 0). "
            f"The display date is a separate field.</p>{dates}</details>"
            "<p><button>Save facts</button></p></form></section>"
        )

    def _text(self, conn: sqlite3.Connection, qid: str, action: str, common: str) -> str:
        t = db.text_for(conn, qid)
        start = f'<section id="text"><h2>Text</h2><form data-edit method="post" action="{h(action)}/text">{common}'
        next_button = ('<button id="approve-next" name="do" value="approve_next">'
                       "Approve event and text, then next</button>")
        if t is None:
            return f"{start}<p>No text drafted yet.</p>{next_button}</form></section>"
        summary_words = captions.word_count(t["summary"])
        caption_words = captions.word_count(t["caption"])

        def count(words: int, low: int, high: int) -> str:
            limit = f"{low} to {high}" if low else f"at most {high}"
            return badge(f"{words} words (limit: {limit})", "ok" if low <= words <= high else "warn")

        check = f'<p class="badge warn">Needs a check: {h(t["needs_check"])}</p>' if t["needs_check"] else ""
        sources = "".join(
            f"<li>{external(s.get('url'), s.get('title') or s.get('url') or 'source')}</li>" for s in t["sources"]
        )
        return (
            f'{start}<p>{badge(t["status"], "ok" if t["status"] == "approved" else "")}'
            f'{badge("contested", "warn") if t["contested"] else ""} '
            f'{"edited or approved by you" if t["edited_by"] == "owner" else "drafted by the pipeline"}</p>{check}'
            f'<p><label for="summary">Summary</label> {count(summary_words, 0, captions.SUMMARY_MAX_WORDS)}<br>'
            f'<textarea id="summary" name="summary" rows="3">\n{h(t["summary"])}</textarea></p>'
            f'<p><label for="caption">Caption</label> '
            f"{count(caption_words, captions.CAPTION_MIN_WORDS, captions.CAPTION_MAX_WORDS)}<br>"
            f'<textarea id="caption" name="caption" rows="12">\n{h(t["caption"])}</textarea></p>'
            f'<p><label><input type="checkbox" name="contested" value="1"'
            f'{" checked" if t["contested"] else ""}> Contested</label></p>'
            '<p><button name="do" value="save">Save text</button> '
            f'<button name="do" value="approve">Approve text</button> {next_button}</p></form>'
            f"<p>Credit: {h(t['credit'])}</p><ul>{sources}</ul></section>"
        )

    def _media(self, conn: sqlite3.Connection, qid: str, action: str, common: str, at: str) -> str:
        items = sorted(db.media_for(conn, qid), key=lambda m: (-(m["quality_score"] or 0), m["id"]))
        decisions = db.media_decisions(conn, qid)

        def card(m: dict) -> str:
            decision = decisions.get((m["source"], m["file"]))
            thumb = (f'<img loading="lazy" alt="" src="{h(media_url(m["thumbnail_path"]))}">'
                     if m["thumbnail_path"] else "<em>no stored thumbnail</em>")
            full = (f'<a href="{h(media_url(m["full_path"]))}" target="_blank">Open full size</a>'
                    if m["full_path"] else external(m["original_url"], "Open the original at its source"))
            made = ""
            if m["made_year"] is not None:
                made = "-".join(str(v) for v in (m["made_year"], m["made_month"], m["made_day"]) if v is not None)
            facts = [
                ("Type", m["type"]), ("Made", made), ("Depiction", m["depiction_label"]),
                ("License", None), ("Author", m["author"]), ("Attribution", m["attribution"]),
                ("Resolution", f"{m['width']} x {m['height']}" if m["width"] and m["height"] else None),
                ("Sensitive", "yes" if m["sensitive"] else "no"),
            ]
            rows = "".join(
                f"<li>{k}: {external(m['license_url'], m['license'] or '') if k == 'License' else h(v)}</li>"
                for k, v in facts
            )
            flags = badge(m["status"], "ok" if m["status"] == "selected" else "")
            if decision:
                flags += badge(f"you {decision} it", "warn")
            if m["low_resolution"]:
                flags += badge("low resolution", "warn")
            if decision == "approved" and not m["full_path"]:
                flags += badge("files are downloaded by the next media run", "warn")
            if m["rejected_reason"]:
                flags += badge(m["rejected_reason"], "bad")
            fields = f'{common}<input type="hidden" name="id" value="{m["id"]}">'
            return (
                f'<div class="item" id="media-{m["id"]}"><div>{thumb}</div><div>{flags}<br>'
                f"{external(m['source_url'], m['file'])} | {full}<ul>{rows}</ul>"
                f'<form data-edit method="post" action="{h(action)}/media-caption">{fields}'
                f'<label>One-line caption<br><input name="caption" size="60" value="{h(m["caption"])}"></label> '
                "<button>Save caption</button></form>"
                f'<form method="post" action="{h(action)}/media">{fields}'
                '<button name="decision" value="approved">Approve</button> '
                '<button name="decision" value="rejected">Reject</button></form></div></div>'
            )

        selected = "".join(card(m) for m in items if m["status"] == "selected") or "<p>No selected media.</p>"
        others = [m for m in items if m["status"] != "selected"]
        opened = " open" if any(at == f"media-{m['id']}" for m in others) else ""
        rest = (f"<details{opened}><summary>{len(others)} rejected and unselected candidates</summary>"
                f"{''.join(card(m) for m in others)}</details>") if others else ""
        return f'<section id="media"><h2>Media</h2>{selected}{rest}</section>'

    def _links(self, conn: sqlite3.Connection, qid: str) -> str:
        items = "".join(
            f"<li>{external(link['url'], link['title'])} ({h(link['kind'])})</li>" for link in db.links_for(conn, qid)
        )
        return f'<section id="links"><h2>Learn more</h2>{f"<ul>{items}</ul>" if items else "<p>No links.</p>"}</section>'

    # --- changes -----------------------------------------------------------

    def post_status(self, conn: sqlite3.Connection, qid: str, form: dict) -> str:
        status = one(form, "status")
        if status not in ("approved", "rejected"):
            raise HttpError(400, "unknown status")
        db.set_override(conn, qid, "status", status)
        return event_location(qid, form, f"Saved: status = {status}", "facts")

    def post_facts(self, conn: sqlite3.Connection, qid: str, form: dict) -> str:
        event = load_event(conn, qid)
        changes: dict[str, Any] = {}
        for field in sorted(db.OVERRIDABLE):
            if f"was_{field}" not in form:
                continue
            before = one(form, f"was_{field}")
            if field in db.JSON_FIELDS:
                old = json.loads(before)
                new = form.get(field, [])
                if set(new) != set(old):
                    # Keep the existing order: the first region ranks the event.
                    changes[field] = [v for v in old if v in new] + [v for v in new if v not in old]
                continue
            raw = one(form, field).strip()
            if raw != before.strip():
                changes[field] = self._parse_field(field, raw, event)
        for field, value in changes.items():
            db.set_override(conn, qid, field, value)
        saved = "; ".join(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in changes.items())
        return event_location(qid, form, f"Saved: {saved}" if saved else "Nothing changed.", "facts")

    def _parse_field(self, field: str, raw: str, event: dict) -> Any:
        """A form value as the type the column holds; ValueError when it is not valid."""
        part = field.rpartition("_")[2]
        if part in DATE_PARTS:
            if not raw:
                return None
            if not re.fullmatch(r"-?\d{1,11}", raw):
                raise ValueError(f"{field} must be a whole number")
            value = int(raw)
            low, high = DATE_RANGES.get(part, (value, value))
            if not low <= value <= high:
                raise ValueError(f"{field} must be from {low} to {high}")
            return value
        if field == "tier":
            if raw not in ("1", "2", "3"):
                raise ValueError("tier must be 1, 2 or 3")
            return int(raw)
        if field == "title" and not raw:
            raise ValueError("title cannot be empty")
        if field == "kind" and raw and raw not in KINDS:
            raise ValueError(f"unknown kind {raw!r}")
        if field == "primary_domain" and raw and raw not in self.settings.domains:
            raise ValueError(f"unknown domain {raw!r}")
        if field == "parent_qid" and raw and not re.fullmatch(r"Q\d+", raw):
            raise ValueError("parent_qid must be a Wikidata ID such as Q42")
        return raw or None

    def post_clear(self, conn: sqlite3.Connection, qid: str, form: dict) -> str:
        field = one(form, "field")
        if field not in db.OVERRIDABLE:
            raise HttpError(400, "unknown field")
        db.clear_override(conn, qid, field)
        msg = f"Cleared the override of {field}; the next pipeline run sets it again."
        return event_location(qid, form, msg, "facts")

    def post_text(self, conn: sqlite3.Connection, qid: str, form: dict) -> str:
        do = one(form, "do")
        if do not in ("save", "approve", "approve_next"):
            raise HttpError(400, "unknown action")
        text = db.text_for(conn, qid)
        edits: dict[str, Any] = {}
        if text is not None and "summary" in form and "caption" in form:
            edits = {k: one(form, k).replace("\r\n", "\n") for k in ("summary", "caption")}
            edits["contested"] = "contested" in form
        if do == "approve_next":
            back = list_query(dict(parse_back(one(form, "back"))))
            following = db.neighbor_event(conn, back, qid, sort=back.get("sort", "rank"))
            db.set_override(conn, qid, "status", "approved")
            if text is not None:
                db.edit_text(conn, qid, approve=True, **edits)
            done = f"Approved {load_event(conn, qid)['title'] or qid}" + (" and its text." if text else ".")
            if following:
                return url(f"/event/{quote(following)}",
                           {**({"back": urlencode(back)} if back else {}), "msg": done})
            return event_location(qid, form, f"{done} It was the last in the list.", "text")
        if text is None:
            raise HttpError(400, "there is no text to change")
        db.edit_text(conn, qid, approve=do == "approve", **edits)
        msg = "Saved: text approved." if do == "approve" else "Saved: summary, caption and contested flag."
        return event_location(qid, form, msg, "text")

    def _media_item(self, conn: sqlite3.Connection, qid: str, form: dict) -> int:
        raw = one(form, "id")
        for m in db.media_for(conn, qid):
            if str(m["id"]) == raw:
                return m["id"]
        raise HttpError(400, "no such media item for this event")

    def post_media(self, conn: sqlite3.Connection, qid: str, form: dict) -> str:
        media_id = self._media_item(conn, qid, form)
        decision = one(form, "decision")
        if decision not in db.MEDIA_DECISIONS:
            raise HttpError(400, "unknown decision")
        before = pipeline.override(conn, media_id, decision, self.media_dir)
        msg = f"Saved: {before['file']} {decision}."
        return event_location(qid, form, msg, f"media-{media_id}")

    def post_media_caption(self, conn: sqlite3.Connection, qid: str, form: dict) -> str:
        media_id = self._media_item(conn, qid, form)
        caption = " ".join(one(form, "caption").split())
        db.set_media_caption(conn, media_id, caption)
        return event_location(qid, form, f"Saved: caption \u201c{caption}\u201d", f"media-{media_id}")

    def post_bulk(self, conn: sqlite3.Connection, form: dict) -> str:
        """Confirm first, then approve exactly the events ticked on the page."""
        back = list_query(dict(parse_back(one(form, "back"))))
        qids = list(dict.fromkeys(form.get("qid", [])))
        if not qids:
            raise Redirect(url("/events", {**back, "msg": "Nothing was selected."}))
        if len(qids) > PAGE_SIZE:
            raise HttpError(400, f"at most {PAGE_SIZE} events at a time")
        events, texts, flagged = [], [], 0
        for qid in qids:
            event = load_event(conn, qid)
            if event["status"] != "approved":
                events.append(event)
            text = db.text_for(conn, qid)
            if text is not None and text["status"] != "approved":
                texts.append(qid)
                flagged += text["needs_check"] is not None
        if one(form, "confirm") != "yes":
            hidden = self.hidden(back=urlencode(back), confirm="yes") + "".join(
                f'<input type="hidden" name="qid" value="{h(q)}">' for q in qids)
            titles = "".join(f"<li>{h(load_event(conn, q)['title'] or q)}</li>" for q in qids)
            warning = (f'<p class="badge warn">{flagged} of the texts still need a check.</p>' if flagged else "")
            body = (f"<p>This will approve <strong>{len(events)} events</strong> and "
                    f"<strong>{len(texts)} texts</strong> from {len(qids)} selected.</p>{warning}<ul>{titles}</ul>"
                    f'<form method="post" action="/bulk">{hidden}<button>Approve</button> '
                    f'<a href="{h(url("/events", back))}">Cancel</a></form>')
            return body
        for event in events:
            db.set_override(conn, event["qid"], "status", "approved")
        for qid in texts:
            db.edit_text(conn, qid, approve=True)
        conn.commit()
        raise Redirect(url("/events", {**back, "msg": f"Approved {len(events)} events and {len(texts)} texts."}))

    def post_queue(self, conn: sqlite3.Connection, form: dict) -> str:
        status, title = one(form, "status"), one(form, "title")
        changed = db.set_queue_status(conn, channel=one(form, "channel"), source=one(form, "source"),
                                      title=title, status=status)
        msg = f"Saved: {title} {status}." if changed else "That title was no longer open."
        return url("/queue", {**list_query({"page": one(form, "page")}), "msg": msg})

    # --- requests ----------------------------------------------------------

    def get(self, path: str, params: dict) -> str:
        pages = {"/": self.dashboard, "/events": self.events, "/media-waiting": self.media_waiting,
                 "/queue": self.queue}
        match = re.fullmatch(r"/event/(Q\d+)", path)
        if path not in pages and not match:
            raise HttpError(404, "no such page")
        conn = db.connect(self.database)
        try:
            return self.event(conn, match[1], params) if match else pages[path](conn, params)
        finally:
            conn.close()

    def post(self, path: str, form: dict) -> str:
        """Make one change and commit it; returns the address to go to next."""
        actions = {"status": self.post_status, "facts": self.post_facts, "clear": self.post_clear,
                   "text": self.post_text, "media": self.post_media, "media-caption": self.post_media_caption}
        match = re.fullmatch(r"/event/(Q\d+)/([a-z-]+)", path)
        if not (path in ("/bulk", "/queue") or (match and match[2] in actions)):
            raise HttpError(404, "no such action")
        conn = db.connect(self.database)
        try:
            if path == "/bulk":
                # Only the confirmation step returns a page instead of redirecting.
                raise PageResult(self.page("Confirm approval", self.post_bulk(conn, form)))
            if match:
                load_event(conn, match[1])
                location = actions[match[2]](conn, match[1], form)
            else:
                location = self.post_queue(conn, form)
            conn.commit()
            return location
        except ValueError as exc:
            raise HttpError(400, str(exc)) from exc
        finally:
            conn.close()  # anything uncommitted is rolled back

    def media_file(self, path: str) -> Path:
        """The file behind a /media/ address, only if it is inside the media folder."""
        relative = unquote(path[len("/media/"):])
        try:
            root = self.media_dir.resolve()
            target = (root / relative).resolve()
            if not target.is_relative_to(root):
                raise HttpError(403, "outside the media folder")
            if not target.is_file():
                raise HttpError(404, "no such file")
        except (OSError, ValueError) as exc:
            raise HttpError(404, "no such file") from exc
        return target


class PageResult(Exception):
    """A POST that answers with a page (the bulk confirmation)."""

    def __init__(self, html: str):
        super().__init__("page")
        self.html = html


def wikipedia_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="")


def parse_back(back: str) -> list[tuple[str, str]]:
    return [(k, v[0]) for k, v in parse_qs(back).items()]


def load_event(conn: sqlite3.Connection, qid: str) -> dict:
    row = conn.execute("SELECT * FROM events WHERE qid = ?", (qid,)).fetchone()
    if row is None:
        raise HttpError(404, f"no event {qid}")
    return db.event_row_to_dict(row)


def event_location(qid: str, form: dict, msg: str, anchor: str) -> str:
    """Back to the same place on the event page, saying what was saved."""
    back = list_query(dict(parse_back(one(form, "back"))))
    query = {**({"back": urlencode(back)} if back else {}), "msg": msg, "at": anchor}
    return url(f"/event/{quote(qid)}", query, anchor)


# --- HTTP ----------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server: "AdminServer"
    timeout = 60

    def log_message(self, format: str, *args: Any) -> None:
        log.info(format, *args)

    def _send(self, status: int, body: bytes, content_type: str, headers: Optional[dict] = None) -> None:
        self.send_response(status)
        sent = {
            "Content-Type": content_type,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "same-origin",
            **(headers or {}),
        }
        for name, value in sent.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_page(self, status: int, html: str) -> None:
        self._send(status, html.encode("utf-8", "replace"), "text/html; charset=utf-8",
                   {"Content-Security-Policy": CONTENT_POLICY})

    def _redirect(self, location: str) -> None:
        self._send(303, b"", "text/plain", {"Location": location})

    def _check_host(self) -> str:
        """Refuse a Host that is a domain name other than this computer's.

        A hostile site can point its own domain at this server, but it cannot
        make a browser send an IP address or "localhost" as its Host.
        """
        host = self.headers.get("Host", "")
        try:
            parts = urlsplit(f"//{host}")
            name, port = parts.hostname or "", parts.port or 80
        except ValueError:
            name, port = "", 0
        known = {"localhost", self.server.bind_host.lower(), socket.gethostname().lower()}
        try:
            ipaddress.ip_address(name)
            known.add(name)
        except ValueError:
            pass
        if name not in known or port != self.server.server_address[1]:
            raise HttpError(403, "unknown Host")
        return host

    def _form(self) -> dict[str, list[str]]:
        """The posted fields, once the request is known to come from these pages."""
        host = self._check_host()
        origin = self.headers.get("Origin")
        if origin is None:
            referer = urlsplit(self.headers.get("Referer", ""))
            origin = f"{referer.scheme}://{referer.netloc}"
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"\d{1,9}", length) or int(length) > MAX_BODY:
            raise HttpError(400, "bad request size")
        # Read before refusing, so the browser receives the answer.
        body = self.rfile.read(int(length)).decode("utf-8", "replace")
        if origin != f"http://{host}":
            raise HttpError(403, "the request did not come from this screen")
        form = parse_qs(body, keep_blank_values=True)
        if not hmac.compare_digest(one(form, "token").encode(), self.server.admin.token.encode()):
            raise HttpError(403, "missing or old token; reload the page and try again")
        return form

    def _handle(self, respond) -> None:
        try:
            respond()
        except Redirect as r:
            self._redirect(r.location)
        except PageResult as r:
            self._send_page(200, r.html)
        except HttpError as exc:
            self._send_page(exc.status, self.server.admin.page("Not done", f"<p>{h(exc.message)}</p>"))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # the screen stays up whatever one request does
            log.exception("admin request failed")
            self._send_page(500, self.server.admin.page("Error", f"<p>{h(exc)}</p>"))

    def do_GET(self) -> None:
        def respond() -> None:
            self._check_host()
            target = urlsplit(self.path)
            if target.path.startswith("/media/"):
                path = self.server.admin.media_file(target.path)
                kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                self._send(200, path.read_bytes(), kind, {
                    "Cache-Control": "private, max-age=300",
                    "Content-Security-Policy": "default-src 'none'; sandbox",
                })
                return
            params = dict(parse_back(target.query))
            self._send_page(200, self.server.admin.get(target.path, params))

        self._handle(respond)

    def do_POST(self) -> None:
        def respond() -> None:
            form = self._form()
            self._redirect(self.server.admin.post(urlsplit(self.path).path, form))

        self._handle(respond)


class AdminServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, admin: Admin, host: str, port: int):
        self.admin = admin
        self.bind_host = host
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, port), Handler)

    @property
    def address(self) -> str:
        host = f"[{self.bind_host}]" if ":" in self.bind_host else self.bind_host
        return f"http://{host}:{self.server_address[1]}"


def make_server(settings: Settings, database: Path | str, media_dir: Path | str, *,
                host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> AdminServer:
    return AdminServer(Admin(settings, database, media_dir), host, port)


def serve(settings: Settings, database: Path | str, media_dir: Path | str, *,
          host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> int:
    """Run the screen until interrupted."""
    with make_server(settings, database, media_dir, host=host, port=port) as server:
        if host not in LOCAL_HOSTS:
            print(f"WARNING: listening on {host}. The review screen has no password: anyone who can "
                  "reach this computer on the network can read and change your data.", flush=True)
        print(f"review screen: {server.address} (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("stopped")
    return 0
