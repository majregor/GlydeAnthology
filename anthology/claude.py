"""The Anthropic Messages API over HTTPS, using the shared HTTP client.

The API key comes only from the ANTHROPIC_API_KEY environment variable. It is
sent in a request header and nowhere else: it is removed from every error.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Mapping, Optional

from .httpclient import HttpClient, HttpError

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
KEY_VARIABLE = "ANTHROPIC_API_KEY"


class KeyProblem(Exception):
    """The API key is missing or unusable. The message never contains it."""


def api_key(env: Optional[Mapping[str, str]] = None) -> str:
    key = (os.environ if env is None else env).get(KEY_VARIABLE, "").strip()
    if not key:
        raise KeyProblem(f"set the {KEY_VARIABLE} environment variable to your Anthropic API key "
                         "(--dry-run works without it)")
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        raise KeyProblem(f"{KEY_VARIABLE} contains spaces or unprintable characters")
    return key


@dataclass
class Reply:
    text: str
    input_tokens: int
    output_tokens: int
    stop_reason: str


class ClaudeClient:
    def __init__(self, key: str, http: HttpClient, model: str, max_tokens: int):
        self._key = key
        self.http = http
        self.model = model
        self.max_tokens = max_tokens

    def _redact(self, text: str) -> str:
        return text.replace(self._key, "[redacted]")

    def message(self, system: str, messages: list[dict]) -> Reply:
        """One call. Rate limits (429) and overload (529) are retried with backoff."""
        payload = {"model": self.model, "max_tokens": self.max_tokens, "system": system, "messages": messages}
        try:
            data = self.http.post_json(
                API_URL, payload, secret=self._key,
                headers={"x-api-key": self._key, "anthropic-version": API_VERSION},
            )
            usage = data.get("usage") or {}
            text = "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")
            return Reply(self._redact(text), int(usage.get("input_tokens") or 0),
                         int(usage.get("output_tokens") or 0), data.get("stop_reason") or "")
        except Exception as exc:
            raise HttpError(f"Claude API: {self._redact(str(exc))}", getattr(exc, "status", None)) from None
