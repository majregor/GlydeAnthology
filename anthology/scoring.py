"""Significance scoring, per-bucket ranking, tiers and curation status.

S = w1*languages + w2*views + w3*lists + w4*links, each signal log-scaled
and normalized to 0-1. The rank blends S's percentile inside its
(era, region) bucket with the global S, so ancient and non-Western events
are not crowded out by recent, well-documented ones. Manual tier and status
overrides are never replaced (NF-3).
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import db
from .config import ScoringSettings
from .dates import era_of

EDITORIAL_CHANNELS = ("D2", "D3", "D4")
SIGNALS = ("languages", "views", "lists", "links")


def log_normalize(values: list[float]) -> list[float]:
    """log1p-scale non-negative values and divide by the largest, giving 0-1."""
    logged = [math.log1p(max(v or 0.0, 0.0)) for v in values]
    top = max(logged, default=0.0)
    if top <= 0:
        return [0.0] * len(values)
    return [v / top for v in logged]


def combine(signals: dict[str, float], cfg: ScoringSettings) -> float:
    weights = {
        "languages": cfg.w_languages,
        "views": cfg.w_views,
        "lists": cfg.w_lists,
        "links": cfg.w_links,
    }
    total = sum(weights.values())
    if total <= 0:
        return 0.0
    return sum(weights[k] * signals.get(k, 0.0) for k in weights) / total


def bucket_percentiles(scores: dict[str, float], buckets: dict[str, tuple]) -> dict[str, float]:
    """Share of events in the same bucket scoring at or below each event (top = 1.0)."""
    members: dict[tuple, list[float]] = defaultdict(list)
    for qid, s in scores.items():
        members[buckets[qid]].append(s)
    out = {}
    for qid, s in scores.items():
        peers = members[buckets[qid]]
        out[qid] = sum(1 for p in peers if p <= s) / len(peers)
    return out


def bucket_of(event: dict) -> tuple[str, str]:
    year = event.get("start_year")
    era = era_of(year) if year is not None else "undated"
    regions = event.get("regions") or []
    return era, regions[0] if regions else "Unknown"


def is_complete(event: dict) -> bool:
    """Complete enough to auto-approve without review."""
    return bool(
        event.get("title")
        and event.get("kind")
        and event.get("start_year") is not None
        and event.get("start_precision") is not None
        and event.get("primary_domain")
        and event.get("regions")
        and not event.get("date_conflict")
    )


@dataclass
class ScoreResult:
    scored: int = 0
    tiers: Counter = field(default_factory=Counter)
    statuses: Counter = field(default_factory=Counter)


def _manual(conn: sqlite3.Connection, field_name: str) -> dict[str, object]:
    return {
        r["qid"]: json.loads(r["value"])
        for r in conn.execute("SELECT qid, value FROM manual_overrides WHERE field = ?", (field_name,))
    }


def score_all(conn: sqlite3.Connection, cfg: ScoringSettings) -> ScoreResult:
    events = db.iter_events(conn)
    manual_tier = _manual(conn, "tier")
    manual_status = _manual(conn, "status")
    result = ScoreResult()

    # Events matching the exclusion list are rejected unless the owner says otherwise.
    for e in events:
        if e["excluded_reason"] and e["qid"] not in manual_status:
            conn.execute("UPDATE events SET status = 'rejected', tier = NULL WHERE qid = ?", (e["qid"],))
            result.statuses["rejected"] += 1
    active = [e for e in events if not e["excluded_reason"]]

    lists = Counter()
    placeholders = ",".join("?" * len(EDITORIAL_CHANNELS))
    for r in conn.execute(
        f"SELECT qid, COUNT(DISTINCT channel || '|' || source) AS n FROM discovery_records "
        f"WHERE channel IN ({placeholders}) GROUP BY qid",
        EDITORIAL_CHANNELS,
    ):
        lists[r["qid"]] = r["n"]

    raw = {
        "languages": [e["wikipedia_languages"] or 0 for e in active],
        "views": [e["pageviews"] or 0 for e in active],
        "lists": [lists[e["qid"]] for e in active],
        "links": [e["inbound_links"] or 0 for e in active],
    }
    norm = {k: log_normalize(v) for k, v in raw.items()}
    scores = {
        e["qid"]: combine({k: norm[k][i] for k in SIGNALS}, cfg)
        for i, e in enumerate(active)
    }
    buckets = {e["qid"]: bucket_of(e) for e in active}
    pct = bucket_percentiles(scores, buckets)
    bw = min(max(cfg.bucket_weight, 0.0), 1.0)
    rank = {q: bw * pct[q] + (1 - bw) * scores[q] for q in scores}

    # Manual tiers take their slots first; automatic tiers fill what is left.
    manual_counts = Counter(t for q, t in manual_tier.items() if q in rank)
    cap1 = max(cfg.tier1_size - manual_counts[1], 0)
    cap2 = max(cfg.tier2_size - manual_counts[2], 0)
    order = sorted(
        (q for q in rank if q not in manual_tier),
        key=lambda q: (-rank[q], -scores[q], q),
    )
    tiers: dict[str, int] = {}
    for i, q in enumerate(order):
        tiers[q] = 1 if i < cap1 else 2 if i < cap1 + cap2 else 3
    for q, t in manual_tier.items():
        if q in rank:
            tiers[q] = t  # type: ignore[assignment]

    for e in active:
        q = e["qid"]
        tier = tiers[q]
        if q in manual_status:
            status = manual_status[q]
        elif tier in (1, 2) and is_complete(e):
            status = "auto_approved"
        else:
            status = "needs_review"
        conn.execute(
            "UPDATE events SET significance = ?, bucket_percentile = ?, rank_score = ?, tier = ?, status = ? WHERE qid = ?",
            (scores[q], pct[q], rank[q], tier, status, q),
        )
        result.scored += 1
        result.tiers[tier] += 1
        result.statuses[status] += 1
    conn.commit()
    return result
