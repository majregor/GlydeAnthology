import json
import shutil

import pytest
from PIL import Image

from anthology import cli, coverage, db, export
from anthology.config import DEFAULT_CONFIG_DIR
from anthology.httpclient import HttpClient
from anthology.media import build_sources, pipeline, rules as media_rules
from anthology.media.base import Candidate
from tests.fake_commons import FakeCommons, media_file
from tests.test_db import record

QID = "Q100"
P18, P242 = "File:Signing.jpg", "File:Colonies.png"
LEAD, PHOTO, SMALL = "File:Hall.jpg", "File:Bell.jpg", "File:Seal small.jpg"
FAIR, GFDL, NOLICENSE = "File:Fair.jpg", "File:Gfdl.jpg", "File:Mystery.jpg"
FLAG, VIDEO, IN_CATEGORY = "File:Flag of Somewhere.svg", "File:Speech.webm", "File:Draft.jpg"


@pytest.fixture
def rules():
    return media_rules.MediaRules.load(DEFAULT_CONFIG_DIR / "media.toml")


@pytest.fixture
def media_dir(tmp_path):
    return tmp_path / "media"


def add_event(conn, qid=QID, tier=1, status="auto_approved", **kw):
    base = dict(qid=qid, title="Declaration of Independence", start_year=1776, start_month=7, start_day=4,
                primary_domain="politics", classes=[], enwiki_title="Declaration", display_date="4 July 1776")
    base.update(kw)
    db.upsert_event(conn, record(**base), channel="D1", source="s")
    conn.execute("UPDATE events SET tier = ?, status = ? WHERE qid = ?", (tier, status, qid))
    conn.commit()


def full_fake(**kw):
    files = {
        P18: media_file(4000, 3000, license="Public domain", author="John Trumbull", date="1851",
                        categories=["Paintings of the Declaration of Independence"]),
        P242: media_file(2000, 1500, mime="image/png", categories=["Locator maps"]),
        LEAD: media_file(3000, 2000, date="2012-05-03 14:22:11", categories=["Independence Hall"]),
        PHOTO: media_file(2400, 1600),
        SMALL: media_file(900, 700),
        FAIR: media_file(license="Fair use"),
        GFDL: media_file(license="GFDL"),
        NOLICENSE: media_file(license=""),
        FLAG: media_file(1200, 800, mime="image/svg+xml", categories=["SVG flags of countries"]),
        IN_CATEGORY: media_file(1800, 1400, categories=["Manuscripts of 1776"]),
    }
    options = dict(
        claims={QID: {"image": P18, "map": P242, "category": "Independence"}},
        articles={"Declaration": (LEAD, [LEAD, PHOTO, SMALL, FAIR, GFDL, NOLICENSE, FLAG, VIDEO])},
        categories={"Independence": [IN_CATEGORY, P18, VIDEO]},
    )
    options.update(kw)
    return FakeCommons(files, **options)


def run(conn, fake, settings, rules, media_dir, **kw):
    return pipeline.run_media(conn, build_sources(fake), rules, settings.media, media_dir, **kw)


def items(conn, qid=QID):
    return {m["file"]: m for m in db.media_for(conn, qid)}


def stored(media_dir):
    return sorted(p for p in media_dir.rglob("*") if p.is_file())


