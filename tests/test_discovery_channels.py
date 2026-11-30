import json
import shutil

import pytest

from anthology import cli, db, discovery, scoring, wikidata, wikipedia
from anthology.config import DEFAULT_CONFIG_DIR, ScoringSettings
from anthology.discovery import DiscoveryConfig, Source
from tests.fake_wikipedia import FakeWiki, page
from tests.test_wikidata_sweep import ITEMS, events_by_qid

# Title -> Wikidata ID, as Wikipedia's wikibase_item page property reports it.
ARTICLES = {
    "Fall of Constantinople": "Q160077",
    "Printing press": "Q8681",
    "Byzantine Empire": "Q12544",
    "Marie Curie": "Q7186",
    "Oldowan": "Q193",
    "Obscure item": "Q99",
    "Draft article": None,  # exists, but has no Wikidata item
}
REDIRECTS = {"Gutenberg press": "Printing press"}

PAGES = {
    "Timeline of historic inventions": page(["Printing press", "Gutenberg press", "Marie Curie", "1453"]),
    "Timeline of the Ottoman Empire": page(["Fall of Constantinople", "Byzantine Empire", "Nonexistent battle"]),
    "1453": page(sections={"Events": ["Fall of Constantinople"], "Births": ["Marie Curie"]}),
    "Wikipedia:Vital articles/Level/4/History": page(
        ["Fall of Constantinople", "Oldowan", "Wikipedia:Vital articles", "Draft article"]),
    "Wikipedia:Vital articles/Level/5/History": page(["Fall of Constantinople", "Obscure item"]),
    "List of World Heritage Sites in Asia": page(["Byzantine Empire"]),
}


def fake(**kw):
    return FakeWiki(ITEMS, pages=PAGES, articles=ARTICLES, redirects=REDIRECTS, **kw)


def records(conn, channel):
    return {(r["qid"], r["source"]) for r in conn.execute(
        "SELECT qid, source FROM discovery_records WHERE channel = ?", (channel,))}


def d2_config():
    return DiscoveryConfig(
        timeline_pages=["Timeline of historic inventions", "Timeline of the Ottoman Empire"],
        year_range=(1453, 1453),
        year_sections=["Events"],
        skip_patterns=discovery.load_discovery_config(DEFAULT_CONFIG_DIR).skip_patterns,
    )


def test_timelines_resolve_filter_and_record_every_source(conn, settings, exclusions):
    client = fake()
    result = discovery.run_timelines(conn, client, settings, exclusions, d2_config())
    ev = events_by_qid(conn)

    # Low sitelinks do not matter for editorial lists; people are still excluded.
    assert set(ev) == {"Q160077", "Q8681", "Q12544"}
    assert ev["Q8681"]["kind"] == "creation" and ev["Q8681"]["primary_domain"] == "technology"
    assert result.sources_done == 3 and result.sources_failed == 0
    assert records(conn, "D2") == {
        ("Q8681", "timeline: Timeline of historic inventions"),
        ("Q160077", "timeline: Timeline of the Ottoman Empire"),
        ("Q12544", "timeline: Timeline of the Ottoman Empire"),
        ("Q160077", "year page: 1453"),
    }
    # The year link "1453" is skipped, the redirect resolves to the same item,
    # and only the Events section of the year page is read (no births).
    assert all("1453" not in batch for batch in client.resolve_calls)
    assert ("1453", "links", 1) in client.parse_calls
    report = db.run_report(conn, result.run_id)
    assert report["channels"]["D2"]["counts"]["new"] == 3
    assert any(r["qid"] == "Q7186" for r in report["channels"]["D2"]["rejected"])
    # A linked title with no Wikipedia article goes to the review queue (ED-1).
    assert report["unresolved"] == [{
        "channel": "D2", "source": "timeline: Timeline of the Ottoman Empire",
        "title": "Nonexistent battle", "reason": "no Wikidata item for this title",
    }]


