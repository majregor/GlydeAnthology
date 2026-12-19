"""SQLite storage for the event backbone.

- Events are keyed by Wikidata ID (ED-1) and upserted, so re-runs never
  duplicate them (ED-2).
- Every channel/source that found an event is recorded (ED-3).
- Manual edits live in `manual_overrides` and always win over automated
  values, on every re-run (NF-3).
- Runs and their time slices are tracked so a crashed run resumes (NF-2).
- Media items are keyed by event, source and file, so re-runs never duplicate
  them. The owner's approve or reject lives in `media_overrides` and wins over
  every later run; `media_events` records which events are done.
- Drafted text lives in `texts`; text the owner edited or approved is never
  overwritten. `text_events` records which events are done, `text_calls` the
  tokens of every Claude API call, and `links` each event's learn-more list.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .dates import ERAS, HistDate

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
    closed_by TEXT,          -- 'owner' once the owner resolved or dismissed it
    PRIMARY KEY (channel, source, title)
);

CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    qid TEXT NOT NULL REFERENCES events(qid),
    source TEXT NOT NULL,
    file TEXT NOT NULL,
    origin TEXT,
    type TEXT,
    source_url TEXT,
    original_url TEXT,
    thumbnail_path TEXT,   -- paths are relative to the media folder
    medium_path TEXT,
    full_path TEXT,
    width INTEGER,
    height INTEGER,
    mime TEXT,
    made_year INTEGER,
    made_month INTEGER,
    made_day INTEGER,
    made_precision INTEGER,
    depiction_label TEXT,
    license TEXT,
    license_url TEXT,
    author TEXT,
    attribution TEXT,
    rejected_reason TEXT,
    low_resolution INTEGER NOT NULL DEFAULT 0,
    sensitive INTEGER NOT NULL DEFAULT 0,
    quality_score REAL,
    relevance_score REAL,  -- filled by image-text scoring (Milestone 3c)
    phash TEXT,
    status TEXT NOT NULL DEFAULT 'candidate',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (qid, source, file)
);

CREATE TABLE IF NOT EXISTS media_overrides (
    qid TEXT NOT NULL,
    source TEXT NOT NULL,
    file TEXT NOT NULL,
    decision TEXT NOT NULL,
    edited_at TEXT NOT NULL,
    PRIMARY KEY (qid, source, file)
);

-- One row per event the media command has looked at: done, failed or pending.
CREATE TABLE IF NOT EXISTS media_events (
    qid TEXT PRIMARY KEY REFERENCES events(qid),
    status TEXT NOT NULL,
    error TEXT,
    updated_at TEXT NOT NULL
);

-- One summary and caption per event (the PRD's Text entity).
CREATE TABLE IF NOT EXISTS texts (
    qid TEXT PRIMARY KEY REFERENCES events(qid),
    summary TEXT NOT NULL,
    caption TEXT NOT NULL,
    contested INTEGER NOT NULL DEFAULT 0,
    sources TEXT NOT NULL DEFAULT '[]',   -- JSON: what the text was drafted from
    credit TEXT,                          -- CC BY-SA credit line
    status TEXT NOT NULL DEFAULT 'draft', -- draft or approved
    needs_check TEXT,                     -- why a draft failed its checks
    model TEXT,
    prompt_version INTEGER,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    edited_by TEXT NOT NULL DEFAULT 'pipeline', -- pipeline or owner
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- One row per event the captions command has looked at: done, skipped, failed or pending.
CREATE TABLE IF NOT EXISTS text_events (
    qid TEXT PRIMARY KEY REFERENCES events(qid),
    status TEXT NOT NULL,
    error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS text_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    qid TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

-- Learn-more links (the PRD's Link entity). origin: base, p973 or owner.
CREATE TABLE IF NOT EXISTS links (
    qid TEXT NOT NULL REFERENCES events(qid),
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    origin TEXT NOT NULL,
    position INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (qid, url)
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

MEDIA_STATUSES = ("candidate", "selected", "rejected")
MEDIA_DECISIONS = ("approved", "rejected")
OWNER_REJECTED = "rejected by owner"
MEDIA_PATH_FIELDS = ("thumbnail_path", "medium_path", "full_path")
# The media columns a caller may write. Column names cannot be bound as SQL
# parameters, so each has a fixed statement made from this list alone.
MEDIA_COLUMNS = (
    "qid", "source", "file", "origin", "type", "source_url", "original_url", *MEDIA_PATH_FIELDS,
    "width", "height", "mime", "made_year", "made_month", "made_day", "made_precision",
    "depiction_label", "license", "license_url", "author", "attribution", "rejected_reason",
    "low_resolution", "sensitive", "quality_score", "relevance_score", "phash", "status",
    "description", "caption",
)
_MEDIA_COLUMN_UPDATES = {c: f"UPDATE media SET {c} = ? WHERE id = ?" for c in MEDIA_COLUMNS}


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
    media_columns = {r["name"] for r in conn.execute("PRAGMA table_info(media)")}
    # Databases created before captions existed.
    if "description" not in media_columns:
        conn.execute("ALTER TABLE media ADD COLUMN description TEXT")
    if "caption" not in media_columns:
        conn.execute("ALTER TABLE media ADD COLUMN caption TEXT")
    if "caption_edited_by" not in media_columns:
        conn.execute("ALTER TABLE media ADD COLUMN caption_edited_by TEXT")
    queue_columns = {r["name"] for r in conn.execute("PRAGMA table_info(review_queue)")}
    if "closed_by" not in queue_columns:  # databases created before the review screen
        conn.execute("ALTER TABLE review_queue ADD COLUMN closed_by TEXT")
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
    """Put a candidate without a Wikidata ID in the review queue (ED-1).

    A title the owner resolved or dismissed stays closed.
    """
    ts = now()
    conn.execute(
        """INSERT INTO review_queue (channel, source, title, reason, status, first_seen, last_seen, last_run_id)
           VALUES (?, ?, ?, ?, 'open', ?, ?, ?)
           ON CONFLICT (channel, source, title) DO UPDATE SET
             reason = excluded.reason,
             status = CASE WHEN review_queue.closed_by = 'owner' THEN review_queue.status ELSE 'open' END,
             last_seen = excluded.last_seen,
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