def test_candidates_are_judged_selected_and_stored_in_three_sizes(conn, settings, rules, media_dir):
    add_event(conn)
    fake = full_fake()
    result = run(conn, fake, settings, rules, media_dir)
    assert result.failed == 0
    got = items(conn)
    assert set(got) == {P18, P242, LEAD, PHOTO, SMALL, FAIR, GFDL, NOLICENSE, FLAG, IN_CATEGORY}  # no video
    assert [got[f]["origin"] for f in (P18, P242, LEAD, PHOTO, IN_CATEGORY)] == [
        "p18", "p242", "lead", "article", "category"]

    assert got[FAIR]["rejected_reason"] == "license not accepted: Fair use"
    assert got[GFDL]["rejected_reason"] == "license not accepted: GFDL"
    assert got[NOLICENSE]["rejected_reason"] == "license unclear: none stated"
    assert got[SMALL]["rejected_reason"].startswith("low resolution: 900 px")
    assert got[FLAG]["rejected_reason"].startswith("decorative:")

    selected = {f for f, m in got.items() if m["status"] == "selected"}
    assert selected == {P18, P242, LEAD, PHOTO, IN_CATEGORY}
    assert got[P242]["type"] == "map" and got[P18]["type"] == "artwork"
    assert got[IN_CATEGORY]["type"] == "document" and got[LEAD]["type"] == "photograph"
    assert got[P18]["depiction_label"] == "painted 1851, 75 years after the event"
    assert (got[P18]["made_year"], got[P18]["made_precision"]) == (1851, 9)
    assert got[P18]["license"] == "Public domain" and got[P18]["author"] == "John Trumbull"
    assert got[P18]["attribution"] == '"Signing" by John Trumbull, Public domain, via Wikimedia Commons'
    assert got[LEAD]["attribution"] == ('"Hall" by Jane Doe, CC BY-SA 4.0 '
                                        "(https://creativecommons.org/licenses/by-sa/4.0), via Wikimedia Commons")
    assert got[P18]["source_url"].endswith("/wiki/File:Signing.jpg")
    assert got[P18]["original_url"].endswith("/original/Signing.jpg")

    for name, size in (("thumbnail", 320), ("medium", 800), ("full", 1600)):
        with Image.open(media_dir / got[P18][f"{name}_path"]) as img:
            assert img.format == "JPEG" and max(img.size) == size
    assert len(stored(media_dir)) == 5 * 3
    for f, m in got.items():
        if f not in selected:
            assert m["thumbnail_path"] is None and m["full_path"] is None


def test_other_tiers_keep_one_and_the_most_trusted_wins(conn, settings, rules, media_dir):
    add_event(conn, tier=2)
    run(conn, full_fake(), settings, rules, media_dir)
    assert [f for f, m in items(conn).items() if m["status"] == "selected"] == [P18]
    assert len(stored(media_dir)) == 3


def test_candidates_are_capped(conn, settings, rules, media_dir):
    add_event(conn)
    settings.media.max_candidates = 3
    fake = full_fake()
    run(conn, fake, settings, rules, media_dir)
    assert set(items(conn)) == {P18, P242, LEAD}
    assert not [c for c in fake.calls if c[0] == "category"]


def test_article_icons_do_not_use_up_the_cap(conn, settings, rules, media_dir):
    add_event(conn)
    settings.media.max_candidates = 2
    flags = [f"File:Flag of {n}.svg" for n in "ABC"]
    fake = FakeCommons(
        {"File:Photo.jpg": media_file(), "File:View.jpg": media_file()},
        articles={"Declaration": (None, [*flags, "File:Photo.jpg", "File:View.jpg"])},
    )
    run(conn, fake, settings, rules, media_dir)
    assert set(items(conn)) == {"File:Photo.jpg", "File:View.jpg"}


def test_a_small_image_is_kept_and_flagged_when_it_is_the_only_one(conn, settings, rules, media_dir):
    add_event(conn)
    fake = FakeCommons({SMALL: media_file(900, 700)}, claims={QID: {"image": SMALL}})
    assert run(conn, fake, settings, rules, media_dir).failed == 0
    m = items(conn)[SMALL]
    assert m["status"] == "selected" and m["low_resolution"] == 1 and m["rejected_reason"] is None
    with Image.open(media_dir / m["full_path"]) as img:
        assert max(img.size) == 899  # a resized copy, never the original, never enlarged


def test_only_the_larger_of_two_near_identical_images_is_kept(conn, settings, rules, media_dir):
    add_event(conn)
    fake = FakeCommons(
        {"File:Small copy.jpg": media_file(1500, 1125, seed="same"),
         "File:Large copy.jpg": media_file(3000, 2250, seed="same")},
        claims={QID: {"image": "File:Small copy.jpg"}},
        articles={"Declaration": (None, ["File:Large copy.jpg"])},
    )
    run(conn, fake, settings, rules, media_dir)
    got = items(conn)
    assert got["File:Large copy.jpg"]["status"] == "selected"
    assert got["File:Small copy.jpg"]["status"] == "rejected"
    assert got["File:Small copy.jpg"]["rejected_reason"] == "near-duplicate of File:Large copy.jpg"


