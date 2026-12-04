import json
import shutil

from anthology import cli, coverage, db
from anthology.config import DEFAULT_CONFIG_DIR
from tests.test_db import record


def add(conn, qid, year, regions, domain, tier):
    db.upsert_event(conn, record(qid=qid, title=qid, start_year=year, regions=regions,
                                 primary_domain=domain), channel="D1", source="s")
    conn.execute("UPDATE events SET tier = ?, status = 'auto_approved' WHERE qid = ?", (tier, qid))


def seed(conn):
    # Tier 1: 3 events, one before 1500 (33%).
    add(conn, "Q1", 1453, ["Europe", "Asia"], "war", 1)
    add(conn, "Q2", 1789, ["Europe"], "politics", 1)
    add(conn, "Q3", 1969, ["North America"], "science", 1)
    # Tier 2: one African event, one with no region or domain.
    add(conn, "Q4", -3_300_000, ["Africa"], "prehistory", 2)
    add(conn, "Q5", 1900, [], None, 2)
    # Excluded noise never counts.
    add(conn, "Q6", 1999, ["Europe"], "culture", 1)
    db.mark_excluded(conn, "Q6", "excluded class")


def test_grids_count_events_by_era_region_and_domain(conn, settings):
    seed(conn)
    r = coverage.coverage_report(conn, settings)
    assert r["totals"]["events"] == 5 and r["totals"]["tier1"] == 3
    assert r["era_region"]["medieval"]["Europe"] == 1 and r["era_region"]["medieval"]["Asia"] == 1
    assert r["era_region"]["early-modern"]["Europe"] == 1
    assert r["era_region"]["paleolithic"]["Africa"] == 1
    assert r["era_region"]["modern"]["Unknown"] == 1
    assert r["era_domain"]["modern"]["unassigned"] == 1
    assert r["era_domain"]["contemporary"]["culture"] == 0  # excluded
    assert sum(sum(row.values()) for row in r["era_domain"].values()) == 5


def test_thin_cells_and_targets(conn, settings):
    seed(conn)
    r = coverage.coverage_report(conn, settings)
    thin = {(c["grid"], c["era"], c["column"]) for c in r["thin_cells"]}
    assert ("era_region", "medieval", "Europe") in thin  # 1 < 5
    assert not any(c == "Antarctica" for _g, _e, c in thin)  # uninhabited is not a target
    assert not any(c in ("Unknown", "unassigned") for _g, _e, c in thin)

    t = {x["id"]: x for x in r["targets"]}
    # Tier 1+2 has 5 events: Europe in 2 (40%), Africa 1 (20%), Oceania 0.
    assert t["region_share:Europe"]["actual"] == 0.4 and t["region_share:Europe"]["met"] is True
    assert t["region_share:Oceania"]["met"] is False
    assert "region_share:Antarctica" not in t
    assert t["early_share_tier1"]["actual"] == round(1 / 3, 4) and t["early_share_tier1"]["met"] is True
    assert t["domain_tier1:war"]["actual"] == 1 and t["domain_tier1:war"]["met"] is False
    assert t["media"]["met"] is None  # not measured until the media pipeline exists
    assert "region_share:Oceania" in r["targets_missed"]


def test_targets_are_not_judged_without_tiers(conn, settings):
    r = coverage.coverage_report(conn, settings)
    assert r["targets_missed"] == []
    assert all(t["met"] is None for t in r["targets"])


def test_markdown_marks_thin_cells_and_missed_targets(conn, settings):
    seed(conn)
    text = coverage.render_markdown(coverage.coverage_report(conn, settings), settings)
    assert "## Era x region" in text and "## Era x domain" in text
    assert "| medieval |" in text and "1*" in text
    assert "[MISSED]" in text and "[met]" in text


def test_cli_coverage_writes_json_and_markdown(tmp_path, capsys):
    cfg = tmp_path / "config"
    shutil.copytree(DEFAULT_CONFIG_DIR, cfg)
    dbpath = tmp_path / "a.db"
    conn = db.connect(dbpath)
    seed(conn)
    conn.commit()
    conn.close()
    out = tmp_path / "cov"
    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "coverage", "--out", str(out)]) == 0
    data = json.loads((out / "coverage.json").read_text())
    assert data["totals"]["events"] == 5
    assert (out / "coverage.md").read_text().startswith("# Coverage report")
    assert "Coverage report" in capsys.readouterr().out


def test_coverage_settings_load(settings):
    c = settings.coverage
    assert (c.thin_cell_min, c.min_region_share_tier12, c.min_early_share_tier1, c.min_domain_tier1) == (5, 0.08, 0.30, 15)
    assert c.uninhabited_regions == ["Antarctica"]


def test_global_region_has_its_own_column_and_is_not_a_continent(conn, settings):
    seed(conn)
    add(conn, "Q7", 1990, ["Global"], "communication", 2)
    r = coverage.coverage_report(conn, settings)
    assert "Global" in r["regions"]
    assert r["era_region"]["contemporary"]["Global"] == 1
    assert r["era_region"]["contemporary"]["Unknown"] == 0
    assert not any(t["id"] == "region_share:Global" for t in r["targets"])
    assert "Global" in coverage.render_markdown(r, settings)