def set_queue_status(conn: sqlite3.Connection, *, channel: str, source: str, title: str, status: str) -> bool:
    """The owner's resolve or dismiss of an open title; later runs keep it closed."""
    if status not in ("resolved", "dismissed"):
        raise ValueError(f"unknown queue status {status!r}")
    cur = conn.execute(
        "UPDATE review_queue SET status = ?, closed_by = 'owner' "
        "WHERE channel = ? AND source = ? AND title = ? AND status = 'open'",
        (status, channel, source, title),
    )
    return cur.rowcount > 0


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


# --- media -----------------------------------------------------------------

def media_for(conn: sqlite3.Connection, qid: str) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM media WHERE qid = ? ORDER BY id", (qid,))]


def upsert_media(conn: sqlite3.Connection, row: dict) -> int:
    """Insert or update the item keyed by (qid, source, file); return its ID.

    Only the columns present in `row` are written. A name outside
    MEDIA_COLUMNS raises KeyError before anything is written.
    """
    ts = now()
    key = (row["qid"], row["source"], row["file"])
    updates = [(_MEDIA_COLUMN_UPDATES[column], value) for column, value in row.items()]
    existing = conn.execute("SELECT id FROM media WHERE qid = ? AND source = ? AND file = ?", key).fetchone()
    if existing is None:
        media_id = int(conn.execute(
            "INSERT INTO media (qid, source, file, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (*key, ts, ts),
        ).lastrowid)
    else:
        media_id = int(existing["id"])
        conn.execute("UPDATE media SET updated_at = ? WHERE id = ?", (ts, media_id))
    for statement, value in updates:
        conn.execute(statement, (value, media_id))
    return media_id


def media_decisions(conn: sqlite3.Connection, qid: str) -> dict[tuple[str, str], str]:
    """The owner's decisions for one event, keyed by (source, file)."""
    rows = conn.execute("SELECT source, file, decision FROM media_overrides WHERE qid = ?", (qid,))
    return {(r["source"], r["file"]): r["decision"] for r in rows}