def test_war_events_and_graphic_categories_are_sensitive(conn, settings, rules, media_dir):
    add_event(conn, qid="Q1", title="Battle of X", primary_domain="war", enwiki_title=None)
    add_event(conn, qid="Q2", title="Great Exhibition", enwiki_title=None)
    fake = FakeCommons(
        {"File:A.jpg": media_file(), "File:B.jpg": media_file(), "File:C.jpg": media_file(categories=["Executions"])},
        claims={"Q1": {"image": "File:A.jpg"}, "Q2": {"image": "File:B.jpg", "map": "File:C.jpg"}},
    )
    run(conn, fake, settings, rules, media_dir)
    assert items(conn, "Q1")["File:A.jpg"]["sensitive"] == 1
    assert items(conn, "Q2")["File:B.jpg"]["sensitive"] == 0
    assert items(conn, "Q2")["File:C.jpg"]["sensitive"] == 1


def test_prehistory_prefers_and_labels_artifacts(conn, settings, rules, media_dir):
    add_event(conn, tier=2, title="Oldowan", start_year=-3_300_000, start_month=None, start_day=None,
              start_precision=3, primary_domain="prehistory")
    fake = FakeCommons(
        {"File:Valley.jpg": media_file(), "File:Chopper.jpg": media_file(categories=["Stone tools"])},
        claims={QID: {"image": "File:Valley.jpg"}},
        articles={"Declaration": (None, ["File:Chopper.jpg"])},
    )
    run(conn, fake, settings, rules, media_dir)
    got = items(conn)
    assert got["File:Chopper.jpg"]["status"] == "selected" and got["File:Valley.jpg"]["status"] == "candidate"
    assert got["File:Chopper.jpg"]["type"] == "artifact"
    assert got["File:Chopper.jpg"]["depiction_label"] == "artifact"


def test_a_second_run_adds_and_downloads_nothing(conn, settings, rules, media_dir):
    add_event(conn)
    fake = full_fake()
    run(conn, fake, settings, rules, media_dir)
    count, downloads, calls = len(items(conn)), len(fake.downloads), len(fake.calls)
    assert run(conn, fake, settings, rules, media_dir).processed == 0
    assert (len(items(conn)), len(fake.downloads), len(fake.calls)) == (count, downloads, calls)
    # A refresh looks again but already has the hashes and files.
    assert run(conn, fake, settings, rules, media_dir, refresh=True).processed == 1
    assert (len(items(conn)), len(fake.downloads)) == (count, downloads)


def test_owner_decisions_survive_a_refresh(conn, settings, rules, media_dir):
    add_event(conn)
    fake = full_fake()
    run(conn, fake, settings, rules, media_dir)
    got = items(conn)
    rejected_files = [media_dir / got[P18][f] for f in db.MEDIA_PATH_FIELDS]
    pipeline.override(conn, got[P18]["id"], "rejected", media_dir)
    pipeline.override(conn, got[GFDL]["id"], "approved", media_dir)
    run(conn, fake, settings, rules, media_dir, refresh=True)
    got = items(conn)
    assert got[P18]["status"] == "rejected" and got[P18]["rejected_reason"] == "rejected by owner"
    assert got[P18]["full_path"] is None and not any(p.exists() for p in rejected_files)
    assert got[GFDL]["status"] == "selected" and (media_dir / got[GFDL]["full_path"]).is_file()
    # An approved file stays even when the source no longer offers it.
    fake.articles["Declaration"] = (LEAD, [LEAD, PHOTO])
    run(conn, fake, settings, rules, media_dir, refresh=True)
    got = items(conn)
    assert got[GFDL]["status"] == "selected" and got[GFDL]["full_path"]
    assert got[FAIR]["rejected_reason"] == pipeline.NOT_OFFERED


def test_upsert_media_writes_only_known_columns_it_is_given(conn):
    add_event(conn)
    key = {"qid": QID, "source": "commons", "file": P18}
    media_id = db.upsert_media(conn, {**key, "author": "O'Brien; --", "sensitive": 1})
    assert db.upsert_media(conn, {**key, "license": "CC0"}) == media_id
    m = items(conn)[P18]
    assert (m["author"], m["license"], m["sensitive"], m["status"]) == ("O'Brien; --", "CC0", 1, "candidate")
    for row in ({**key, "license": "PD", "nope = 1 --": 2}, {**key, "file": P242, "nope": 2}):
        with pytest.raises(KeyError):
            db.upsert_media(conn, row)
    assert {f: m["license"] for f, m in items(conn).items()} == {P18: "CC0"}