def test_rerun_does_not_duplicate_and_keeps_d1_records(conn, settings, exclusions):
    wikidata.sweep(conn, FakeWiki(ITEMS), settings, exclusions, slices=[(1400, 1500)])
    before = conn.execute("SELECT COUNT(*) FROM discovery_records WHERE channel = 'D1'").fetchone()[0]
    db.set_override(conn, "Q160077", "title", "The Fall")

    first = discovery.run_timelines(conn, fake(), settings, exclusions, d2_config())
    second = discovery.run_timelines(conn, fake(), settings, exclusions, d2_config())
    assert first.run_id != second.run_id

    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == len(events_by_qid(conn))
    assert len(records(conn, "D2")) == 4
    assert conn.execute("SELECT COUNT(*) FROM discovery_records WHERE channel = 'D1'").fetchone()[0] == before
    assert db.channels_for(conn, "Q160077") == ["D1", "D2"]
    assert events_by_qid(conn)["Q160077"]["title"] == "The Fall"
    counts = db.run_report(conn, second.run_id)["channels"]["D2"]["counts"]
    assert counts["new"] == 0 and counts["changed"] == 0
    assert len(db.review_queue(conn)) == 1


def vital_config():
    return DiscoveryConfig(vital=[(4, "Wikipedia:Vital articles/Level/4/History"),
                                  (5, "Wikipedia:Vital articles/Level/5/History")])


def seeds_config():
    return DiscoveryConfig(seeds=[
        Source(key="seed list: teaching", titles=["fall of Constantinople"], qids=["Q193"]),
        Source(key="seed list: UNESCO Asia", pages=["List of World Heritage Sites in Asia"]),
    ])


@pytest.mark.parametrize("run, cfg, channel, n_records", [
    (discovery.run_vital, vital_config, "D3", 4),
    (discovery.run_seeds, seeds_config, "D4", 3),
])
def test_vital_and_seed_reruns_do_not_duplicate(conn, settings, exclusions, run, cfg, channel, n_records):
    first = run(conn, fake(), settings, exclusions, cfg())
    events_after_first = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    records_after_first = records(conn, channel)
    queue_after_first = [(r["channel"], r["source"], r["title"]) for r in db.review_queue(conn)]
    second = run(conn, fake(), settings, exclusions, cfg())
    assert first.run_id != second.run_id

    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == events_after_first
    assert conn.execute("SELECT COUNT(*) FROM discovery_records WHERE channel = ?",
                        (channel,)).fetchone()[0] == n_records
    assert records(conn, channel) == records_after_first and len(records_after_first) == n_records
    assert [(r["channel"], r["source"], r["title"]) for r in db.review_queue(conn)] == queue_after_first
    counts = db.run_report(conn, second.run_id)["channels"][channel]["counts"]
    assert counts["new"] == 0 and counts["changed"] == 0


@pytest.mark.parametrize("run, cfg", [
    (discovery.run_timelines, d2_config),
    (discovery.run_vital, vital_config),
    (discovery.run_seeds, seeds_config),
])
def test_editorial_channels_do_not_exclude_d1_events(conn, settings, exclusions, run, cfg):
    wikidata.sweep(conn, FakeWiki(ITEMS), settings, exclusions, slices=[(1400, 1500)])
    assert "D1" in db.channels_for(conn, "Q160077")
    exclusions.classes["Q178561"] = "battle (owner added)"
    result = run(conn, fake(), settings, exclusions, cfg())

    rejected = db.run_report(conn, result.run_id)["channels"][result.channel]["rejected"]
    assert any(r["qid"] == "Q160077" for r in rejected)
    assert events_by_qid(conn)["Q160077"]["excluded_reason"] is None


def test_editorial_channel_still_flags_its_own_events(conn, settings, exclusions):
    discovery.run_timelines(conn, fake(), settings, exclusions, d2_config())
    assert db.channels_for(conn, "Q8681") == ["D2"]
    exclusions.classes["Q11016"] = "technology (owner added)"
    discovery.run_timelines(conn, fake(), settings, exclusions, d2_config(), resume=False)
    assert events_by_qid(conn)["Q8681"]["excluded_reason"].startswith("excluded class Q11016")


class NestedSectionsClient:
    """A year page whose Events section has an "Events by place" subsection."""

    SECTIONS = [
        {"toclevel": 1, "level": "2", "line": "Events", "number": "1", "index": "1"},
        {"toclevel": 2, "level": "3", "line": "Events by place", "number": "1.1", "index": "2"},
        {"toclevel": 1, "level": "2", "line": "Births", "number": "2", "index": "3"},
        {"toclevel": 2, "level": "3", "line": "Events of note", "number": "2.1", "index": "4"},
    ]
    LINKS = {1: ["Fall of Constantinople", "Printing press"], 2: ["Printing press"],
             3: ["Marie Curie"], 4: ["Oldowan"]}

    def __init__(self):
        self.calls = []

    def request_json(self, url, *, params=None, **kw):
        self.calls.append((params["prop"], params.get("section")))
        if params["prop"] == "sections":
            return {"parse": {"sections": self.SECTIONS}}
        return {"parse": {"links": [{"ns": 0, "title": t} for t in self.LINKS[params["section"]]]}}