def set_media_override(conn: sqlite3.Connection, media_id: int, decision: Optional[str]) -> dict:
    """Approve or reject one item by hand (None forgets the decision).

    Applied at once; later runs never overwrite it. The event is queued so the
    next `media` run downloads an approved file or fills a freed place.
    Returns the item as it was before the change.
    """
    if decision is not None and decision not in MEDIA_DECISIONS:
        raise ValueError(f"unknown decision {decision!r}; choose from {MEDIA_DECISIONS}")
    row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    if row is None:
        raise ValueError(f"no media item with ID {media_id}")
    before = dict(row)
    key = (row["qid"], row["source"], row["file"])
    ts = now()
    if decision is None:
        conn.execute("DELETE FROM media_overrides WHERE qid = ? AND source = ? AND file = ?", key)
        status, reason = "candidate", None
    else:
        conn.execute(
            """INSERT INTO media_overrides (qid, source, file, decision, edited_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (qid, source, file) DO UPDATE SET
                 decision = excluded.decision, edited_at = excluded.edited_at""",
            (*key, decision, ts),
        )
        status, reason = ("selected", None) if decision == "approved" else ("rejected", OWNER_REJECTED)
    conn.execute(
        "UPDATE media SET status = ?, rejected_reason = ?, updated_at = ? WHERE id = ?",
        (status, reason, ts, media_id),
    )
    if status != "selected":  # only selected items keep files
        conn.execute(
            f"UPDATE media SET {', '.join(f'{f} = NULL' for f in MEDIA_PATH_FIELDS)} WHERE id = ?", (media_id,)
        )
    mark_media_event(conn, row["qid"], "pending")
    return before


def mark_media_event(conn: sqlite3.Connection, qid: str, status: str, error: Optional[str] = None) -> None:
    conn.execute(
        """INSERT INTO media_events (qid, status, error, updated_at) VALUES (?, ?, ?, ?)
           ON CONFLICT (qid) DO UPDATE SET
             status = excluded.status, error = excluded.error, updated_at = excluded.updated_at""",
        (qid, status, error, now()),
    )


def events_with_media(conn: sqlite3.Connection) -> set[str]:
    """Events with at least one selected (or owner-approved) item that has files."""
    return {r["qid"] for r in conn.execute(
        "SELECT DISTINCT qid FROM media WHERE status = 'selected' AND full_path IS NOT NULL"
    )}


def set_media_caption(conn: sqlite3.Connection, media_id: int, caption: str) -> None:
    """The owner's wording for one media caption; later runs keep it."""
    conn.execute(
        "UPDATE media SET caption = ?, caption_edited_by = 'owner', updated_at = ? WHERE id = ?",
        (caption, now(), media_id),
    )


# --- text and links ----------------------------------------------------------