def test_one_failing_event_is_recorded_and_the_run_carries_on(conn, settings, rules, media_dir):
    add_event(conn, qid="Q1", enwiki_title=None)
    add_event(conn, qid="Q2", enwiki_title=None)
    fake = FakeCommons(
        {"File:B.jpg": media_file()},
        claims={"Q1": {"category": "Broken"}, "Q2": {"image": "File:B.jpg"}},
        fail_categories={"Broken"},
    )
    result = run(conn, fake, settings, rules, media_dir)
    assert (result.processed, result.failed) == (2, 1)
    assert items(conn, "Q2")["File:B.jpg"]["status"] == "selected"
    report = pipeline.media_report(conn, settings.media)
    assert [f["qid"] for f in report["failed_events"]] == ["Q1"] and "503" in report["failed_events"][0]["error"]
    # The failed event is tried again; the finished one is not.
    fake.fail_categories.clear()
    result = run(conn, fake, settings, rules, media_dir)
    assert (result.processed, result.failed) == (1, 0)


def test_the_next_best_replaces_a_file_that_cannot_be_downloaded(conn, settings, rules, media_dir):
    add_event(conn, tier=2)
    fake = full_fake(fail_downloads={P18})
    result = run(conn, fake, settings, rules, media_dir)
    assert result.failed == 1
    assert [f for f, m in items(conn).items() if m["status"] == "selected"] == [P242]


def test_eligibility_tiers_limit_and_redo(conn, settings, rules, media_dir):
    add_event(conn, qid="Q1", tier=1, status="needs_review", enwiki_title=None, regions=["Global"], lat=None, lon=None)
    add_event(conn, qid="Q2", tier=2, status="approved", enwiki_title=None)
    add_event(conn, qid="Q3", tier=3, enwiki_title=None)
    add_event(conn, qid="Q4", tier=1, status="rejected", enwiki_title=None)
    qids = lambda **kw: [e["qid"] for e in pipeline.pending_events(conn, settings.media, **kw)]
    assert qids() == ["Q1", "Q2"]
    assert qids(tiers=[3]) == ["Q3"]
    fake = FakeCommons({})
    assert run(conn, fake, settings, rules, media_dir, limit=1).processed == 1
    assert qids() == ["Q2"]
    assert [p.qid for p in run(conn, fake, settings, rules, media_dir, redo=["Q3"]).plans] == ["Q3"]
    with pytest.raises(ValueError, match="Q999"):
        qids(redo=["Q999"])
    # A refresh stopped by its limit leaves the rest queued.
    run(conn, fake, settings, rules, media_dir)
    run(conn, fake, settings, rules, media_dir, refresh=True, limit=1)
    assert qids() == ["Q2"]


def test_dry_run_downloads_and_writes_nothing(conn, settings, rules, media_dir):
    add_event(conn)
    fake = full_fake()
    result = run(conn, fake, settings, rules, media_dir, dry_run=True)
    assert result.selected == 5 and fake.downloads == [] and not media_dir.exists()
    assert items(conn) == {}
    assert conn.execute("SELECT COUNT(*) FROM media_events").fetchone()[0] == 0


