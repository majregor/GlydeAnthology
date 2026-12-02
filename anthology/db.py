"""SQLite storage for the event backbone.

- Events are keyed by Wikidata ID (ED-1) and upserted, so re-runs never
  duplicate them (ED-2).
- Every channel/source that found an event is recorded (ED-3).
- Manual edits live in `manual_overrides` and always win over automated
  values, on every re-run (NF-3).
- Runs and their time slices are tracked so a crashed run resumes (NF-2).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .dates import HistDate

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    qid TEXT PRIMARY KEY,
    title TEXT,
    description TEXT,
    kind TEXT,
    start_year INTEGER,
    start_month INTEGER,
    start_day INTEGER,
    start_precision INTEGER,
    end_year INTEGER,
    end_month INTEGER,
    end_day INTEGER,
    end_precision INTEGER,
    display_date TEXT,
    primary_domain TEXT,
    secondary_domains TEXT NOT NULL DEFAULT '[]',
    regions TEXT NOT NULL DEFAULT '[]',
    lat REAL,
    lon REAL,
    parent_qid TEXT,
    classes TEXT NOT NULL DEFAULT '[]',
    countries TEXT,
    enwiki_title TEXT,
    sitelinks INTEGER,
    wikipedia_languages INTEGER,
    pageviews REAL,
    inbound_links INTEGER,
    signals_updated_at TEXT,
    significance REAL,
    bucket_percentile REAL,
    rank_score REAL,
    tier INTEGER,
    status TEXT NOT NULL DEFAULT 'candidate',
    date_conflict INTEGER NOT NULL DEFAULT 0,
    excluded_reason TEXT,
    auto_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_start ON events(start_year);

CREATE TABLE IF NOT EXISTS discovery_records (
    qid TEXT NOT NULL REFERENCES events(qid),
    channel TEXT NOT NULL,
    source TEXT NOT NULL,
    first_found TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY (qid, channel, source)
);

CREATE TABLE IF NOT EXISTS manual_overrides (
    qid TEXT NOT NULL,
    field TEXT NOT NULL,
    value TEXT,
    edited_at TEXT NOT NULL,
    PRIMARY KEY (qid, field)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS run_slices (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    slice_key TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, slice_key)
);

CREATE TABLE IF NOT EXISTS run_candidates (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    channel TEXT NOT NULL,
    qid TEXT NOT NULL,
    title TEXT,
    outcome TEXT NOT NULL,
    reason TEXT,
    PRIMARY KEY (run_id, channel, qid)
);

-- Cached Wikidata class hierarchy: direct superclasses (P279) per class.
CREATE TABLE IF NOT EXISTS class_parents (
    qid TEXT PRIMARY KEY,
    parents TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

-- Cached continents (P30) of countries, used to derive an event's region.
CREATE TABLE IF NOT EXISTS country_continents (
    qid TEXT PRIMARY KEY,
    continents TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

-- Candidates from the editorial channels (D2-D4) that could not be resolved
-- to a Wikidata ID (ED-1). They wait here for the owner instead of being lost.
CREATE TABLE IF NOT EXISTS review_queue (
    channel TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_run_id INTEGER,
    PRIMARY KEY (channel, source, title)
);
"""

# Columns a sweep writes. Their hash decides whether an event "changed".
AUTO_FIELDS = (
    "title", "description", "kind",
    "start_year", "start_month", "start_day", "start_precision",
    "end_year", "end_month", "end_day", "end_precision",
    "display_date", "primary_domain", "secondary_domains", "regions",
    "lat", "lon", "parent_qid", "classes", "countries", "enwiki_title",
    "sitelinks", "wikipedia_languages", "date_conflict",
)

# Columns the owner may override by hand.
OVERRIDABLE = {
    "title", "kind",
    "start_year", "start_month", "start_day", "start_precision",
    "end_year", "end_month", "end_day", "end_precision",
    "display_date", "primary_domain", "secondary_domains", "regions",
    "parent_qid", "tier", "status",
}

