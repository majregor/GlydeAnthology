import pytest

from anthology import db
from anthology.dates import PREC_DAY, HistDate


def record(**kw):
    base = {
        "qid": "Q160077", "title": "Fall of Constantinople", "description": None,
        "kind": "moment", "start_year": 1453, "start_month": 5, "start_day": 29,
        "start_precision": 11, "end_year": None, "end_month": None, "end_day": None,
        "end_precision": None, "display_date": "29 May 1453", "primary_domain": "war",
        "secondary_domains": [], "regions": ["Europe"], "lat": 41.0, "lon": 28.9,
        "parent_qid": None, "classes": ["Q178561"], "enwiki_title": "Fall of Constantinople",
        "sitelinks": 90, "wikipedia_languages": 80, "date_conflict": 0,
    }
    base.update(kw)
    return base


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_upsert_is_idempotent(conn):
    assert db.upsert_event(conn, record(), channel="D1", source="s1") == "new"
    assert db.upsert_event(conn, record(), channel="D1", source="s1") == "unchanged"
    assert count(conn, "events") == 1
    assert count(conn, "discovery_records") == 1


def test_changed_values_are_updated(conn):
    db.upsert_event(conn, record(), channel="D1", source="s1")
    assert db.upsert_event(conn, record(wikipedia_languages=81), channel="D1", source="s1") == "changed"
    assert db.iter_events(conn)[0]["wikipedia_languages"] == 81


def test_records_every_channel_that_found_an_event(conn):
    db.upsert_event(conn, record(), channel="D1", source="sweep 1400..1500")
    db.upsert_event(conn, record(), channel="D2", source="Timeline of the Ottoman Empire")
    assert count(conn, "events") == 1
    assert db.channels_for(conn, "Q160077") == ["D1", "D2"]


def test_manual_edits_survive_reruns(conn):
    db.upsert_event(conn, record(), channel="D1", source="s1")
    db.set_override(conn, "Q160077", "title", "The Fall of Constantinople")
    db.set_override(conn, "Q160077", "regions", ["Europe", "Asia"])
    db.set_override(conn, "Q160077", "status", "approved")
    # A later sweep reports different automated values.
    outcome = db.upsert_event(
        conn, record(title="Siege of Constantinople", regions=["Europe"], sitelinks=95),
        channel="D1", source="s1",
    )
    assert outcome == "changed"
    e = db.iter_events(conn)[0]
    assert e["title"] == "The Fall of Constantinople"
    assert e["regions"] == ["Europe", "Asia"]
    assert e["status"] == "approved"
    assert e["sitelinks"] == 95  # not overridden, so refreshed


def test_date_override_expands_to_columns(conn):
    db.upsert_event(conn, record(), channel="D1", source="s1")
    db.set_override(conn, "Q160077", "start", HistDate(1453, 4, 6, PREC_DAY))
    db.upsert_event(conn, record(start_day=30), channel="D1", source="s1")
    e = db.iter_events(conn)[0]
    assert (e["start_year"], e["start_month"], e["start_day"]) == (1453, 4, 6)


def test_override_made_before_first_sweep_applies(conn):
    db.set_override(conn, "Q160077", "primary_domain", "politics")
    db.upsert_event(conn, record(), channel="D1", source="s1")
    assert db.iter_events(conn)[0]["primary_domain"] == "politics"


def test_clear_override_restores_automated_value(conn):
    db.upsert_event(conn, record(), channel="D1", source="s1")
    db.set_override(conn, "Q160077", "title", "Custom")
    db.clear_override(conn, "Q160077", "title")
    assert db.upsert_event(conn, record(), channel="D1", source="s1") == "changed"
    assert db.iter_events(conn)[0]["title"] == "Fall of Constantinople"


def test_override_validation(conn):
    with pytest.raises(ValueError):
        db.set_override(conn, "Q1", "sitelinks", 3)
    with pytest.raises(ValueError):
        db.set_override(conn, "Q1", "status", "published")
    with pytest.raises(ValueError):
        db.set_override(conn, "Q1", "tier", 4)


def test_runs_resume_and_report(conn):
    run_id, resumed = db.start_run(conn, "D1")
    assert not resumed
    db.mark_slice(conn, run_id, "0:100", "done")
    db.mark_slice(conn, run_id, "100:200", "failed", "HTTP 504")
    db.upsert_event(conn, record(), channel="D1", source="s", run_id=run_id)
    db.record_candidate(conn, run_id, "D1", "Q5", "Someone", "rejected", "excluded class Q5 (human)")

    again, resumed = db.start_run(conn, "D1")
    assert (again, resumed) == (run_id, True)
    assert db.slice_status(conn, run_id, "0:100") == "done"

    db.finish_run(conn, run_id, "finished_with_errors")
    report = db.run_report(conn, run_id)
    assert report["channels"]["D1"]["counts"] == {"new": 1, "changed": 0, "unchanged": 0, "rejected": 1}
    assert report["channels"]["D1"]["rejected"][0]["reason"].startswith("excluded class Q5")
    assert report["failed_slices"] == [{"slice": "100:200", "error": "HTTP 504"}]

    fresh, resumed = db.start_run(conn, "D1", resume=False)
    assert fresh != run_id and not resumed


def test_fresh_run_abandons_unfinished_run(conn):
    first, _ = db.start_run(conn, "D1")
    second, _ = db.start_run(conn, "D1", resume=False)
    status = conn.execute("SELECT status FROM runs WHERE id = ?", (first,)).fetchone()[0]
    assert status == "abandoned" and second != first