def test_export_report_and_coverage_use_the_selected_media(conn, settings, rules, media_dir, tmp_path):
    add_event(conn)
    assert [t for t in coverage.coverage_report(conn, settings)["targets"] if t["id"] == "media"][0]["met"] is False
    run(conn, full_fake(), settings, rules, media_dir)
    out = tmp_path / "export"
    export.export_app(conn, out, media_dir=media_dir)
    event = json.loads((out / "eras" / "early-modern.json").read_text())["events"][0]
    assert len(event["media"]) == 5
    first = event["media"][0]
    assert set(first) == {"type", "files", "width", "height", "date_made", "depiction_label", "license",
                          "license_url", "author", "attribution", "source_url", "sensitive", "caption"}
    assert first["attribution"].startswith('"Signing" by John Trumbull')
    assert first["date_made"] == {"year": 1851, "month": None, "day": None, "precision": 9}
    for path in first["files"].values():
        assert path.startswith("../media/") and (out / path).is_file()

    target = [t for t in coverage.coverage_report(conn, settings)["targets"] if t["id"] == "media"][0]
    assert target["met"] is True and target["actual"] == 1.0 and target["tier1_without_media"] == 0
    report = pipeline.media_report(conn, settings.media)
    assert report["tiers"][1] == {"with_media": 1, "without_media": 0}
    assert report["types"]["map"] == 1 and report["licenses"]["Public domain"] == 1
    assert report["rejections"]["license not accepted: GFDL"] == 1 and report["rejections"]["low resolution"] == 1
    assert report["sensitive"]["selected"] == 0

    backup = tmp_path / "b.json"
    export.export_backup(conn, backup)
    assert len(json.loads(backup.read_text())["tables"]["media"]) == 10


