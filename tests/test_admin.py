import dataclasses
import http.client
import json
import re
import threading
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from anthology import admin, captions, cli, db, scoring
from anthology.claude import ClaudeClient
from anthology.media import pipeline, rules as media_rules
from anthology.config import DEFAULT_CONFIG_DIR
from anthology.reclassify import reclassify
from tests.fake_captions import FakeClaude, FakeWikimedia
from tests.fake_wikidata import FakeWikidata
from tests.test_media import LEAD, add_event, full_fake, items, run as run_media

SCRIPT_TITLE = "<script>alert(1)</script>"
CAPTION = " ".join(["word"] * 150) + "."


def add_text(conn, qid, *, contested=False, needs_check=None):
    db.store_text(conn, qid, summary="A summary.", caption=CAPTION, contested=contested,
                  sources=[{"title": "Article", "url": "https://example.org/a"}], credit="Credit line, CC BY-SA",
                  needs_check=needs_check, model="m", prompt_version=1, input_tokens=1, output_tokens=1)


class Screen:
    """A running server, its database and a client that does not follow redirects."""

    def __init__(self, server, conn, settings, media_dir, rules):
        self.server, self.conn, self.settings, self.media_dir, self.rules = server, conn, settings, media_dir, rules
        self.port = server.server_address[1]
        self.token = server.admin.token

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, dict(response.getheaders()), data

    def get(self, path):
        status, _headers, data = self.request("GET", path)
        assert status == 200, data
        return data.decode()

    def post(self, path, fields, *, token=True, origin=True):
        pairs = list(fields.items()) if isinstance(fields, dict) else list(fields)
        if token:
            pairs.append(("token", self.token))
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}" if origin is True else origin
        return self.request("POST", path, urlencode(pairs), headers)

    def change(self, path, fields):
        """A change that succeeds; returns where the browser is sent."""
        status, headers, data = self.post(path, fields)
        assert status == 303, data
        return headers["Location"]

    def listed(self, **filters):
        page = self.get("/events?" + urlencode(filters))
        return re.findall(r'name="qid" value="(Q\d+)"', page)

    def event(self, qid):
        return {e["qid"]: e for e in db.iter_events(self.conn)}[qid]

    def score(self):
        scoring.score_all(self.conn, self.settings.scoring)
        self.conn.commit()