def text_for(conn: sqlite3.Connection, qid: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM texts WHERE qid = ?", (qid,)).fetchone()
    return None if row is None else {**dict(row), "sources": json.loads(row["sources"])}


def text_is_owners(text: Optional[dict]) -> bool:
    return text is not None and (text["status"] == "approved" or text["edited_by"] == "owner")


def store_text(conn: sqlite3.Connection, qid: str, *, summary: str, caption: str, contested: bool,
               sources: list[dict], credit: str, needs_check: Optional[str], model: str,
               prompt_version: int, input_tokens: int, output_tokens: int) -> bool:
    """Store a pipeline draft. Returns False, writing nothing, over the owner's text (NF-3)."""
    ts = now()
    cur = conn.execute(
        """INSERT INTO texts (qid, summary, caption, contested, sources, credit, status, needs_check,
                              model, prompt_version, input_tokens, output_tokens, edited_by,
                              created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, 'pipeline', ?, ?)
           ON CONFLICT (qid) DO UPDATE SET
             summary = excluded.summary, caption = excluded.caption, contested = excluded.contested,
             sources = excluded.sources, credit = excluded.credit, needs_check = excluded.needs_check,
             model = excluded.model, prompt_version = excluded.prompt_version,
             input_tokens = excluded.input_tokens, output_tokens = excluded.output_tokens,
             updated_at = excluded.updated_at
           WHERE texts.status != 'approved' AND texts.edited_by != 'owner'""",
        (qid, summary, caption, int(contested), json.dumps(sources, ensure_ascii=False), credit, needs_check,
         model, prompt_version, input_tokens, output_tokens, ts, ts),
    )
    return cur.rowcount > 0


def edit_text(conn: sqlite3.Connection, qid: str, *, summary: Optional[str] = None,
              caption: Optional[str] = None, contested: Optional[bool] = None, approve: bool = False) -> None:
    """The owner's edit or approval of an event's text (for the review screen)."""
    text = text_for(conn, qid)
    if text is None:
        raise ValueError(f"no text for {qid}")
    conn.execute(
        """UPDATE texts SET summary = ?, caption = ?, contested = ?, status = ?, needs_check = ?,
             edited_by = 'owner', updated_at = ? WHERE qid = ?""",
        (text["summary"] if summary is None else summary,
         text["caption"] if caption is None else caption,
         text["contested"] if contested is None else int(contested),
         "approved" if approve else text["status"],
         None if approve else text["needs_check"],
         now(), qid),
    )


def mark_text_event(conn: sqlite3.Connection, qid: str, status: str, error: Optional[str] = None) -> None:
    conn.execute(
        """INSERT INTO text_events (qid, status, error, updated_at) VALUES (?, ?, ?, ?)
           ON CONFLICT (qid) DO UPDATE SET
             status = excluded.status, error = excluded.error, updated_at = excluded.updated_at""",
        (qid, status, error, now()),
    )


def record_text_call(conn: sqlite3.Connection, qid: str, model: str, prompt_version: int,
                     input_tokens: int, output_tokens: int) -> None:
    conn.execute(
        "INSERT INTO text_calls (qid, model, prompt_version, input_tokens, output_tokens, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (qid, model, prompt_version, input_tokens, output_tokens, now()),
    )


def token_totals(conn: sqlite3.Connection) -> dict[str, int]:
    return dict(conn.execute(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS input_tokens, "
        "COALESCE(SUM(output_tokens), 0) AS output_tokens FROM text_calls"
    ).fetchone())


def replace_links(conn: sqlite3.Connection, qid: str, links: list[dict]) -> None:
    """Replace the pipeline's links for an event; links the owner added stay."""
    ts = now()
    conn.execute("DELETE FROM links WHERE qid = ? AND origin != 'owner'", (qid,))
    for position, link in enumerate(links):
        conn.execute(
            "INSERT OR IGNORE INTO links (qid, url, title, kind, origin, position, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (qid, link["url"], link["title"], link["kind"], link["origin"], position, ts, ts),
        )


def links_for(conn: sqlite3.Connection, qid: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM links WHERE qid = ? ORDER BY origin != 'owner', position, url", (qid,))]


# --- the review screen's lists --------------------------------------------

# Events shown for review: everything not dropped by the exclusion list.
_KEPT = "(e.excluded_reason IS NULL OR e.status != 'rejected')"
_HAS_MEDIA = "EXISTS (SELECT 1 FROM media m WHERE m.qid = e.qid AND m.status = 'selected')"
# Sort keys, all ascending and ending in the ID, so a place in a list can be
# compared as one row value.
_EVENT_SORTS = {
    "rank": ("e.rank_score IS NULL", "-COALESCE(e.rank_score, 0)", "e.qid"),
    "date": ("e.start_year IS NULL", "COALESCE(e.start_year, 0)", "COALESCE(e.start_month, 0)",
             "COALESCE(e.start_day, 0)", "e.qid"),
    "title": ("lower(COALESCE(e.title, ''))", "e.qid"),
}
_EVENTS_FROM = "FROM events e LEFT JOIN texts t ON t.qid = e.qid"


def _event_where(filters: dict) -> tuple[str, list]:
    """SQL for the review screen's filters; values are always bound."""
    where, params = [_KEPT], []

    def add(sql: str, *values: Any) -> None:
        where.append(sql)
        params.extend(values)

    tier = filters.get("tier")
    if tier == "none":
        add("e.tier IS NULL")
    elif tier == "12":
        add("e.tier IN (1, 2)")
    elif tier:
        add("e.tier = ?", tier)
    status = filters.get("status")
    if status == "active":
        add("e.status != 'rejected'")
    elif status:
        add("e.status = ?", status)
    if filters.get("era"):
        bounds = {slug: (lo, hi) for slug, _label, lo, hi in ERAS}.get(filters["era"])
        if bounds:
            add("e.start_year >= ? AND e.start_year < ?", *bounds)
        else:
            add("0")
    if filters.get("domain"):
        add("(e.primary_domain = ? OR EXISTS (SELECT 1 FROM json_each(e.secondary_domains) WHERE value = ?))",
            filters["domain"], filters["domain"])
    if filters.get("region"):
        add("EXISTS (SELECT 1 FROM json_each(e.regions) WHERE value = ?)", filters["region"])
    if filters.get("kind"):
        add("e.kind = ?", filters["kind"])
    caption = filters.get("caption")
    if caption == "none":
        add("t.qid IS NULL")
    elif caption:
        add("t.status = ?", caption)
    if filters.get("check"):
        add("t.needs_check IS NOT NULL")
    if filters.get("contested"):
        add("t.contested = 1")
    if filters.get("nomedia"):
        add(f"NOT {_HAS_MEDIA}")
    if filters.get("noregion"):
        add("e.regions = '[]'")
    q = (filters.get("q") or "").strip()
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        add("(e.qid = ? OR e.title LIKE ? ESCAPE '\\')", q.upper(), like)
    return " AND ".join(where), params


def count_events(conn: sqlite3.Connection, filters: dict) -> int:
    where, params = _event_where(filters)
    sql = f"SELECT COUNT(*) {_EVENTS_FROM} WHERE {where}"  # fixed fragments; values are in params
    return conn.execute(sql, params).fetchone()[0]


def list_events(conn: sqlite3.Connection, filters: dict, *, sort: str = "rank",
                limit: int = 50, offset: int = 0) -> list[dict]:
    """One page of events, each with its text state and lead thumbnail."""
    where, params = _event_where(filters)
    order = ", ".join(_EVENT_SORTS.get(sort, _EVENT_SORTS["rank"]))
    rows = conn.execute(
        f"""SELECT e.*, t.status AS text_status, t.needs_check AS text_needs_check,
                   t.contested AS text_contested,
                   (SELECT COUNT(*) FROM media m WHERE m.qid = e.qid AND m.status = 'selected') AS media_count,
                   (SELECT m.thumbnail_path FROM media m WHERE m.qid = e.qid AND m.status = 'selected'
                      AND m.thumbnail_path IS NOT NULL ORDER BY m.quality_score DESC, m.id LIMIT 1) AS thumbnail
            {_EVENTS_FROM} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?""",
        [*params, limit, offset],
    )
    return [event_row_to_dict(r) for r in rows]


def neighbor_event(conn: sqlite3.Connection, filters: dict, qid: str, *, sort: str = "rank",
                   forward: bool = True) -> Optional[str]:
    """The event after (or before) `qid` in a filtered list.

    `qid` need not be in the list any more: its place is found from its sort key.
    """
    keys = _EVENT_SORTS.get(sort, _EVENT_SORTS["rank"])
    key_sql = f"SELECT {', '.join(keys)} FROM events e WHERE e.qid = ?"  # keys come from _EVENT_SORTS
    here = conn.execute(key_sql, (qid,)).fetchone()
    if here is None:
        return None
    where, params = _event_where(filters)
    order = ", ".join(k if forward else f"{k} DESC" for k in keys)
    row = conn.execute(
        f"SELECT e.qid {_EVENTS_FROM} WHERE {where} AND ({', '.join(keys)}) "
        f"{'>' if forward else '<'} ({', '.join('?' * len(keys))}) ORDER BY {order} LIMIT 1",
        [*params, *tuple(here)],
    ).fetchone()
    return None if row is None else row["qid"]


# Selected items the owner has neither approved nor rejected.
_WAITING_MEDIA = """FROM media m JOIN events e ON e.qid = m.qid
    LEFT JOIN media_overrides o ON o.qid = m.qid AND o.source = m.source AND o.file = m.file
    WHERE m.status = 'selected' AND o.decision IS NULL AND e.status != 'rejected'"""


def count_waiting_media(conn: sqlite3.Connection) -> int:
    sql = f"SELECT COUNT(*) {_WAITING_MEDIA}"  # a module constant
    return conn.execute(sql).fetchone()[0]


def waiting_media(conn: sqlite3.Connection, *, limit: int = 50, offset: int = 0) -> list[dict]:
    """Media waiting for a decision, most important events first."""
    return [dict(r) for r in conn.execute(
        f"SELECT m.*, e.title AS event_title, e.tier AS event_tier {_WAITING_MEDIA} "
        "ORDER BY e.rank_score IS NULL, e.rank_score DESC, e.qid, m.id LIMIT ? OFFSET ?",
        (limit, offset),
    )]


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
