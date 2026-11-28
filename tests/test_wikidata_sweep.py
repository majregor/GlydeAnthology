import pytest

from anthology import db, wikidata
from anthology.httpclient import HttpClient, HttpError, NotFound
from tests.fake_wikidata import FakeWikidata, item

ITEMS = [
    item("Q160077", "Fall of Constantinople", classes=["Q178561"], continents=["Q46", "Q48"],
         part_of=["Q1"], coords=(41.01, 28.98),
         dates={"P585": [("+1453-05-29T00:00:00Z", 11, True)]}),
    item("Q8681", "printing press", classes=["Q11016"], continents=["Q46"],
         dates={"P575": [("+1440-01-01T00:00:00Z", 9, False)]}),
    item("Q12544", "Byzantine Empire", classes=["Q3024240"], continents=["Q46"],
         dates={"P571": [("+0395-01-17T00:00:00Z", 11, True)], "P576": [("+1453-05-29T00:00:00Z", 11, True)]}),
    item("Q7186", "Marie Curie", classes=["Q5"], dates={"P571": [("+1867-11-07T00:00:00Z", 11, False)]}),
    item("Q99", "Obscure item", classes=["Q11016"], sitelinks=3,
         dates={"P585": [("+1450-01-01T00:00:00Z", 9, False)]}),
    item("Q193", "Oldowan", classes=[], continents=["Q15"],
         dates={"P580": [("-3300000-01-01T00:00:00Z", 3, True)], "P582": [("-1700000-01-01T00:00:00Z", 3, True)]}),
    item("Q1001", "Disputed battle", classes=["Q178561"], continents=["Q48"],
         dates={"P585": [("+1205-01-01T00:00:00Z", 9, True), ("+1207-01-01T00:00:00Z", 9, False)]}),
]

SLICES = [(-4_000_000, -100_000), (300, 400), (1200, 1300), (1400, 1500), (1800, 1900)]


def events_by_qid(conn):
    return {e["qid"]: e for e in db.iter_events(conn)}


def test_sweep_includes_broadly_and_excludes_noise(conn, settings, exclusions):
    fake = FakeWikidata(ITEMS)
    result = wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    ev = events_by_qid(conn)

    assert set(ev) == {"Q160077", "Q8681", "Q12544", "Q193", "Q1001"}  # no person, no low-sitelink item
    assert result.slices_failed == 0

    constantinople = ev["Q160077"]
    assert constantinople["display_date"] == "29 May 1453"
    assert constantinople["kind"] == "moment"
    assert constantinople["primary_domain"] == "war"
    assert constantinople["regions"] == ["Europe", "Asia"]
    assert constantinople["parent_qid"] == "Q1"
    assert (constantinople["lat"], constantinople["lon"]) == (41.01, 28.98)
    assert constantinople["wikipedia_languages"] == 40

    press = ev["Q8681"]
    assert press["kind"] == "creation"  # dated by invention, not an event type
    assert press["primary_domain"] == "technology"

    empire = ev["Q12544"]
    assert empire["kind"] == "period"
    assert (empire["start_year"], empire["end_year"]) == (395, 1453)

    oldowan = ev["Q193"]
    assert oldowan["kind"] == "process"
    assert oldowan["start_year"] == -3_300_000
    assert oldowan["display_date"] == "c. 3.3 million years ago – c. 1.7 million years ago"
    assert oldowan["primary_domain"] == "prehistory"
    assert oldowan["regions"] == ["Africa"]

    report = db.run_report(conn, result.run_id)
    d1 = report["channels"]["D1"]
    assert d1["counts"]["new"] == 5
    assert d1["counts"]["rejected"] == 1
    assert d1["rejected"][0]["qid"] == "Q7186"


def test_conflicting_dates_keep_sourced_value_and_flag(conn, settings, exclusions):
    wikidata.sweep(conn, FakeWikidata(ITEMS), settings, exclusions, slices=[(1200, 1300)])
    e = events_by_qid(conn)["Q1001"]
    assert e["start_year"] == 1205
    assert e["date_conflict"] == 1


def test_rerun_does_not_duplicate(conn, settings, exclusions):
    fake = FakeWikidata(ITEMS)
    wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    second = wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES, resume=False)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 5
    counts = db.run_report(conn, second.run_id)["channels"]["D1"]["counts"]
    assert counts == {"new": 0, "changed": 0, "unchanged": 5, "rejected": 1}


def test_rerun_keeps_manual_edits(conn, settings, exclusions):
    fake = FakeWikidata(ITEMS)
    wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    db.set_override(conn, "Q8681", "primary_domain", "communication")
    db.set_override(conn, "Q8681", "title", "Printing press")
    fake.items["Q8681"]["sitelinks"] = 200  # source data changes
    wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES, resume=False)
    e = events_by_qid(conn)["Q8681"]
    assert e["primary_domain"] == "communication"
    assert e["title"] == "Printing press"
    assert e["sitelinks"] == 200