def test_page_links_fetches_only_top_level_wanted_sections():
    client = NestedSectionsClient()
    links = wikipedia.page_links(client, "1453", ["Events"])
    # Section 1 already contains 1.1, so 1.1 is not fetched again; 2.1 sits
    # under an unwanted section, so it is the top match there and is fetched.
    assert [c for c in client.calls if c[0] == "links"] == [("links", 1), ("links", 4)]
    assert links == ["Fall of Constantinople", "Printing press", "Oldowan"]


def test_queued_title_is_closed_when_it_resolves_later(conn, settings, exclusions):
    discovery.run_timelines(conn, fake(), settings, exclusions, d2_config())
    assert [r["title"] for r in db.review_queue(conn)] == ["Nonexistent battle"]
    articles = {**ARTICLES, "Nonexistent battle": "Q1001"}
    client = FakeWiki(ITEMS, pages=PAGES, articles=articles, redirects=REDIRECTS)
    discovery.run_timelines(conn, client, settings, exclusions, d2_config())
    assert db.review_queue(conn) == []
    assert [r["title"] for r in db.review_queue(conn, "resolved")] == ["Nonexistent battle"]
    assert "Q1001" in events_by_qid(conn)


def test_failed_page_is_recorded_and_run_continues_then_resumes(conn, settings, exclusions):
    cfg = d2_config()
    cfg.timeline_pages.append("Timeline of nothing")  # missing page
    result = discovery.run_timelines(conn, fake(fail_pages={"Timeline of the Ottoman Empire"}),
                                     settings, exclusions, cfg)
    assert result.sources_failed == 2 and result.sources_done == 2
    report = db.run_report(conn, result.run_id)
    assert report["status"] == "finished_with_errors"
    failed = {s["slice"]: s["error"] for s in report["failed_slices"]}
    assert "page not found" in failed["timeline: Timeline of nothing"]
    assert "Q12544" not in events_by_qid(conn)

    # A crashed run resumes and only repeats the lists that did not finish.
    conn.execute("UPDATE runs SET status = 'running' WHERE id = ?", (result.run_id,))
    client = fake()
    again = discovery.run_timelines(conn, client, settings, exclusions, cfg)
    assert again.run_id == result.run_id and again.resumed
    pages_read = {c[0] for c in client.parse_calls}
    assert "Timeline of historic inventions" not in pages_read
    assert "Timeline of the Ottoman Empire" in pages_read
    assert "Q12544" in events_by_qid(conn)


def test_resolution_failure_does_not_stop_the_run(conn, settings, exclusions):
    result = discovery.run_timelines(conn, fake(fail_resolve=True), settings, exclusions, d2_config())
    assert result.sources_failed == 3
    assert events_by_qid(conn) == {}


def test_vital_articles_record_each_level(conn, settings, exclusions):
    cfg = DiscoveryConfig(vital=[(4, "Wikipedia:Vital articles/Level/4/History"),
                                 (5, "Wikipedia:Vital articles/Level/5/History")])
    discovery.run_vital(conn, fake(), settings, exclusions, cfg)
    assert set(events_by_qid(conn)) == {"Q160077", "Q193", "Q99"}
    assert records(conn, "D3") == {
        ("Q160077", "vital level 4: Wikipedia:Vital articles/Level/4/History"),
        ("Q193", "vital level 4: Wikipedia:Vital articles/Level/4/History"),
        ("Q160077", "vital level 5: Wikipedia:Vital articles/Level/5/History"),
        ("Q99", "vital level 5: Wikipedia:Vital articles/Level/5/History"),
    }
    # Project-namespace links are not candidates; an article without an item is queued.
    assert [r["title"] for r in db.review_queue(conn)] == ["Draft article"]