JSON_FIELDS = {"secondary_domains", "regions", "classes", "countries"}

STATUSES = ("candidate", "auto_approved", "needs_review", "approved", "rejected")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(events)")}
    if "countries" not in columns:  # databases created before reclassify existed
        conn.execute("ALTER TABLE events ADD COLUMN countries TEXT")
    return conn


def _encode(field: str, value: Any) -> Any:
    if field in JSON_FIELDS:
        return json.dumps(list(value or []))
    return value


def _auto_hash(record: dict) -> str:
    payload = {f: record.get(f) for f in AUTO_FIELDS}
    for f in JSON_FIELDS:
        if f in payload:
            payload[f] = list(payload[f] or [])
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def get_overrides(conn: sqlite3.Connection, qid: str) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT field, value FROM manual_overrides WHERE qid = ?", (qid,)
    ).fetchall()
    return {r["field"]: json.loads(r["value"]) for r in rows}


def upsert_event(
    conn: sqlite3.Connection,
    record: dict,
    *,
    channel: str,
    source: str,
    run_id: Optional[int] = None,
) -> str:
    """Insert or update an event from an automated channel.

    Returns "new", "changed" or "unchanged". Manually overridden fields keep
    their override value whatever the channel reports.
    """
    qid = record["qid"]
    ts = now()
    new_hash = _auto_hash(record)
    overrides = get_overrides(conn, qid)
    fields = [f for f in AUTO_FIELDS if f in record]
    values = {f: overrides[f] if f in overrides else record[f] for f in fields}

    existing = conn.execute(
        "SELECT auto_hash FROM events WHERE qid = ?", (qid,)
    ).fetchone()
    if existing is None:
        outcome = "new"
        for f, v in overrides.items():  # overrides made before first sweep
            if f in OVERRIDABLE:
                values[f] = v
        cols = ["qid", *values.keys(), "auto_hash", "created_at", "updated_at"]
        params = [qid, *(_encode(f, v) for f, v in values.items()), new_hash, ts, ts]
        conn.execute(
            f"INSERT INTO events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            params,
        )
    elif existing["auto_hash"] == new_hash:
        outcome = "unchanged"
    else:
        outcome = "changed"
        sets = ", ".join(f"{f} = ?" for f in values)
        params = [*(_encode(f, v) for f, v in values.items()), new_hash, ts, qid]
        conn.execute(
            f"UPDATE events SET {sets}, auto_hash = ?, updated_at = ? WHERE qid = ?",
            params,
        )

    conn.execute(
        "UPDATE events SET excluded_reason = NULL WHERE qid = ? AND excluded_reason IS NOT NULL",
        (qid,),
    )
    conn.execute(
        """INSERT INTO discovery_records (qid, channel, source, first_found, last_seen)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (qid, channel, source) DO UPDATE SET last_seen = excluded.last_seen""",
        (qid, channel, source, ts, ts),
    )
    if run_id is not None:
        record_candidate(conn, run_id, channel, qid, record.get("title"), outcome)
    return outcome


def add_discovery_record(conn: sqlite3.Connection, qid: str, *, channel: str, source: str) -> None:
    """Note that `source` also lists an event that is already stored (ED-3)."""
    ts = now()
    conn.execute(
        """INSERT INTO discovery_records (qid, channel, source, first_found, last_seen)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (qid, channel, source) DO UPDATE SET last_seen = excluded.last_seen""",
        (qid, channel, source, ts, ts),
    )


def queue_unresolved(
    conn: sqlite3.Connection, *, channel: str, source: str, title: str, reason: str,
    run_id: Optional[int] = None,
) -> None:
    """Put a candidate without a Wikidata ID in the review queue (ED-1)."""
    ts = now()
    conn.execute(
        """INSERT INTO review_queue (channel, source, title, reason, status, first_seen, last_seen, last_run_id)
           VALUES (?, ?, ?, ?, 'open', ?, ?, ?)
           ON CONFLICT (channel, source, title) DO UPDATE SET
             reason = excluded.reason, status = 'open', last_seen = excluded.last_seen,
             last_run_id = excluded.last_run_id""",
        (channel, source, title, reason, ts, ts, run_id),
    )


