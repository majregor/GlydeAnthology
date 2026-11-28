"""Fetch the reader-interest and connectedness signals for scoring.

- Reader interest: median monthly English Wikipedia page views over the last
  N full months (the median smooths out news spikes).
- Connectedness: number of English Wikipedia articles linking to the article.

Language coverage comes from the sweep itself; editorial judgment comes from
discovery records of channels D2-D4.
"""

from __future__ import annotations

import logging
import sqlite3
import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional
from urllib.parse import quote

from . import db
from .config import Settings
from .httpclient import NotFound

log = logging.getLogger(__name__)

PAGEVIEWS_URL = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/en.wikipedia/all-access/user"
MEDIAWIKI_API = "https://en.wikipedia.org/w/api.php"


def month_window(today: date, months: int) -> tuple[str, str]:
    """First day of the month `months` before `today`'s month, and the last full month's start."""
    first_this = today.replace(day=1)
    last_full = (first_this - timedelta(days=1)).replace(day=1)
    y, m = last_full.year, last_full.month - (months - 1)
    while m <= 0:
        m += 12
        y -= 1
    return f"{y:04d}{m:02d}01", last_full.strftime("%Y%m%d")


def median_monthly_views(client, title: str, today: date, months: int) -> float:
    start, end = month_window(today, months)
    article = quote(title.replace(" ", "_"), safe="")
    try:
        data = client.request_json(f"{PAGEVIEWS_URL}/{article}/monthly/{start}/{end}")
    except NotFound:
        return 0.0
    views = [int(i.get("views", 0)) for i in data.get("items", [])]
    return float(statistics.median(views)) if views else 0.0


def inbound_link_count(client, title: str) -> int:
    data = client.request_json(MEDIAWIKI_API, params={
        "action": "query",
        "list": "search",
        "srsearch": f'linksto:"{title}"',
        "srnamespace": 0,
        "srlimit": 1,
        "srinfo": "totalhits",
        "srprop": "",
        "format": "json",
    })
    return int(data.get("query", {}).get("searchinfo", {}).get("totalhits", 0))


@dataclass
class EnrichResult:
    updated: int = 0
    failed: int = 0


def enrich(
    conn: sqlite3.Connection,
    client,
    settings: Settings,
    *,
    force: bool = False,
    today: Optional[date] = None,
    limit: Optional[int] = None,
    progress: Callable[[str], None] = lambda msg: log.info(msg),
) -> EnrichResult:
    """Refresh page views and inbound links. Safe to stop and re-run (NF-2)."""
    today = today or datetime.now(timezone.utc).date()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=settings.signals.refresh_after_days)).isoformat()
    where = "enwiki_title IS NOT NULL AND excluded_reason IS NULL"
    params: list = []
    if not force:
        where += " AND (signals_updated_at IS NULL OR signals_updated_at < ?)"
        params.append(cutoff)
    rows = conn.execute(
        f"SELECT qid, enwiki_title FROM events WHERE {where} ORDER BY qid", params
    ).fetchall()
    if limit is not None:
        rows = rows[:limit]
    result = EnrichResult()
    for n, row in enumerate(rows, 1):
        try:
            views = median_monthly_views(client, row["enwiki_title"], today, settings.signals.pageview_months)
            links = inbound_link_count(client, row["enwiki_title"])
        except Exception as exc:  # one failed article never stops the run
            log.warning("signals for %s failed: %s", row["qid"], exc)
            result.failed += 1
            continue
        conn.execute(
            "UPDATE events SET pageviews = ?, inbound_links = ?, signals_updated_at = ? WHERE qid = ?",
            (views, links, db.now(), row["qid"]),
        )
        result.updated += 1
        if n % 50 == 0:
            conn.commit()
            progress(f"signals: {n}/{len(rows)}")
    conn.commit()
    return result
