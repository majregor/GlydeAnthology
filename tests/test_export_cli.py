import json
import shutil
from datetime import date

from anthology import cli, db, export, scoring, signals
from anthology.config import DEFAULT_CONFIG_DIR, ScoringSettings
from anthology.httpclient import NotFound
from tests.test_db import record


def seed(conn):
    db.upsert_event(conn, record(), channel="D1", source="s")
    db.upsert_event(conn, record(qid="Q12544", title="Byzantine Empire", kind="period", start_year=395,
                                 start_month=None, start_day=None, start_precision=9, end_year=1453,
                                 end_precision=9, display_date="395–1453", primary_domain="politics"),
                    channel="D1", source="s")
    db.upsert_event(conn, record(qid="Q193", title="Oldowan", kind="process", start_year=-3_300_000,
                                 start_month=None, start_day=None, start_precision=3, regions=["Africa"],
                                 primary_domain="prehistory", enwiki_title=None),
                    channel="D1", source="s")
    db.upsert_event(conn, record(qid="Q3", title="Noise", start_year=1999), channel="D1", source="s")
    db.mark_excluded(conn, "Q3", "excluded class Q11424 (film)")
    scoring.score_all(conn, ScoringSettings())


def test_export_app_writes_per_era_files(conn, tmp_path):
    seed(conn)
    index = export.export_app(conn, tmp_path)
    assert index["counts"]["events"] == 3
    eras = {e["slug"]: e for e in index["eras"]}
    assert eras["medieval"]["count"] == 1 and eras["ancient"]["count"] == 1 and eras["paleolithic"]["count"] == 1
    assert eras["contemporary"]["count"] == 0  # excluded noise is not exported
    medieval = json.loads((tmp_path / "eras" / "medieval.json").read_text())
    ev = medieval["events"][0]
    assert ev["id"] == "Q160077"
    assert ev["start"] == {"year": 1453, "month": 5, "day": 29, "precision": 11}
    assert ev["channels"] == ["D1"]
    assert ev["links"][0]["url"] == "https://en.wikipedia.org/wiki/Fall_of_Constantinople"
    assert ev["links"][1]["url"] == "https://www.wikidata.org/wiki/Q160077"
    assert [p["id"] for p in index["periods"]] == ["Q12544"]


def test_unreviewed_events_are_held_back_by_default(conn, tmp_path):
    seed(conn)
    db.set_override(conn, "Q160077", "status", "needs_review")
    assert export.export_app(conn, tmp_path)["counts"]["events"] == 2
    assert export.export_app(conn, tmp_path, include_unreviewed=True)["counts"]["events"] == 3


def test_backup_contains_overrides(conn, tmp_path):
    seed(conn)
    db.set_override(conn, "Q160077", "title", "Custom")
    path = tmp_path / "backup.json"
    export.export_backup(conn, path)
    data = json.loads(path.read_text())
    assert len(data["tables"]["events"]) == 4
    assert data["tables"]["manual_overrides"][0]["field"] == "title"


class FakeWiki:
    def __init__(self):
        self.calls = []

    def request_json(self, url, params=None, form=None, accept=None):
        self.calls.append(url)
        if "pageviews" in url:
            if "Missing" in url:
                raise NotFound("404", 404)
            return {"items": [{"views": 10}, {"views": 1000}, {"views": 30}]}
        return {"query": {"searchinfo": {"totalhits": 42}}}


def test_signals_enrichment(conn, settings):
    db.upsert_event(conn, record(), channel="D1", source="s")
    db.upsert_event(conn, record(qid="Q2", enwiki_title="Missing page"), channel="D1", source="s")
    fake = FakeWiki()
    r = signals.enrich(conn, fake, settings, today=date(2026, 11, 27))
    assert r.updated == 2
    ev = {e["qid"]: e for e in db.iter_events(conn)}
    assert ev["Q160077"]["pageviews"] == 30.0  # median, not mean: spikes do not dominate
    assert ev["Q160077"]["inbound_links"] == 42
    assert ev["Q2"]["pageviews"] == 0.0
    assert "/Fall_of_Constantinople/monthly/20241101/20261001" in fake.calls[0]
    # Recently refreshed events are skipped, so a re-run resumes cheaply.
    assert signals.enrich(conn, fake, settings).updated == 0


def test_month_window():
    assert signals.month_window(date(2026, 11, 27), 24) == ("20241101", "20261001")
    assert signals.month_window(date(2026, 1, 5), 1) == ("20251201", "20251201")


def test_cli_override_score_export(tmp_path, capsys):
    cfg = tmp_path / "config"
    shutil.copytree(DEFAULT_CONFIG_DIR, cfg)
    dbpath = tmp_path / "a.db"
    conn = db.connect(dbpath)
    seed(conn)
    conn.close()

    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "override", "Q160077", "tier", "1"]) == 0
    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "override", "Q160077", "regions", '["Europe","Asia"]']) == 0
    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "score"]) == 0
    out = tmp_path / "out"
    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "export", "--out", str(out)]) == 0
    medieval = json.loads((out / "eras" / "medieval.json").read_text())["events"][0]
    assert medieval["tier"] == 1 and medieval["regions"] == ["Europe", "Asia"]
    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "backup", str(tmp_path / "b.json")]) == 0
    assert (tmp_path / "b.json").exists()


def test_cli_clip_slices():
    assert cli.clip_slices([(0, 100), (100, 200), (200, 300)], 150, 250) == [(150, 200), (200, 250)]
    assert cli.clip_slices([(0, 100)], None, None) == [(0, 100)]
