import math

from anthology import db, scoring
from anthology.config import ScoringSettings
from tests.test_db import record


def add(conn, qid, *, year, region="Europe", languages=10, views=0, links=0, domain="war", **kw):
    db.upsert_event(
        conn,
        record(qid=qid, title=qid, start_year=year, start_month=None, start_day=None, start_precision=9,
               regions=[region] if region else [], wikipedia_languages=languages, primary_domain=domain, **kw),
        channel="D1", source="test",
    )
    conn.execute("UPDATE events SET pageviews = ?, inbound_links = ? WHERE qid = ?", (views, links, qid))


def test_log_normalize():
    assert scoring.log_normalize([0, 0]) == [0.0, 0.0]
    out = scoring.log_normalize([0, 9, 99])
    assert out[0] == 0 and out[2] == 1.0
    assert math.isclose(out[1], math.log(10) / math.log(100))


def test_combine_uses_tunable_weights():
    cfg = ScoringSettings(w_languages=1, w_views=0, w_lists=0, w_links=0)
    assert scoring.combine({"languages": 0.5, "views": 1.0}, cfg) == 0.5
    cfg = ScoringSettings(w_languages=1, w_views=1, w_lists=0, w_links=0)
    assert scoring.combine({"languages": 0.5, "views": 1.0}, cfg) == 0.75


def test_bucket_ranking_lifts_ancient_and_non_western_events(conn):
    # Many well-documented modern European events and one ancient African one.
    for i in range(10):
        add(conn, f"Q{100 + i}", year=1900 + i, languages=100 + i)
    add(conn, "Q1", year=-2500, region="Africa", languages=60)
    cfg = ScoringSettings(tier1_size=2, tier2_size=3, bucket_weight=0.5)
    scoring.score_all(conn, cfg)
    ev = {e["qid"]: e for e in db.iter_events(conn)}
    assert ev["Q1"]["bucket_percentile"] == 1.0
    assert ev["Q1"]["tier"] == 1  # ranked within its own era and region
    assert ev["Q109"]["tier"] == 1
    # With pure global ranking it would not make tier 1.
    scoring.score_all(conn, ScoringSettings(tier1_size=2, tier2_size=3, bucket_weight=0.0))
    assert {e["qid"]: e for e in db.iter_events(conn)}["Q1"]["tier"] == 3


def test_editorial_lists_count_as_a_signal(conn):
    add(conn, "Q1", year=1500)
    add(conn, "Q2", year=1501)
    db.upsert_event(conn, record(qid="Q2", title="Q2", start_year=1501, start_month=None, start_day=None,
                                 start_precision=9, wikipedia_languages=10),
                    channel="D2", source="Timeline of inventions")
    scoring.score_all(conn, ScoringSettings())
    ev = {e["qid"]: e for e in db.iter_events(conn)}
    assert ev["Q2"]["significance"] > ev["Q1"]["significance"]


def test_tiers_and_status(conn):
    for i in range(6):
        add(conn, f"Q{i + 1}", year=1000 + i, languages=10 * (i + 1))
    add(conn, "Q7", year=1010, languages=999, region=None)       # incomplete: no region
    add(conn, "Q8", year=1011, languages=998, date_conflict=1)    # flagged date conflict
    result = scoring.score_all(conn, ScoringSettings(tier1_size=2, tier2_size=2, bucket_weight=0.0))
    ev = {e["qid"]: e for e in db.iter_events(conn)}
    assert result.tiers == {1: 2, 2: 2, 3: 4}
    assert ev["Q7"]["tier"] == 1 and ev["Q7"]["status"] == "needs_review"
    assert ev["Q8"]["tier"] == 1 and ev["Q8"]["status"] == "needs_review"
    assert ev["Q6"]["tier"] == 2 and ev["Q6"]["status"] == "auto_approved"
    assert ev["Q1"]["tier"] == 3 and ev["Q1"]["status"] == "needs_review"


def test_manual_tier_and_status_are_kept(conn):
    for i in range(4):
        add(conn, f"Q{i + 1}", year=1000 + i, languages=10 * (i + 1))
    db.set_override(conn, "Q1", "tier", 1)
    db.set_override(conn, "Q4", "status", "rejected")
    scoring.score_all(conn, ScoringSettings(tier1_size=2, tier2_size=1, bucket_weight=0.0))
    ev = {e["qid"]: e for e in db.iter_events(conn)}
    assert ev["Q1"]["tier"] == 1
    assert ev["Q4"]["status"] == "rejected"
    assert sum(1 for e in ev.values() if e["tier"] == 1) == 2  # manual tier-1 used one slot


def test_excluded_events_are_rejected(conn):
    add(conn, "Q1", year=1000)
    add(conn, "Q2", year=1001)
    db.mark_excluded(conn, "Q2", "excluded class Q11424 (film)")
    result = scoring.score_all(conn, ScoringSettings())
    ev = {e["qid"]: e for e in db.iter_events(conn)}
    assert ev["Q2"]["status"] == "rejected" and ev["Q2"]["tier"] is None
    assert result.scored == 1