def resolve_queued(conn: sqlite3.Connection, *, channel: str, source: str, title: str) -> None:
    """Close a queue entry once its title resolves on a later run."""
    conn.execute(
        "UPDATE review_queue SET status = 'resolved', last_seen = ? "
        "WHERE channel = ? AND source = ? AND title = ? AND status = 'open'",
        (now(), channel, source, title),
    )


def review_queue(conn: sqlite3.Connection, status: str = "open") -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM review_queue WHERE status = ? ORDER BY channel, source, title", (status,)
    )]


def mark_excluded(conn: sqlite3.Connection, qid: str, reason: str) -> bool:
    """Flag a stored event as matching the exclusion list. Returns True if it existed."""
    cur = conn.execute(
        "UPDATE events SET excluded_reason = ?, updated_at = ? WHERE qid = ?",
        (reason, now(), qid),
    )
    return cur.rowcount > 0


def record_candidate(
    conn: sqlite3.Connection,
    run_id: int,
    channel: str,
    qid: str,
    title: Optional[str],
    outcome: str,
    reason: Optional[str] = None,
) -> None:
    conn.execute(
        """INSERT INTO run_candidates (run_id, channel, qid, title, outcome, reason)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (run_id, channel, qid) DO UPDATE SET
             title = excluded.title, outcome = excluded.outcome, reason = excluded.reason""",
        (run_id, channel, qid, title, outcome, reason),
    )


def set_override(conn: sqlite3.Connection, qid: str, field: str, value: Any) -> None:
    """Store a manual edit and apply it to the event immediately.

    `field` may be any OVERRIDABLE column, or "start"/"end" with a HistDate
    (or its dict form) to override all four date columns at once.
    """
    if field in ("start", "end"):
        date = value if isinstance(value, HistDate) else HistDate.from_dict(value)
        parts = date.to_dict() if date else {"year": None, "month": None, "day": None, "precision": None}
        for part, v in parts.items():
            set_override(conn, qid, f"{field}_{part}", v)
        return
    if field not in OVERRIDABLE:
        raise ValueError(f"{field!r} cannot be overridden; choose from {sorted(OVERRIDABLE)}")
    if field == "status" and value not in STATUSES:
        raise ValueError(f"unknown status {value!r}; choose from {STATUSES}")
    if field == "tier" and value not in (1, 2, 3, None):
        raise ValueError("tier must be 1, 2 or 3")
    ts = now()
    conn.execute(
        """INSERT INTO manual_overrides (qid, field, value, edited_at) VALUES (?, ?, ?, ?)
           ON CONFLICT (qid, field) DO UPDATE SET value = excluded.value, edited_at = excluded.edited_at""",
        (qid, field, json.dumps(value), ts),
    )
    conn.execute(
        f"UPDATE events SET {field} = ?, updated_at = ? WHERE qid = ?",
        (_encode(field, value), ts, qid),
    )


def clear_override(conn: sqlite3.Connection, qid: str, field: str) -> None:
    """Forget a manual edit; the next automated run restores its own value."""
    fields = [f"{field}_{p}" for p in ("year", "month", "day", "precision")] if field in ("start", "end") else [field]
    conn.executemany(
        "DELETE FROM manual_overrides WHERE qid = ? AND field = ?",
        [(qid, f) for f in fields],
    )
    # Force the next sweep to rewrite the automated value.
    conn.execute("UPDATE events SET auto_hash = NULL WHERE qid = ?", (qid,))


def event_row_to_dict(row: sqlite3.Row) -> dict:
    out = dict(row)
    for f in JSON_FIELDS:
        out[f] = json.loads(out[f]) if out.get(f) else []
    return out


def iter_events(conn: sqlite3.Connection, where: str = "", params: Iterable = ()) -> list[dict]:
    sql = "SELECT * FROM events"
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY start_year, start_month, start_day, qid"
    return [event_row_to_dict(r) for r in conn.execute(sql, tuple(params))]