def test_cli_media_report_and_override(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config"
    shutil.copytree(DEFAULT_CONFIG_DIR, cfg)
    dbpath, media = tmp_path / "a.db", tmp_path / "files"
    conn = db.connect(dbpath)
    add_event(conn)
    monkeypatch.setattr(cli, "make_client", lambda settings: full_fake())
    base = ["--config", str(cfg), "--db", str(dbpath), "--media-dir", str(media)]

    assert cli.main([*base, "media", "--dry-run"]) == 0
    assert "would select 5" in capsys.readouterr().out and not media.exists()
    assert cli.main([*base, "media", "--tiers", "1", "--limit", "5"]) == 0
    assert len(stored(media)) == 15
    assert cli.main([*base, "media-report"]) == 0
    assert "Tier 1: 1 with media, 0 without" in capsys.readouterr().out
    item = items(conn)[P18]
    assert cli.main([*base, "media-report", "--event", QID]) == 0
    assert f"{item['id']}\tselected\tartwork" in capsys.readouterr().out
    assert cli.main([*base, "media-override", str(item["id"]), "reject"]) == 0
    assert len(stored(media)) == 12
    assert cli.main([*base, "media-override", str(item["id"]), "clear"]) == 0
    assert cli.main([*base, "media"]) == 0
    assert items(conn)[P18]["status"] == "selected" and len(stored(media)) == 15
    conn.close()


@pytest.mark.parametrize("name", [
    "CC BY-NC-SA 3.0", "CC BY-NC-SA", "PD Russia",
    "Public domain", "CC0", "CC BY 2.0", "CC BY-SA 3.0 de", "CC BY-NC 4.0", "CC BY 2.5", "CC-BY-SA-3.0",
    "CC BY-SA 3.0 igo",
])
def test_accepted_licenses(name):
    assert media_rules.license_problem(name) is None


@pytest.mark.parametrize("name", [
    "", "Fair use", "GFDL", "CC BY-ND 2.0", "CC BY-NC-ND 4.0", "Attribution",
    "No restrictions", "Copyrighted",
])
def test_refused_licenses(name):
    assert media_rules.license_problem(name)


@pytest.mark.parametrize("text, expected", [
    ("1851", (1851, None, None, 9)),
    ("2012-05-03 14:22:11", (2012, 5, 3, 11)),
    ("4 July 1776", (1776, 7, 4, 11)),
    ("circa 1850s", (1850, None, None, 8)),
    ("18th century", (1701, None, None, 7)),
    ("44 BC", (-43, None, None, 9)),
    ("1851 date QS:P571,+1851-00-00T00:00:00Z/9", (1851, None, None, 9)),
    ("unknown", None),
])
def test_parse_date_made(text, expected):
    d = media_rules.parse_date_made(text)
    assert (d and (d.year, d.month, d.day, d.precision)) == expected


def test_file_downloads_use_the_polite_client():
    seen = []

    def transport(req, timeout):
        seen.append(req.get_header("User-agent"))
        return (503, {}, b"") if len(seen) == 1 else (200, {}, b"\xff\xd8bytes")

    client = HttpClient("test-agent", min_interval=0, transport=transport, sleep=lambda s: None)
    assert client.request_bytes("https://upload.example/x.jpg") == b"\xff\xd8bytes"
    assert seen == ["test-agent", "test-agent"]


def judge(rules, file, event=None, **kw):
    info = media_file(**kw)
    c = Candidate(file=file, origin="article", trust=3, width=info["width"], height=info["height"],
                  mime=info["mime"], license="CC0", categories=kw.get("categories", []))
    event = record(title="Great Exhibition", primary_domain="culture", classes=[], **(event or {}))
    return media_rules.assess(c, event, rules, site_name="Wikimedia Commons", later_after=10)


@pytest.mark.parametrize("file, options", [
    ("File:Search icon.png", {}),
    ("File:Company logo.jpg", {}),
    ("File:Flag of France.png", {}),
    ("File:Coat of arms of Spain.png", {}),
    ("File:Signature of John Hancock.jpg", {}),
    ("File:Dot.jpg", {"width": 40, "height": 40}),
    ("File:Emblem.png", {"categories": ["Logos of organizations"]}),
    ("File:Arrow.gif", {"mime": "image/gif"}),
])
def test_decorative_files_are_rejected(rules, file, options):
    assert judge(rules, file, **options)["rejected_reason"].startswith("decorative:")


@pytest.mark.parametrize("title", ["Rwandan genocide", "Boston Massacre", "Terrorism in X", "Lisbon disaster"])
def test_violent_and_disaster_events_are_sensitive(rules, title):
    event = record(title=title, primary_domain="society", classes=[])
    assert rules.sensitive_for_event(event)


@pytest.mark.parametrize("category", [
    "Dead bodies in 1918", "Wounds", "Executions in France", "Atrocities in the Congo",
])
def test_graphic_file_categories_are_sensitive(rules, category):
    assert judge(rules, "File:A.jpg", categories=[category])["sensitive"] == 1


@pytest.mark.parametrize("category, label", [
    ("Archaeological sites in Tanzania", "archaeological site"),
    ("Reconstructions of early humans", "reconstruction"),
])
def test_prehistoric_sites_and_reconstructions_are_preferred_and_labeled(rules, category, label):
    item = judge(rules, "File:A.jpg", event={"start_year": -10_000, "start_precision": 6},
                 categories=[category])
    assert item["preferred"] and item["depiction_label"] == label


def test_audio_files_are_skipped(conn, settings, rules, media_dir):
    add_event(conn)
    fake = FakeCommons(
        {"File:Anthem.dat": media_file(mime="audio/midi")},
        articles={"Declaration": (None, ["File:Speech.ogg", "File:Anthem.dat"])},
    )
    run(conn, fake, settings, rules, media_dir)
    assert items(conn) == {}


class _LoopingApi:
    """A MediaWiki API that keeps answering 'continue', as Commons sometimes does."""

    def __init__(self, repeat: bool):
        self.repeat = repeat
        self.calls = 0

    def request_json(self, url, *, params=None, form=None, accept=None):
        self.calls += 1
        token = "same" if self.repeat else f"next-{self.calls}"
        return {"continue": {"iicontinue": token, "continue": "||"},
                "query": {"pages": [{"title": "File:A.jpg", "imageinfo": [{"thumburl": "u"}]}]}}


def test_query_stops_when_continuation_repeats():
    import pytest
    from anthology.httpclient import HttpError
    from anthology.media.commons import _query
    api = _LoopingApi(repeat=True)
    with pytest.raises(HttpError, match="repeated itself"):
        _query(api, "https://commons.example/api", {"prop": "imageinfo", "titles": "File:A.jpg"})
    assert api.calls == 2


def test_query_stops_after_too_many_continuations():
    import pytest
    from anthology.httpclient import HttpError
    from anthology.media import commons
    api = _LoopingApi(repeat=False)
    with pytest.raises(HttpError, match="did not finish"):
        commons._query(api, "https://commons.example/api", {"prop": "imageinfo", "titles": "File:A.jpg"})
    assert api.calls == commons.MAX_CONTINUE_ROUNDS


def _svg(origin, file="File:Thing.svg", width=512, height=400, **kw):
    return Candidate(file=file, origin=origin, trust=0, mime="image/svg+xml",
                     width=width, height=height, license="CC BY-SA 4.0", **kw)


def test_svg_counts_as_full_resolution():
    assert pipeline._long_side({"mime": "image/svg+xml", "width": 456, "height": 300}) >= 1600
    assert pipeline._long_side({"mime": "image/jpeg", "width": 456, "height": 300}) == 456


def test_svg_main_image_is_kept_as_a_document_but_article_svgs_are_not(rules):
    lead = _svg("lead", file="File:Colour 18-col PT with labels.svg")
    assert rules.decorative_reason(lead, rules.classify(lead, None)) is None
    assert rules.classify(lead, None) == "document"
    assert rules.decorative_reason(_svg("p18"), "document") is None
    chart = _svg("article", file="File:Chatgpt usage chart.svg")
    assert rules.decorative_reason(chart, rules.classify(chart, None)).startswith("decorative: file type")


def test_svg_map_from_an_article_is_kept(rules):
    m = _svg("article", file="File:Europe map 1648.svg", categories=["Maps of Europe"])
    assert rules.classify(m, None) == "map"
    assert rules.decorative_reason(m, "map") is None


def test_more_licenses_accepted():
    lp = media_rules.license_problem
    assert lp("CC BY-NC-SA 4.0") is None
    assert lp("CC BY-NC-SA 2.0 de") is None
    assert lp("PD Russia") is None
    assert lp("CC BY-NC-ND 2.0") is not None
    assert lp("CC BY-ND 4.0") is not None


class _BatchLoopingCommons:
    """Commons that loops on batches of resized URLs but answers single files."""

    def __init__(self, broken=()):
        self.broken = set(broken)
        self.calls = []

    def request_json(self, url, *, params=None, form=None, accept=None):
        titles = form["titles"].split("|")
        self.calls.append(titles)
        if len(titles) > 1 or titles[0] in self.broken:
            return {"continue": {"iicontinue": "A.jpg|20120315202842", "continue": "||"}, "query": {"pages": []}}
        t = titles[0]
        return {"query": {"pages": [{"title": t, "imageinfo": [
            {"thumburl": f"https://thumb.example/{t}/800px", "url": f"https://orig.example/{t}"}]}]}}


def test_resized_urls_fall_back_to_one_file_at_a_time():
    from anthology.media.commons import CommonsSource
    api = _BatchLoopingCommons(broken={"File:C.jpg"})
    src = CommonsSource(api)
    files = [(f"File:{n}.jpg", 4000, f"https://orig.example/File:{n}.jpg") for n in "ABC"]
    urls = src.thumbnail_urls(files, 800)
    assert urls == {"File:A.jpg": "https://thumb.example/File:A.jpg/800px",
                    "File:B.jpg": "https://thumb.example/File:B.jpg/800px"}  # C is left out, not fatal
    assert [len(c) for c in api.calls][0] == 3 and all(len(c) == 1 for c in api.calls[2:])


def test_png_with_large_embedded_text_opens():
    import io, zlib
    from PIL import PngImagePlugin
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "x" * (2 * 1024 * 1024), zip=True)  # 2 MB once decompressed
    buf = io.BytesIO()
    Image.new("RGBA", (20, 10), (255, 0, 0, 128)).save(buf, "PNG", pnginfo=info)
    img = pipeline._open_rgb(buf.getvalue())
    assert img.mode == "RGB" and img.size == (20, 10)


class _OldVersionsCommons:
    """imageinfo for a file with older versions: Commons offers to page back through them."""

    def __init__(self):
        self.calls = 0

    def request_json(self, url, *, params=None, form=None, accept=None):
        self.calls += 1
        return {"continue": {"iistart": "2012-03-15T20:28:42Z", "continue": "||"},
                "query": {"pages": [{"title": "File:A.jpg", "imageinfo": [{"thumburl": "https://thumb.example/A/800px"}]}]}}


def test_older_file_versions_are_not_followed():
    from anthology.media.commons import _query
    api = _OldVersionsCommons()
    pages, _renamed = _query(api, "https://commons.example/api", {"prop": "imageinfo", "titles": "File:A.jpg"})
    assert api.calls == 1
    assert pages[0]["imageinfo"][0]["thumburl"] == "https://thumb.example/A/800px"
