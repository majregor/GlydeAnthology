"""Drafting through the Claude Code command-line tool, on the owner's subscription.

Each call runs `claude -p --output-format json` once and reads the answer and
token counts from its JSON. It answers like ClaudeClient (`message` returns a
Reply), so the captions step does not care which one it uses.

Two details matter:

- ANTHROPIC_API_KEY (and ANTHROPIC_AUTH_TOKEN) are removed from the command's
  environment. When they are set, `claude` bills the API instead of the
  subscription.
- The command runs in a neutral temporary folder, so it does not read this
  project's files, CLAUDE.md or Loki's settings.

When the subscription's usage limit is reached, UsageLimitReached is raised:
the captions run stops there, and the next run carries on from that event.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from typing import Callable, Optional, Sequence

from .claude import Reply

# Removed from the command's environment so the subscription is used.
API_VARIABLES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
# Wording the tool uses when a plan's limit is reached ("Claude AI usage limit
# reached|1765220400", "5-hour limit reached ∙ resets 3pm", and similar).
LIMIT_RE = re.compile(r"usage limit|limit reached|rate limit|resets? at|resets? \d|out of (extra )?usage", re.I)


class ClaudeCodeError(Exception):
    """A call through the Claude Code tool failed."""


class UsageLimitReached(ClaudeCodeError):
    """The subscription's usage limit is reached: stop and run again later."""


def check_installed(command: str) -> Optional[str]:
    """None when the command can be found, otherwise why not."""
    if shutil.which(command) is None:
        return (f"the Claude Code command '{command}' was not found; install Claude Code and sign in "
                "with your subscription, or set [captions] claude_code_command")
    return None


def render(messages: Sequence[dict]) -> str:
    """One prompt from a conversation: the tool takes a single message."""
    if len(messages) == 1:
        return str(messages[0]["content"])
    parts = [str(messages[0]["content"])]
    for m in messages[1:]:
        if m["role"] == "assistant":
            parts.append(f"Your previous answer was:\n{m['content']}")
        else:
            parts.append(str(m["content"]))
    return "\n\n".join(parts)


class ClaudeCodeClient:
    def __init__(
        self,
        model: str,
        *,
        command: str = "claude",
        timeout: float = 300,
        min_interval: float = 1.0,
        extra_args: Sequence[str] = (),
        runner: Callable = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.model = f"claude-code:{model}"  # what is stored with each draft
        self._model = model
        self.command = command
        self.timeout = timeout
        self.min_interval = min_interval
        self.extra_args = list(extra_args)
        self.runner = runner
        self.sleep = sleep
        self.clock = clock
        self._last: Optional[float] = None
        self._cwd = tempfile.mkdtemp(prefix="anthology-claude-")

    def _env(self) -> dict:
        return {k: v for k, v in os.environ.items() if k not in API_VARIABLES}

    def _pace(self) -> None:
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()

    def message(self, system: str, messages: list[dict]) -> Reply:
        self._pace()
        args = [self.command, "-p", "--output-format", "json", "--model", self._model,
                "--system-prompt", system, "--max-turns", "1", *self.extra_args]
        try:
            proc = self.runner(args, input=render(messages), capture_output=True, text=True,
                               timeout=self.timeout, env=self._env(), cwd=self._cwd)
        except FileNotFoundError:
            raise ClaudeCodeError(check_installed(self.command) or f"could not run {self.command}") from None
        except subprocess.TimeoutExpired:
            raise ClaudeCodeError(f"Claude Code gave no answer within {self.timeout:.0f} seconds") from None
        out, err = (proc.stdout or "").strip(), (proc.stderr or "").strip()
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict):
            detail = (err or out)[:300]
            if LIMIT_RE.search(detail):
                raise UsageLimitReached(f"Claude usage limit reached: {detail}")
            raise ClaudeCodeError(f"Claude Code (exit {proc.returncode}): {detail or 'no output'}")
        text = str(data.get("result") or "")
        if data.get("is_error") or data.get("subtype", "success") != "success":
            detail = (text or err or str(data.get("subtype")))[:300]
            if LIMIT_RE.search(detail) or LIMIT_RE.search(err):
                raise UsageLimitReached(f"Claude usage limit reached: {detail}")
            raise ClaudeCodeError(f"Claude Code: {detail}")
        usage = data.get("usage") or {}
        tokens_in = sum(int(usage.get(k) or 0) for k in
                        ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        return Reply(text, tokens_in, int(usage.get("output_tokens") or 0), str(data.get("stop_reason") or ""))
