import json
import logging
import shutil

import pytest

from anthology import captions, cli, db, export
from anthology.claude import ClaudeClient
from anthology.config import DEFAULT_CONFIG_DIR
from anthology.media.rules import media_caption
from anthology.wikipedia import cap_text
from tests.fake_captions import ARTICLE, FakeClaude, FakeWikimedia, answer, words
from tests.test_db import record

QID = "Q160077"
KEY = "sk-ant-test-0123456789"


def add_event(conn, qid=QID, tier=1, status="auto_approved", **kw):
    db.upsert_event(conn, record(qid=qid, **kw), channel="D1", source="s")
    conn.execute("UPDATE events SET tier = ?, status = ? WHERE qid = ?", (tier, status, qid))
    conn.commit()


def run(conn, settings, claude=None, wiki=None, **kw):
    claude = claude or FakeClaude()
    cfg = settings.captions
    client = ClaudeClient(KEY, claude.http(), cfg.model, cfg.max_tokens)
    return captions.run_captions(conn, wiki or FakeWikimedia(), client, cfg, **kw)


def test_a_valid_answer_is_stored_as_a_draft_with_its_sources(conn, settings):
    add_event(conn)
    claude = FakeClaude()
    r = run(conn, settings, claude)
    assert (r.drafted, r.flagged, r.failed) == (1, 0, 0)
    t = db.text_for(conn, QID)
    assert (t["status"], t["edited_by"], t["needs_check"], t["contested"]) == ("draft", "pipeline", None, 0)
    assert captions.word_count(t["summary"]) < 40 and 120 <= captions.word_count(t["caption"]) <= 250
    revision_url = "https://en.wikipedia.org/w/index.php?title=Fall_of_Constantinople&oldid=111"
    assert [s["url"] for s in t["sources"]] == [revision_url, f"https://www.wikidata.org/wiki/{QID}"]
    assert t["sources"][0]["revision"] == 111
    assert '"Fall of Constantinople"' in t["credit"] and revision_url in t["credit"] and "CC BY-SA" in t["credit"]
    assert (t["model"], t["prompt_version"]) == (settings.captions.model, captions.PROMPT_VERSION)
    assert (t["input_tokens"], t["output_tokens"]) == (1000, 200)
    assert t["created_at"] and t["updated_at"]
    sent = claude.requests[0]
    assert sent["model"] == settings.captions.model and sent["max_tokens"] == settings.captions.max_tokens
    prompt = sent["messages"][0]["content"]
    assert "date: 29 May 1453" in prompt and "80,000" in prompt and "References" not in prompt
    assert claude.headers[0]["x-api-key"] == KEY and claude.headers[0]["anthropic-version"]
    assert KEY not in json.dumps(sent)


@pytest.mark.parametrize("bad, problem", [
    (answer(caption=words(251)), "caption has 251 words"),
    (answer(caption=words(119)), "caption has 119 words"),
    (answer(summary=words(40)), "summary has 40 words"),
    (answer(summary="One. Two. Three."), "summary has 3 sentences"),
    (answer(summary="It fell in 1454."), "not in the sources: 1454"),
    (answer(caption=words(130) + " Some ninety thousand attacked."), "not in the sources: ninety thousand"),
    ("Sorry, I cannot.", "not a JSON object"),
])
def test_a_failing_answer_is_retried_once_then_flagged(conn, settings, bad, problem):
    add_event(conn)
    claude = FakeClaude(bad)
    r = run(conn, settings, claude)
    assert len(claude.requests) == 2 and (r.drafted, r.flagged) == (1, 1)
    assert problem in claude.requests[1]["messages"][-1]["content"]
    t = db.text_for(conn, QID)
    assert problem in t["needs_check"] and t["status"] == "draft"
    assert (t["input_tokens"], db.token_totals(conn)["calls"]) == (2000, 2)


def test_a_good_retry_is_stored_without_a_flag(conn, settings):
    add_event(conn)
    run(conn, settings, FakeClaude(answer(summary="It fell in 1454."), answer(contested=True)))
    t = db.text_for(conn, QID)
    assert t["needs_check"] is None and t["contested"] == 1


@pytest.mark.parametrize("draft, source", [
    ("80,000 men and 7,000 defenders", "80,000 men against 7,000"),
    ("eighty thousand men", "80,000 men"),
    ("3.3 million years ago", "3,300,000 years ago"),
    ("the fifteenth century", "in the 15th century"),
    ("the twenty-first century", "the 21st century"),
    ("from 1914 to 1918", "the war of 1914–18"),
    ("one of the great sieges", "a great siege"),
    ("one hundred and fifty ships", "150 ships"),
])
def test_numbers_written_differently_still_match(draft, source):
    assert set(captions.numbers_in(draft)) <= set(captions.numbers_in(source))


@pytest.mark.parametrize("draft, source", [
    ("6 thousand", "6 million"),
    ("the 16th century", "in 1453"),
    ("twelve ships", "many ships"),
])
def test_numbers_not_in_the_source_are_found(draft, source):
    assert not set(captions.numbers_in(draft)) <= set(captions.numbers_in(source))


