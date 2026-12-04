from anthology import cli, db
from anthology.config import DEFAULT_CONFIG_DIR
from anthology.exclusions import ExclusionList
from anthology.hierarchy import ClassHierarchy
from anthology.reclassify import reclassify
from tests.fake_wikidata import FakeWikidata, item
from tests.test_db import record

# Q900 "port city" -> Q515 city; Q901 "sea battle" -> Q178561 battle;
# Q902 "ancient kingdom" -> Q3024240 historical country -> Q6256 country.
PARENTS = {
    "Q900": ["Q515"],
    "Q901": ["Q178561"],
    "Q902": ["Q3024240"],
    "Q3024240": ["Q6256"],
    "Q515": ["Q486972"],
}


def add(conn, qid, title, **kw):
    kw.setdefault("primary_domain", None)
    kw.setdefault("regions", [])
    db.upsert_event(conn, record(qid=qid, title=title, **kw), channel="D1", source="s")


def seed(conn):
    add(conn, "Q1", "Rome", classes=["Q900"])
    add(conn, "Q2", "Battle at sea", classes=["Q901"])
    add(conn, "Q3", "Old kingdom", classes=["Q902"])
    add(conn, "Q4", "Somewhere", classes=["Q178561"], countries=["Q77"])
    add(conn, "Q5", "Manual city", classes=["Q900"])
    db.set_override(conn, "Q5", "primary_domain", "arts")
    conn.commit()


def fake():
    return FakeWikidata([], parents=PARENTS, country_continents={"Q77": ["Q18"]})


def run(conn, settings, exclusions, fk=None, **kw):
    return reclassify(conn, fk or fake(), settings, exclusions, **kw)


def event(conn, qid):
    return {e["qid"]: e for e in db.iter_events(conn)}[qid]


def test_exclusion_by_ancestor_with_keep(conn, settings, exclusions):
    seed(conn)
    run(conn, settings, exclusions)
    assert event(conn, "Q1")["excluded_reason"] == "excluded class Q515 (city) via subclass Q900"
    # kept: Q902 descends from the excluded Q6256 but also from the [[keep]] class Q3024240
    assert event(conn, "Q3")["excluded_reason"] is None
    assert event(conn, "Q2")["excluded_reason"] is None


def test_keep_wins_over_ancestor_exclusion_unit():
    excl = ExclusionList(classes={"Q6256": "country"}, keep={"Q3024240": "historical country"})
    anc = {"Q902": ["Q3024240", "Q6256"], "Q903": ["Q6256"]}.get
    assert excl.reason(["Q902"], "x", lambda q: anc(q, [])) is None
    assert excl.reason(["Q903"], "x", lambda q: anc(q, [])) is not None
    assert excl.reason(["Q903"], "x") is None  # without a hierarchy only direct classes match


def test_kind_and_domain_by_ancestor(conn, settings, exclusions):
    seed(conn)
    run(conn, settings, exclusions)
    ev = event(conn, "Q2")
    assert ev["primary_domain"] == "war" and ev["kind"] == "moment"
    assert event(conn, "Q3")["primary_domain"] == "politics"
    assert event(conn, "Q3")["kind"] == "period"


def test_region_from_country(conn, settings, exclusions):
    seed(conn)
    run(conn, settings, exclusions)
    assert event(conn, "Q4")["regions"] == ["South America"]


def test_region_from_country_looked_up_for_events_without_countries(conn, settings, exclusions):
    add(conn, "Q6", "Unknown place", classes=["Q178561"])  # countries never stored
    conn.commit()
    fk = FakeWikidata([item("Q6", "Unknown place", countries=["Q77"])], parents=PARENTS,
                      country_continents={"Q77": ["Q18"]})
    run(conn, settings, exclusions, fk)
    assert event(conn, "Q6")["regions"] == ["South America"]