def test_seed_lists_take_titles_qids_and_pages(conn, settings, exclusions):
    cfg = DiscoveryConfig(seeds=[
        Source(key="seed list: teaching", titles=["fall of Constantinople"], qids=["Q193"]),
        Source(key="seed list: UNESCO Asia", pages=["List of World Heritage Sites in Asia"]),
    ])
    result = discovery.run_seeds(conn, fake(), settings, exclusions, cfg)
    assert result.sources_done == 2
    assert records(conn, "D4") == {
        ("Q160077", "seed list: teaching"),  # lower-case title normalized by Wikipedia
        ("Q193", "seed list: teaching"),
        ("Q12544", "seed list: UNESCO Asia"),
    }


def test_editorial_lists_feed_the_lists_signal(conn, settings, exclusions):
    cfg = DiscoveryConfig(vital=[(4, "Wikipedia:Vital articles/Level/4/History"),
                                 (5, "Wikipedia:Vital articles/Level/5/History")])
    discovery.run_vital(conn, fake(), settings, exclusions, cfg)
    discovery.run_timelines(conn, fake(), settings, exclusions, d2_config())
    scoring.score_all(conn, ScoringSettings(w_languages=0, w_views=0, w_lists=1, w_links=0, bucket_weight=0))
    ev = events_by_qid(conn)
    # Constantinople is on two Vital levels, a timeline and a year page.
    assert ev["Q160077"]["significance"] == pytest.approx(1.0)
    assert ev["Q160077"]["significance"] > ev["Q193"]["significance"] > 0


def test_load_discovery_config_and_titles(tmp_path):
    cfg = discovery.load_discovery_config(DEFAULT_CONFIG_DIR)
    assert cfg.timeline_pages and cfg.vital and cfg.seeds
    assert {lvl for lvl, _ in cfg.vital} == {4, 5}
    sources = discovery.timeline_sources(cfg)
    assert len({s.key for s in sources}) == len(sources)
    skip = cfg.skip_patterns
    for t in ("1453", "44 BC", "AD 79", "1450s", "15th century", "May 29", "List of wars", "Timeline of art"):
        assert any(rx.search(t) for rx in skip), t
    for t in ("Fall of Constantinople", "Printing press", "1453 in science"):
        assert not any(rx.search(t) for rx in skip), t

    assert [discovery.year_title(y) for y in (-43, 0, 1, 79, 1453)] == ["44 BC", "1 BC", "AD 1", "AD 79", "1453"]
    assert [discovery.century_title(c) for c in (-5, -1, 1, 2, 3, 11, 21)] == [
        "5th century BC", "1st century BC", "1st century", "2nd century", "3rd century", "11th century", "21st century"]

    (tmp_path / "seeds.toml").write_text('[[list]]\nname = "x"\nqids = ["not-a-qid"]\n')
    with pytest.raises(ValueError):
        discovery.load_discovery_config(tmp_path)
    (tmp_path / "seeds.toml").write_text('[[list]]\nname = "x"\n[[list]]\nname = "x"\n')
    with pytest.raises(ValueError):
        discovery.load_discovery_config(tmp_path)


def test_resolve_titles_batches_by_fifty():
    titles = [f"T{i}" for i in range(120)]
    client = FakeWiki([], articles={t: f"Q{i}" for i, t in enumerate(titles)})
    out = wikipedia.resolve_titles(client, titles)
    assert [len(b) for b in client.resolve_calls] == [50, 50, 20]
    assert out["T119"] == "Q119"


def test_cli_seeds_run_and_queue(tmp_path, capsys, monkeypatch):
    cfg = tmp_path / "config"
    shutil.copytree(DEFAULT_CONFIG_DIR, cfg)
    (cfg / "seeds.toml").write_text(
        '[[list]]\nname = "teaching"\ntitles = ["Fall of Constantinople", "Draft article"]\n')
    monkeypatch.setattr(cli, "make_client", lambda settings: fake())
    dbpath = tmp_path / "a.db"
    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "seeds"]) == 0
    out = capsys.readouterr().out
    assert "D4: 1 new" in out
    assert "review queue" in out
    run_report = json.loads((tmp_path / "data" / "reports" / "run-1.json").read_text())
    assert run_report["unresolved"][0]["title"] == "Draft article"
    assert (tmp_path / "data" / "reports" / "coverage.json").exists()

    assert cli.main(["--config", str(cfg), "--db", str(dbpath), "queue"]) == 0
    assert "Draft article" in capsys.readouterr().out