def channels_for(conn: sqlite3.Connection, qid: str) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT channel FROM discovery_records WHERE qid = ? ORDER BY channel", (qid,)
    )
    return [r["channel"] for r in rows]


# --- runs and resumability -------------------------------------------------

def start_run(conn: sqlite3.Connection, channel: str, *, resume: bool = True) -> tuple[int, bool]:
    """Return (run_id, resumed). Resumes the latest unfinished run of `channel`."""
    if resume:
        row = conn.execute(
            "SELECT id FROM runs WHERE channel = ? AND status = 'running' ORDER BY id DESC LIMIT 1",
            (channel,),
        ).fetchone()
        if row:
            return row["id"], True
    else:
        conn.execute(
            "UPDATE runs SET status = 'abandoned', finished_at = ? WHERE channel = ? AND status = 'running'",
            (now(), channel),
        )
    cur = conn.execute(
        "INSERT INTO runs (channel, started_at) VALUES (?, ?)", (channel, now())
    )
    conn.commit()
    return int(cur.lastrowid), False


def finish_run(conn: sqlite3.Connection, run_id: int, status: str = "finished") -> None:
    conn.execute(
        "UPDATE runs SET status = ?, finished_at = ? WHERE id = ?", (status, now(), run_id)
    )
    conn.commit()


def slice_status(conn: sqlite3.Connection, run_id: int, key: str) -> Optional[str]:
    row = conn.execute(
        "SELECT status FROM run_slices WHERE run_id = ? AND slice_key = ?", (run_id, key)
    ).fetchone()
    return row["status"] if row else None


def mark_slice(conn: sqlite3.Connection, run_id: int, key: str, status: str, error: Optional[str] = None) -> None:
    conn.execute(
        """INSERT INTO run_slices (run_id, slice_key, status, error, updated_at) VALUES (?, ?, ?, ?, ?)
           ON CONFLICT (run_id, slice_key) DO UPDATE SET
             status = excluded.status, error = excluded.error, updated_at = excluded.updated_at""",
        (run_id, key, status, error, now()),
    )


def run_report(conn: sqlite3.Connection, run_id: int) -> dict:
    """New, changed, unchanged and rejected candidates per channel (ED-10)."""
    run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise KeyError(f"no run {run_id}")
    report: dict[str, Any] = {
        "run_id": run_id,
        "channel": run["channel"],
        "started_at": run["started_at"],
        "finished_at": run["finished_at"],
        "status": run["status"],
        "channels": {},
        "failed_slices": [
            {"slice": r["slice_key"], "error": r["error"]}
            for r in conn.execute(
                "SELECT slice_key, error FROM run_slices WHERE run_id = ? AND status = 'failed' ORDER BY slice_key",
                (run_id,),
            )
        ],
    }
    report["unresolved"] = [
        {"channel": r["channel"], "source": r["source"], "title": r["title"], "reason": r["reason"]}
        for r in conn.execute(
            "SELECT channel, source, title, reason FROM review_queue "
            "WHERE last_run_id = ? AND status = 'open' ORDER BY channel, source, title",
            (run_id,),
        )
    ]
    rows = conn.execute(
        "SELECT channel, qid, title, outcome, reason FROM run_candidates WHERE run_id = ? ORDER BY channel, outcome, qid",
        (run_id,),
    )
    for r in rows:
        ch = report["channels"].setdefault(
            r["channel"],
            {"counts": {"new": 0, "changed": 0, "unchanged": 0, "rejected": 0},
             "new": [], "changed": [], "rejected": []},
        )
        ch["counts"][r["outcome"]] = ch["counts"].get(r["outcome"], 0) + 1
        if r["outcome"] in ("new", "changed"):
            ch[r["outcome"]].append({"qid": r["qid"], "title": r["title"]})
        elif r["outcome"] == "rejected":
            ch["rejected"].append({"qid": r["qid"], "title": r["title"], "reason": r["reason"]})
    return report