def test_failed_slice_is_split_then_recorded_and_run_continues(conn, settings, exclusions):
    settings.sweep.min_slice_years = 50
    fake = FakeWikidata(ITEMS, fail_slices={(1400, 1500), (1400, 1450)})
    result = wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    # 1400-1500 was split; 1400-1450 still failed and is too small to split again.
    assert (1450, 1500) in fake.slice_calls
    assert result.slices_failed == 1
    ev = events_by_qid(conn)
    assert "Q160077" in ev            # 1453, from the half that worked
    assert "Q8681" not in ev          # 1440, in the failed half
    assert "Q193" in ev and "Q12544" in ev  # other slices still ran
    report = db.run_report(conn, result.run_id)
    assert report["status"] == "finished_with_errors"
    assert [s["slice"] for s in report["failed_slices"]] == ["1400:1450"]


def test_failed_detail_batch_does_not_stop_run(conn, settings, exclusions):
    fake = FakeWikidata(ITEMS, fail_detail_for={"Q1001"})
    result = wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    ev = events_by_qid(conn)
    assert "Q1001" not in ev and "Q160077" in ev
    assert result.slices_failed == 1


def test_resume_skips_completed_slices(conn, settings, exclusions):
    fake = FakeWikidata(ITEMS, fail_slices={(1800, 1900)})
    settings.sweep.min_slice_years = 1000  # do not split
    first = wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    # Simulate a crash: the run never finished.
    conn.execute("UPDATE runs SET status = 'running', finished_at = NULL WHERE id = ?", (first.run_id,))
    fake.fail_slices.clear()
    fake.slice_calls.clear()
    second = wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    assert second.resumed and second.run_id == first.run_id
    assert fake.slice_calls == [(1800, 1900)]


def test_newly_excluded_events_are_flagged(conn, settings, exclusions):
    fake = FakeWikidata(ITEMS)
    wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES)
    exclusions.classes["Q11016"] = "technology (owner added)"
    wikidata.sweep(conn, fake, settings, exclusions, slices=SLICES, resume=False)
    assert events_by_qid(conn)["Q8681"]["excluded_reason"].startswith("excluded class Q11016")


def test_slice_query_uses_range_hint_and_bce_literals():
    q = wikidata.slice_query(-3_300_000, -43, 30)
    assert '"-3300000-01-01T00:00:00Z"^^xsd:dateTime' in q
    assert '"-0043-01-01T00:00:00Z"^^xsd:dateTime' in q
    assert q.count("hint:rangeSafe true") == len(wikidata.START_PROPS)
    assert "?sitelinks >= 30" in q


# --- HTTP client: retry with backoff, rate limit, User-Agent -----------------

class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, req, timeout):
        self.requests.append(req)
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def make_client(transport, sleeps):
    clock = iter(range(0, 10_000, 10))  # 10 s between calls: no throttling sleeps
    return HttpClient("Test/1.0 (test@example.org)", transport=transport, sleep=sleeps.append,
                      clock=lambda: next(clock), max_retries=3, backoff_base=2.0)


def test_retries_with_exponential_backoff():
    sleeps = []
    t = FakeTransport([(503, {}, b""), (504, {}, b""), (200, {}, b'{"ok": 1}')])
    assert make_client(t, sleeps).request_json("https://x") == {"ok": 1}
    assert sleeps == [2.0, 4.0]
    assert t.requests[0].get_header("User-agent") == "Test/1.0 (test@example.org)"


def test_honours_retry_after_and_gives_up():
    sleeps = []
    t = FakeTransport([(429, {"Retry-After": "30"}, b"")] + [(500, {}, b"")] * 3)
    with pytest.raises(HttpError):
        make_client(t, sleeps).request_json("https://x")
    assert sleeps == [30.0, 4.0, 8.0]


def test_truncated_body_and_network_errors_are_retried():
    sleeps = []
    t = FakeTransport([OSError("reset"), (200, {}, b'{"trunc'), (200, {}, b"[]")])
    assert make_client(t, sleeps).request_json("https://x") == []


def test_not_found_and_client_errors_are_not_retried():
    sleeps = []
    with pytest.raises(NotFound):
        make_client(FakeTransport([(404, {}, b"")]), sleeps).request_json("https://x")
    with pytest.raises(HttpError):
        make_client(FakeTransport([(400, {}, b"bad query")]), sleeps).request_json("https://x")
    assert sleeps == []


def test_rate_limit_spaces_requests():
    sleeps = []
    times = iter([0.0, 0.25, 0.25])
    t = FakeTransport([(200, {}, b"1"), (200, {}, b"2")])
    c = HttpClient("Test/1.0", transport=t, sleep=sleeps.append, clock=lambda: next(times), min_interval=1.0)
    c.request_json("https://x")
    c.request_json("https://x")
    assert sleeps == [0.75]


def test_user_agent_required():
    with pytest.raises(ValueError):
        HttpClient("")