def test_configured_country_region(conn, settings, exclusions):
    add(conn, "Q7", "In France", classes=["Q178561"], countries=["Q142"])
    conn.commit()
    run(conn, settings, exclusions)
    assert event(conn, "Q7")["regions"] == ["Europe"]


def test_manual_overrides_are_untouched(conn, settings, exclusions):
    seed(conn)
    before = event(conn, "Q5")
    result = run(conn, settings, exclusions)
    assert event(conn, "Q5") == before
    assert before["primary_domain"] == "arts" and before["excluded_reason"] is None
    assert result.skipped_overrides == 1
    run(conn, settings, exclusions)
    assert event(conn, "Q5") == before


def snapshot(conn):
    return (
        [tuple(r) for r in conn.execute("SELECT * FROM events ORDER BY qid")],
        [tuple(r) for r in conn.execute("SELECT * FROM class_parents")],
        [tuple(r) for r in conn.execute("SELECT * FROM country_continents")],
    )


def test_dry_run_writes_nothing(conn, settings, exclusions):
    seed(conn)
    before = snapshot(conn)
    result = run(conn, settings, exclusions, dry_run=True)
    assert result.changed > 0 and result.dry_run
    assert snapshot(conn) == before


def test_second_run_makes_no_requests(conn, settings, exclusions):
    seed(conn)
    first = fake()
    run(conn, settings, exclusions, first)
    assert first.calls > 0
    second = fake()
    result = run(conn, settings, exclusions, second)
    assert second.calls == 0 and result.requests == 0 and result.changed == 0


def test_hierarchy_ancestors_nearest_first(conn):
    h = ClassHierarchy(conn)
    h.ensure(fake(), ["Q900"])
    assert h.ancestors("Q900") == ["Q515", "Q486972"]
    assert ClassHierarchy(conn).parents["Q900"] == ["Q515"]  # cached in the database


def test_cli_reclassify(tmp_path, monkeypatch, capsys):
    path = tmp_path / "a.db"
    conn = db.connect(path)
    seed(conn)
    conn.close()
    monkeypatch.setattr(cli, "make_client", lambda settings: fake())
    assert cli.main(["--db", str(path), "reclassify", "--dry-run"]) == 0
    assert "would change" in capsys.readouterr().out
    assert cli.main(["--db", str(path), "reclassify"]) == 0
    assert db.connect(path).execute("SELECT excluded_reason FROM events WHERE qid='Q1'").fetchone()[0]


def test_config_lists_ancestor_exclusions():
    excl = ExclusionList.load(DEFAULT_CONFIG_DIR / "exclusions.toml")
    assert "Q6256" in excl.classes and "Q515" in excl.classes
    assert "Q3024240" in excl.keep


def test_sweep_derives_region_from_country(conn, settings, exclusions):
    from anthology import wikidata
    it = item("Q50", "Treaty of Somewhere", classes=["Q131569"], countries=["Q142"],
              dates={"P585": [("+1700-01-01T00:00:00Z", 9, True)]})
    wikidata.sweep(conn, FakeWikidata([it]), settings, exclusions, slices=[(1600, 1800)])
    assert event(conn, "Q50")["regions"] == ["Europe"]
    assert event(conn, "Q50")["countries"] == ["Q142"]


def test_keep_applies_to_the_whole_item():
    # The Ottoman Empire is typed both as a historical country (kept) and as a
    # sovereign state (excluded): one kept class keeps the item.
    excl = ExclusionList(classes={"Q6256": "country"}, keep={"Q3024240": "historical country"})
    anc = {"Q3624078": ["Q6256"], "Q3024240": []}.get
    assert excl.reason(["Q3624078", "Q3024240"], "Ottoman Empire", lambda q: anc(q, [])) is None
    assert excl.reason(["Q3624078"], "France", lambda q: anc(q, [])) is not None


