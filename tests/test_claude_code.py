"""The Claude Code backend for captions, with a fake `claude` command."""

import json
import subprocess

import pytest

from anthology import captions, cli, db
from anthology.claude_code import ClaudeCodeClient, ClaudeCodeError, UsageLimitReached, render
from tests.fake_captions import FakeWikimedia, answer
from tests.test_captions import add_event


def ok(text, inp=1200, out=300):
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text,
                       "usage": {"input_tokens": inp, "cache_read_input_tokens": 100, "output_tokens": out}})


class FakeRunner:
    """Answers `claude -p` calls in order: a JSON string, or (returncode, stdout, stderr)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, args, *, input, capture_output, text, timeout, env, cwd):
        self.calls.append({"args": args, "input": input, "env": env, "cwd": cwd})
        a = self.answers.pop(0) if self.answers else ok(answer())
        code, out, err = (0, a, "") if isinstance(a, str) else a
        return subprocess.CompletedProcess(args, code, out, err)


def client(runner):
    return ClaudeCodeClient("haiku", runner=runner, sleep=lambda s: None, min_interval=0)


def test_a_call_uses_the_subscription_not_the_api(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok")
    runner = FakeRunner(ok("hello"))
    reply = client(runner).message("system words", [{"role": "user", "content": "the prompt"}])
    call = runner.calls[0]
    assert "ANTHROPIC_API_KEY" not in call["env"] and "ANTHROPIC_AUTH_TOKEN" not in call["env"]
    assert call["args"][:4] == ["claude", "-p", "--output-format", "json"]
    assert call["args"][call["args"].index("--model") + 1] == "haiku"
    assert call["args"][call["args"].index("--system-prompt") + 1] == "system words"
    assert call["input"] == "the prompt"
    assert "anthology-claude-" in call["cwd"]  # a neutral folder, not the project
    assert (reply.text, reply.input_tokens, reply.output_tokens) == ("hello", 1300, 300)


def test_a_retry_conversation_becomes_one_prompt():
    text = render([{"role": "user", "content": "Write it."},
                   {"role": "assistant", "content": "{bad}"},
                   {"role": "user", "content": "That failed a check."}])
    assert text == "Write it.\n\nYour previous answer was:\n{bad}\n\nThat failed a check."


@pytest.mark.parametrize("reply", [
    json.dumps({"type": "result", "subtype": "success", "is_error": True,
                "result": "Claude AI usage limit reached|1765220400"}),
    (1, "", "5-hour limit reached ∙ resets 3pm"),
])
def test_usage_limit_is_recognized(reply):
    with pytest.raises(UsageLimitReached):
        client(FakeRunner(reply)).message("s", [{"role": "user", "content": "p"}])


def test_other_failures_are_ordinary_errors():
    with pytest.raises(ClaudeCodeError) as e:
        client(FakeRunner((1, "", "something broke"))).message("s", [{"role": "user", "content": "p"}])
    assert not isinstance(e.value, UsageLimitReached)


def test_missing_command_is_reported():
    def missing(*a, **k):
        raise FileNotFoundError
    with pytest.raises(ClaudeCodeError, match="not found"):
        ClaudeCodeClient("haiku", command="no-such-claude", runner=missing, min_interval=0).message(
            "s", [{"role": "user", "content": "p"}])


def test_captions_through_claude_code_are_stored(conn, settings):
    add_event(conn)
    r = captions.run_captions(conn, FakeWikimedia(), client(FakeRunner(ok(answer()))), settings.captions)
    assert r.drafted == 1
    text = db.text_for(conn, "Q160077")
    assert text["model"] == "claude-code:haiku" and text["status"] == "draft"


def test_usage_limit_stops_the_run_and_the_next_run_carries_on(conn, settings):
    for qid in ("Q1", "Q2", "Q3"):
        add_event(conn, qid=qid)
    limit = json.dumps({"type": "result", "subtype": "success", "is_error": True,
                        "result": "Claude AI usage limit reached|1765220400"})
    r = captions.run_captions(conn, FakeWikimedia(), client(FakeRunner(ok(answer()), limit)), settings.captions)
    assert (r.drafted, r.failed) == (1, 0) and "usage limit" in r.stopped
    assert captions.captions_report(conn)["failed"] == []          # not counted as a failure
    r2 = captions.run_captions(conn, FakeWikimedia(), client(FakeRunner()), settings.captions)
    assert r2.drafted == 2 and r2.stopped is None


def test_an_unreadable_redo_keeps_the_earlier_draft(conn, settings):
    add_event(conn)
    captions.run_captions(conn, FakeWikimedia(), client(FakeRunner(ok(answer(summary="First draft.")))),
                          settings.captions)
    r = captions.run_captions(conn, FakeWikimedia(), client(FakeRunner(ok("not json"), ok("still not json"))),
                              settings.captions, redo=["Q160077"])
    assert r.failed == 1
    assert db.text_for(conn, "Q160077")["summary"] == "First draft."


def test_cli_checks_the_command_before_any_work(conn, settings, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli.claude_code.shutil, "which", lambda c: None)
    code = cli.main(["--db", str(tmp_path / "x.db"), "captions", "--limit", "1"])
    assert code == 2 and "Claude Code command" in capsys.readouterr().err