def test_events_without_an_article_are_skipped_and_reported(conn, settings):
    add_event(conn, qid="Q1", enwiki_title=None)
    add_event(conn, qid="Q2", enwiki_title="Gone")
    claude = FakeClaude()
    r = run(conn, settings, claude)
    assert (r.skipped, r.drafted, r.failed) == (2, 0, 0) and claude.requests == []
    report = captions.captions_report(conn)
    assert [s["qid"] for s in report["skipped"]] == ["Q1", "Q2"]
    assert "Skipped for lack of an article: 2" in captions.render_report(report)


def test_second_run_drafts_nothing_and_owner_text_survives_redo(conn, settings):
    add_event(conn, qid="Q1")
    add_event(conn, qid="Q2")
    add_event(conn, qid="Q3")
    run(conn, settings)
    claude = FakeClaude()
    assert run(conn, settings, claude).processed == 0 and claude.requests == []

    db.edit_text(conn, "Q1", summary="My words.")
    db.edit_text(conn, "Q2", approve=True)
    conn.execute("UPDATE texts SET prompt_version = 0")
    conn.commit()
    for options in ({"refresh": True}, {"redo": ["Q1", "Q2"]}, {"old_prompt": True}):
        run(conn, settings, FakeClaude(answer(summary="Redone.")), **options)
    assert db.text_for(conn, "Q1")["summary"] == "My words."
    assert (db.text_for(conn, "Q1")["edited_by"], db.text_for(conn, "Q2")["status"]) == ("owner", "approved")
    assert db.text_for(conn, "Q2")["summary"] != "Redone."
    assert db.text_for(conn, "Q3")["summary"] == "Redone."
    # The database itself refuses a late write over the owner's text.
    assert db.store_text(conn, "Q1", summary="x", caption="x", contested=False, sources=[], credit="",
                         needs_check=None, model="m", prompt_version=1, input_tokens=0, output_tokens=0) is False


def test_older_prompt_drafts_are_redone_only_on_request(conn, settings, monkeypatch):
    add_event(conn)
    run(conn, settings)
    monkeypatch.setattr(captions, "PROMPT_VERSION", captions.PROMPT_VERSION + 1)
    assert run(conn, settings).processed == 0
    assert run(conn, settings, old_prompt=True).drafted == 1
    assert db.text_for(conn, QID)["prompt_version"] == captions.PROMPT_VERSION
    assert run(conn, settings, old_prompt=True).processed == 0


def test_one_failed_call_is_recorded_and_the_run_carries_on(conn, settings, caplog):
    add_event(conn, qid="Q1")
    add_event(conn, qid="Q2")
    caplog.set_level(logging.DEBUG)
    messages = []
    r = run(conn, settings, FakeClaude(400, answer()), progress=messages.append)
    assert (r.failed, r.drafted) == (1, 1)
    failed = captions.captions_report(conn)["failed"]
    assert [f["qid"] for f in failed] == ["Q1"] and "[redacted]" in failed[0]["reason"]
    assert KEY not in "\n".join([*messages, caplog.text, *conn.iterdump()])
    assert run(conn, settings).drafted == 1  # tried again next time


@pytest.mark.parametrize("status", [429, 529])
def test_rate_limit_and_overload_are_retried_with_backoff(conn, settings, status):
    add_event(conn)
    claude, sleeps = FakeClaude(status, status, answer()), []
    client = ClaudeClient(KEY, claude.http(sleep=sleeps.append), "m", 100)
    r = captions.run_captions(conn, FakeWikimedia(), client, settings.captions)
    assert r.drafted == 1 and sleeps == [1, 2]


def test_a_stopped_run_resumes(conn, settings):
    for qid in ("Q1", "Q2", "Q3"):
        add_event(conn, qid=qid)
    assert run(conn, settings, limit=2).drafted == 2
    assert run(conn, settings).drafted == 1


def test_eligibility_follows_tiers_and_statuses(conn, settings):
    add_event(conn, qid="Q1", tier=2, status="needs_review")
    add_event(conn, qid="Q2", tier=3)
    add_event(conn, qid="Q3", status="rejected")
    assert run(conn, settings).drafted == 1
    assert run(conn, settings, tiers=[3]).drafted == 1
    assert db.text_for(conn, "Q3") is None


def test_dry_run_calls_no_claude_api_and_estimates_tokens(conn, settings):
    add_event(conn)
    before = list(conn.iterdump())
    r = captions.run_captions(conn, FakeWikimedia(), None, settings.captions, dry_run=True)
    assert r.drafted == 1 and r.input_tokens > len(ARTICLE.split()) and r.output_tokens > 0
    assert list(conn.iterdump()) == before