def test_always_wins_over_keep():
    # "Events in a specific year" pages descend from creative work (kept), but
    # are listed with always = true.
    excl = ExclusionList(keep={"Q17537576": "creative work"},
                         always={"Q18340514": "events in a specific year or time period"})
    anc = {"Q18340514": ["Q17537576"], "Q7725634": ["Q17537576"]}.get
    assert excl.reason(["Q18340514"], "2018 in film", lambda q: anc(q, [])).startswith(
        "excluded class Q18340514")
    assert excl.reason(["Q7725634"], "Iliad", lambda q: anc(q, [])) is None


def test_title_pattern_wins_over_keep():
    import re
    excl = ExclusionList(keep={"Q17537576": "creative work"},
                         patterns=[(re.compile(r"^list of\b", re.I), "list articles")])
    assert excl.reason(["Q17537576"], "List of battles") is not None


def test_always_entries_load_separately(tmp_path):
    path = tmp_path / "exclusions.toml"
    path.write_text('[[class]]\nqid = "Q43229"\nlabel = "organization"\n\n'
                    '[[class]]\nqid = "Q577"\nlabel = "year"\nalways = true\n')
    excl = ExclusionList.load(path)
    assert excl.classes == {"Q43229": "organization"}
    assert excl.always == {"Q577": "year"}


def test_global_region_when_wikidata_places_it_nowhere(conn, settings, exclusions):
    add(conn, "Q60", "Some religion", classes=["Q178561"], lat=None, lon=None)             # no country, no coordinates
    add(conn, "Q61", "Some ruin", classes=["Q178561"], lat=10.0, lon=20.0)  # coordinates: a place
    fk = FakeWikidata([item("Q60", "Some religion"), item("Q61", "Some ruin")], parents=PARENTS)
    reclassify(conn, fk, settings, exclusions)
    assert event(conn, "Q60")["regions"] == ["Global"]
    assert event(conn, "Q61")["regions"] == []


def test_global_region_can_be_turned_off(conn, settings, exclusions):
    settings.global_region = ""
    add(conn, "Q62", "Some religion", classes=["Q178561"], lat=None, lon=None)
    reclassify(conn, FakeWikidata([item("Q62", "Some religion")], parents=PARENTS), settings, exclusions)
    assert event(conn, "Q62")["regions"] == []


def test_refresh_countries_places_a_global_event(conn, settings, exclusions):
    add(conn, "Q63", "Britpop", classes=["Q178561"], lat=None, lon=None)
    reclassify(conn, FakeWikidata([item("Q63", "Britpop")], parents=PARENTS), settings, exclusions)
    assert event(conn, "Q63")["regions"] == ["Global"]
    # A later lookup (for example through country of origin) finds a country.
    fk = FakeWikidata([item("Q63", "Britpop", countries=["Q145"])], parents=PARENTS)
    reclassify(conn, fk, settings, exclusions)  # without the flag, nothing is asked again
    assert event(conn, "Q63")["regions"] == ["Global"]
    reclassify(conn, fk, settings, exclusions, refresh_countries=True)
    assert event(conn, "Q63")["regions"] == ["Europe"]


def test_continent_found_directly_maps_to_region(conn, settings, exclusions):
    # The lookup returns a continent (P30, or the location's P30) as a "country".
    add(conn, "Q64", "Balkan Wars", classes=["Q178561"], lat=None, lon=None)
    fk = FakeWikidata([item("Q64", "Balkan Wars", countries=["Q46"])], parents=PARENTS)
    reclassify(conn, fk, settings, exclusions)
    assert event(conn, "Q64")["regions"] == ["Europe"]


def test_country_query_asks_origin_jurisdiction_and_location():
    from anthology.hierarchy import countries_query
    q = countries_query(["Q1"])
    for prop in ("wdt:P17", "wdt:P495", "wdt:P1001", "wdt:P276/wdt:P17", "wdt:P30", "wdt:P276/wdt:P30"):
        assert prop in q