@pytest.fixture
def screen(tmp_path, settings):
    settings = dataclasses.replace(settings, report_dir=tmp_path / "reports")
    media_dir = tmp_path / "media"
    database = tmp_path / "admin.db"
    conn = db.connect(database)
    rules = media_rules.MediaRules.load(DEFAULT_CONFIG_DIR / "media.toml")

    add_event(conn, classes=["Q178561"], primary_domain="war", regions=["Europe"])  # Q100, with media
    run_media(conn, full_fake(), settings, rules, media_dir)
    add_event(conn, qid="Q200", tier=1, title="Fall of Constantinople", start_year=1453,
              enwiki_title="Fall of Constantinople", classes=["Q178561"], primary_domain="war")
    add_event(conn, qid="Q300", tier=2, title=SCRIPT_TITLE, status="needs_review", start_year=-500,
              enwiki_title=None)
    add_event(conn, qid="Q400", tier=3, title="Small thing", status="needs_review", regions=[], enwiki_title=None)
    for rank, qid in enumerate(("Q100", "Q200", "Q300", "Q400")):
        conn.execute("UPDATE events SET rank_score = ? WHERE qid = ?", (1 - rank / 10, qid))
    add_text(conn, "Q100")
    add_text(conn, "Q200", contested=True, needs_check="summary has 40 words")
    add_text(conn, "Q300")
    for title in ("Nameless battle", "Odd <b>title</b>"):
        db.queue_unresolved(conn, channel="D2", source="timeline: Timeline of history", title=title,
                            reason="no Wikidata item")
    settings.report_dir.mkdir()
    (settings.report_dir / "coverage.json").write_text(json.dumps({"generated_at": "2026-01-01", "targets": [
        {"id": "region_share:Africa", "description": "Africa has 8% of events", "actual": 0.0, "met": False},
        {"id": "media", "description": "Events have media", "actual": 1.0, "met": True},
    ]}))
    conn.commit()

    server = admin.make_server(settings, database, media_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield Screen(server, conn, settings, media_dir, rules)
    server.shutdown()
    server.server_close()
    conn.close()


def test_binds_to_this_computer_by_default(screen):
    assert screen.server.server_address[0] == "127.0.0.1"
    assert screen.server.address == f"http://127.0.0.1:{screen.port}"


def test_the_command_prints_the_address_and_warns_off_this_computer(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(admin.AdminServer, "serve_forever", lambda self: None)
    argv = ["--db", str(tmp_path / "x.db"), "--media-dir", str(tmp_path / "m"), "admin", "--port", "0"]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "http://127.0.0.1:" in out and "WARNING" not in out
    assert cli.main([*argv, "--host", "0.0.0.0"]) == 0
    assert "no password" in capsys.readouterr().out


def test_dashboard_counts_match_and_link_to_their_lists(screen):
    page = screen.get("/")
    rows = dict(re.findall(r'<tr><th>([^<]+)</th><td><a href="([^"]+)">\d+</a>', page))
    counts = {k: int(v) for k, v in re.findall(r'<tr><th>([^<]+)</th><td><a href="[^"]+">(\d+)</a>', page)}
    waiting = sum(m["status"] == "selected" for m in items(screen.conn).values())
    assert counts == {
        "Drafts that need a check": 1, "Contested drafts": 1, "Events with no selected media": 3,
        "Media waiting for a decision": waiting, "Open review-queue titles": 2,
        "candidate": 0, "auto_approved": 2, "needs_review": 2, "approved": 0, "rejected": 0,
        "Tier 1": 2, "Tier 2": 1, "Tier 3": 1, "No tier": 0, "Draft": 3, "Approved": 0, "No text": 1,
    }
    for label, href in rows.items():
        href = unescape(href)
        if href.startswith("/events"):
            assert len(screen.listed(**dict((k, v[0]) for k, v in parse_qs(urlsplit(href).query).items()))) \
                == counts[label], label
    assert waiting and screen.get("/media-waiting").count('class="item"') == waiting
    assert "Africa has 8% of events" in page and "Events have media" not in page
    assert "region=Africa" in page


def test_filters_and_search(screen):
    assert screen.listed() == ["Q100", "Q200", "Q300", "Q400"]  # by rank
    assert screen.listed(tier="1") == ["Q100", "Q200"]
    assert screen.listed(status="needs_review") == ["Q300", "Q400"]
    assert screen.listed(check="1") == ["Q200"]
    assert screen.listed(contested="1") == ["Q200"]
    assert screen.listed(nomedia="1") == ["Q200", "Q300", "Q400"]
    assert screen.listed(noregion="1") == ["Q400"]
    assert screen.listed(caption="none") == ["Q400"]
    assert screen.listed(q="constantin") == ["Q200"]
    assert screen.listed(q="q300") == ["Q300"]
    assert screen.listed(q="%") == []
    assert screen.listed(era="ancient") == ["Q300"]
    assert screen.listed(domain="war", region="Europe", kind="moment", tier="1") == ["Q100", "Q200"]
    page = screen.get("/events?tier=1&check=1&q=Fall")
    assert '<option value="1" selected>' in page and 'name="check" value="1" checked' in page
    assert 'value="Fall"' in page and "back=tier%3D1%26check%3D1%26q%3DFall" in page
    assert re.search(r'<img class="thumb"[^>]+src="/media/Q100/', screen.get("/events"))


def test_filter_values_are_bound_not_written_into_the_sql(screen):
    hostile = "x' OR 1=1 --"
    for name in ("tier", "status", "era", "domain", "region", "kind", "caption", "q"):
        assert db.count_events(screen.conn, {name: hostile}) == 0, name
        assert db.list_events(screen.conn, {name: hostile}) == [], name
    assert db.neighbor_event(screen.conn, {}, hostile) is None
    assert db.neighbor_event(screen.conn, {}, "Q100", sort=hostile) == "Q200"
    assert db.count_events(screen.conn, {}) == 4


def test_lists_are_paginated(screen, monkeypatch):
    monkeypatch.setattr(admin, "PAGE_SIZE", 3)
    assert screen.listed() == ["Q100", "Q200", "Q300"]
    assert screen.listed(page="2") == ["Q400"]


def test_text_from_others_is_escaped(screen):
    for path in ("/events", "/event/Q300", "/queue"):
        page = screen.get(path)
        assert SCRIPT_TITLE not in page and "<b>title</b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in screen.get("/event/Q300")
    _status, headers, _data = screen.request("GET", "/event/Q300")
    assert "script-src 'sha256-" in headers["Content-Security-Policy"]


def test_domain_and_region_overrides_survive_later_runs_and_can_be_cleared(screen, settings, exclusions):
    fields = {"was_primary_domain": "war", "primary_domain": "arts",
              "was_regions": '["Europe"]', "regions": "Asia", "was_title": "Fall of Constantinople",
              "title": "Fall of Constantinople"}
    location = screen.change("/event/Q200/facts", fields)
    assert location.endswith("#facts") and "Saved" in screen.get(location.split("#")[0])
    assert set(db.get_overrides(screen.conn, "Q200")) == {"primary_domain", "regions"}
    reclassify(screen.conn, FakeWikidata([], parents={}), settings, exclusions)
    screen.score()
    e = screen.event("Q200")
    assert (e["primary_domain"], e["regions"]) == ("arts", ["Asia"])
    assert "overridden" in screen.get("/event/Q200")

    screen.change("/event/Q200/clear", {"field": "primary_domain"})
    screen.change("/event/Q200/clear", {"field": "regions"})
    assert db.get_overrides(screen.conn, "Q200") == {}
    reclassify(screen.conn, FakeWikidata([], parents={}), settings, exclusions)
    screen.conn.commit()
    assert screen.event("Q200")["primary_domain"] == "war"


def test_an_invalid_value_changes_nothing(screen):
    status, _headers, _data = screen.post("/event/Q200/facts", {
        "was_title": "Fall of Constantinople", "title": "New", "was_start_month": "7", "start_month": "13"})
    assert status == 400 and db.get_overrides(screen.conn, "Q200") == {}


def test_approving_an_event_survives_scoring(screen):
    screen.change("/event/Q300/status", {"status": "approved"})
    screen.score()
    assert screen.event("Q300")["status"] == "approved"


def test_edited_text_is_the_owners_and_is_not_redrafted(screen, settings):
    screen.change("/event/Q200/text", {"do": "save", "summary": "My summary.", "caption": "My\r\ncaption."})
    text = db.text_for(screen.conn, "Q200")
    assert (text["caption"], text["edited_by"], text["status"], text["contested"]) == (
        "My\ncaption.", "owner", "draft", 0)
    assert text["needs_check"] == "summary has 40 words"
    cfg = settings.captions
    claude = FakeClaude()
    client = ClaudeClient("key", claude.http(), cfg.model, cfg.max_tokens)
    captions.run_captions(screen.conn, FakeWikimedia(), client, cfg, refresh=True)
    assert db.text_for(screen.conn, "Q200")["caption"] == "My\ncaption."

    screen.change("/event/Q200/text", {"do": "approve", "summary": "My summary.", "caption": "My\ncaption."})
    text = db.text_for(screen.conn, "Q200")
    assert (text["status"], text["needs_check"]) == ("approved", None)


def test_media_decisions_and_captions_survive_a_media_refresh(screen, settings):
    before = items(screen.conn)
    chosen = before[LEAD]
    other = next(m for m in before.values() if m["status"] != "selected")
    kept = next(m for m in before.values() if m["status"] == "selected" and m["file"] != LEAD)
    assert chosen["status"] == "selected"
    screen.change("/event/Q100/media", {"id": chosen["id"], "decision": "rejected"})
    location = screen.change("/event/Q100/media", {"id": other["id"], "decision": "approved"})
    assert location.endswith(f"#media-{other['id']}")
    screen.change("/event/Q100/media-caption", {"id": kept["id"], "caption": "My own words"})
    run_media(screen.conn, full_fake(), settings, screen.rules, screen.media_dir, refresh=True)

    after = items(screen.conn)
    assert after[LEAD]["status"] == "rejected"
    assert after[other["file"]]["status"] == "selected" and after[other["file"]]["full_path"]
    assert after[kept["file"]]["caption"] == "My own words"
    decisions = {k[1]: v for k, v in db.media_decisions(screen.conn, "Q100").items()}
    assert decisions == {LEAD: "rejected", other["file"]: "approved"}
    page = screen.get("/event/Q100")
    assert "My own words" in page and "<details><summary>" in page


def test_media_of_another_event_cannot_be_changed_through_this_one(screen):
    item = items(screen.conn)[LEAD]
    status, _headers, _data = screen.post("/event/Q200/media", {"id": item["id"], "decision": "rejected"})
    assert status == 400 and items(screen.conn)[LEAD]["status"] == "selected"


def test_approve_and_next_follows_the_filtered_list(screen):
    back = "tier=1"
    page = screen.get(f"/event/Q100?back={back}")
    assert 'id="next" href="/event/Q200?back=tier%3D1"' in page and 'id="previous"' not in page
    location = screen.change("/event/Q100/text", {"do": "approve_next", "back": back})
    assert location.startswith("/event/Q200?back=tier%3D1&")
    assert screen.event("Q100")["status"] == "approved"
    assert db.text_for(screen.conn, "Q100")["status"] == "approved"

    # The approved event leaves this filtered list; the place in it is still found.
    location = screen.change("/event/Q300/text", {"do": "approve_next", "back": "status=needs_review"})
    assert location.startswith("/event/Q400?back=status%3Dneeds_review&")
    assert 'href="/event/Q400?back=' not in screen.get("/event/Q300?back=status%3Dapproved")


def test_bulk_approve_changes_exactly_the_chosen_events_after_confirmation(screen):
    chosen = [("qid", "Q200"), ("qid", "Q400"), ("back", "")]
    status, _headers, data = screen.post("/bulk", chosen)
    assert status == 200 and "<strong>2 events</strong>" in data.decode() and "<strong>1 texts</strong>" in data.decode()
    assert screen.event("Q200")["status"] == "auto_approved"

    screen.change("/bulk", [*chosen, ("confirm", "yes")])
    assert {q: screen.event(q)["status"] for q in ("Q100", "Q200", "Q300", "Q400")} == {
        "Q100": "auto_approved", "Q200": "approved", "Q300": "needs_review", "Q400": "approved"}
    assert [db.text_for(screen.conn, q)["status"] for q in ("Q100", "Q200", "Q300")] == ["draft", "approved", "draft"]


def test_review_queue_titles_can_be_resolved_and_dismissed_for_good(screen):
    page = screen.get("/queue")
    assert "Nameless battle" in page and "https://en.wikipedia.org/wiki/" in page
    entry = {"channel": "D2", "source": "timeline: Timeline of history"}
    screen.change("/queue", {**entry, "title": "Nameless battle", "status": "resolved"})
    screen.change("/queue", {**entry, "title": "Odd <b>title</b>", "status": "dismissed"})
    assert db.review_queue(screen.conn) == []
    assert [r["title"] for r in db.review_queue(screen.conn, "dismissed")] == ["Odd <b>title</b>"]
    for title in ("Nameless battle", "Odd <b>title</b>"):  # a later run meets them again
        db.queue_unresolved(screen.conn, title=title, reason="no Wikidata item", **entry)
    assert db.review_queue(screen.conn) == []


@pytest.mark.parametrize("options", [
    {"token": False}, {"origin": "http://evil.example"}, {"origin": "null"}, {"origin": False},
])
def test_a_post_without_the_token_or_from_elsewhere_is_refused(screen, options):
    status, _headers, _data = screen.post("/event/Q300/status", {"status": "approved"}, **options)
    assert status == 403
    assert screen.event("Q300")["status"] == "needs_review" and db.get_overrides(screen.conn, "Q300") == {}


def test_another_host_name_is_refused(screen):
    status, _headers, data = screen.request("GET", "/", headers={"Host": f"evil.example:{screen.port}"})
    assert status == 403 and screen.token.encode() not in data


def test_only_files_inside_the_media_folder_are_served(screen):
    path = items(screen.conn)[LEAD]["thumbnail_path"]
    status, headers, data = screen.request("GET", f"/media/{path}")
    assert status == 200 and headers["Content-Type"] == "image/jpeg" and data[:2] == b"\xff\xd8"
    (screen.media_dir.parent / "secret.txt").write_text("secret")
    (screen.media_dir / "link").symlink_to(screen.media_dir.parent / "secret.txt")
    for bad in ("/media/../secret.txt", "/media/%2e%2e/secret.txt", "/media/..%2fsecret.txt",
                f"/media/{screen.media_dir.parent}/secret.txt", "/media/link", "/media/%00"):
        status, _headers, data = screen.request("GET", bad)
        assert status in (403, 404) and b"secret" != data, bad