def test_learn_more_lists_hold_two_to_five_links_with_kinds(conn, settings):
    add_event(conn)
    urls = [
        "https://example.com/blog", "https://web.archive.org/web/1/x", "ftp://museum.org/a", "http://[",
        "https://www.britannica.com/event/x", "https://www.britishmuseum.org/x",
        "https://www.nationalarchives.gov.uk/x", "https://history.ox.ac.uk/x",
    ]
    run(conn, settings, wiki=FakeWikimedia(described={QID: urls}))
    links = db.links_for(conn, QID)
    assert len(links) == 5
    assert {link["url"] for link in links[2:]} == set(urls[5:])  # museum, archive, university first
    kinds = {link["url"]: link["kind"] for link in links}
    assert [kinds[u] for u in urls[5:]] == ["museum", "archive", "primary source"]
    assert [link["kind"] for link in links[:2]] == ["encyclopedia", "encyclopedia"]
    assert len(captions.learn_more({"qid": QID, "enwiki_title": "X"}, [], settings.captions)) == 2


def selected_media(conn, **kw):
    row = dict(qid=QID, source="commons", file="File:Siege.jpg", status="selected", type="painting",
               thumbnail_path="t.jpg", medium_path="m.jpg", full_path="f.jpg",
               depiction_label="painted 1499, 46 years after the event", attribution='"Siege" by A, PD')
    row.update(kw)
    media_id = db.upsert_media(conn, row)
    conn.commit()
    return media_id


def test_media_captions_combine_description_label_and_attribution(conn, settings):
    add_event(conn)
    selected_media(conn)  # stored before descriptions were kept
    run(conn, settings, wiki=FakeWikimedia(descriptions={"File:Siege.jpg": "<b>The siege</b> of the city."}))
    expected = 'The siege of the city — painted 1499, 46 years after the event — "Siege" by A, PD'
    assert db.media_for(conn, QID)[0]["caption"] == expected
    long = media_caption("word " * 100, None, "by A")
    assert len(long) < 170 and long.endswith("… — by A") and "\n" not in long


def test_export_gains_text_links_and_media_captions(conn, settings, tmp_path):
    add_event(conn)
    add_event(conn, qid="Q2", enwiki_title=None)
    media_id = selected_media(conn)
    wiki = FakeWikimedia(described={QID: ["https://www.britishmuseum.org/x"]})
    run(conn, settings, wiki=wiki)
    db.set_media_caption(conn, media_id, "Mine")
    run(conn, settings, FakeClaude(answer(contested=True)), wiki, redo=[QID])
    export.export_app(conn, tmp_path / "out", media_dir=tmp_path / "media")
    events = {e["id"]: e for e in json.loads((tmp_path / "out/eras/medieval.json").read_text())["events"]}
    ev = events[QID]
    assert ev["summary"] and ev["caption"] and ev["credit"]
    assert (ev["text_status"], ev["contested"], ev["status"]) == ("draft", True, "auto_approved")
    assert len(ev["sources"]) == 2
    assert [link["title"] for link in ev["links"]] == ["Wikipedia", "Wikidata", "britishmuseum.org"]
    assert ev["media"][0]["caption"] == "Mine"
    assert events["Q2"]["summary"] is None and events["Q2"]["sources"] == []
    export.export_backup(conn, tmp_path / "b.json")
    tables = json.loads((tmp_path / "b.json").read_text())["tables"]
    assert tables["texts"] and tables["links"] and tables["text_calls"] and tables["text_events"]


def test_article_text_is_capped():
    assert cap_text(ARTICLE, 100).endswith("1453.") and len(cap_text(ARTICLE, 100)) <= 100


def test_cli_needs_a_key_before_any_work_and_never_prints_it(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config"
    shutil.copytree(DEFAULT_CONFIG_DIR, cfg)
    settings_file = cfg / "settings.toml"  # this test is about the API backend
    settings_file.write_text(settings_file.read_text().replace('backend = "claude-code"', 'backend = "api"'))
    args = ["--config", str(cfg), "--db", str(tmp_path / "a.db")]
    wiki, claude = FakeWikimedia(), FakeClaude()
    monkeypatch.setattr(cli, "make_client", lambda settings: wiki)
    monkeypatch.setattr(cli, "make_claude_http", lambda settings: claude.http())

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert cli.main([*args, "captions"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "a.db").exists() and wiki.calls == []

    conn = db.connect(tmp_path / "a.db")
    add_event(conn)
    conn.close()
    assert cli.main([*args, "captions", "--dry-run"]) == 0
    assert "expected tokens" in capsys.readouterr().out and claude.requests == []

    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    assert cli.main([*args, "captions"]) == 0
    assert cli.main([*args, "captions-report"]) == 0
    out = "".join(capsys.readouterr())
    assert "Events with a draft: 1" in out and "1,000 input, 200 output" in out
    assert KEY not in out and KEY.encode() not in (tmp_path / "a.db").read_bytes()


def test_an_older_database_gains_the_media_columns(tmp_path):
    path = tmp_path / "old.db"
    conn = db.connect(path)
    for column in ("description", "caption", "caption_edited_by"):
        conn.execute(f"ALTER TABLE media DROP COLUMN {column}")
    conn.commit()
    conn.close()
    columns = {r["name"] for r in db.connect(path).execute("PRAGMA table_info(media)")}
    assert {"description", "caption", "caption_edited_by"} <= columns
