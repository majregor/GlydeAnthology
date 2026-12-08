"""Polite HTTP client: descriptive User-Agent, rate limit, retry with backoff (NF-1, ED-7)."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504, 529}  # 529: Anthropic overloaded


class HttpError(Exception):
    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class NotFound(HttpError):
    pass


Transport = Callable[[urllib.request.Request, float], tuple[int, dict, bytes]]


def urllib_transport(req: urllib.request.Request, timeout: float) -> tuple[int, dict, bytes]:
    """Send a request; return (status, headers, body) without raising on HTTP errors."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read() if exc.fp else b""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def no_redirect_transport(req: urllib.request.Request, timeout: float) -> tuple[int, dict, bytes]:
    """Like urllib_transport, but never follows a redirect, which would resend an API key."""
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read() if exc.fp else b""


class HttpClient:
    def __init__(
        self,
        user_agent: str,
        *,
        min_interval: float = 1.0,
        max_retries: int = 4,
        backoff_base: float = 2.0,
        timeout: float = 70.0,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not user_agent:
            raise ValueError("a descriptive User-Agent is required")
        self.user_agent = user_agent
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.timeout = timeout
        self.transport = transport
        self.sleep = sleep
        self.clock = clock
        self._last_request: Optional[float] = None

    def _throttle(self) -> None:
        if self._last_request is not None:
            wait = self.min_interval - (self.clock() - self._last_request)
            if wait > 0:
                self.sleep(wait)
        self._last_request = self.clock()

    def request_json(
        self,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        form: Optional[dict[str, Any]] = None,
        accept: str = "application/json",
    ) -> Any:
        """GET (or POST when `form` is given) and decode JSON, retrying transient failures."""
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        headers = {"User-Agent": self.user_agent, "Accept": accept}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        return self._send(url, data, headers, json.loads)

    def post_json(self, url: str, payload: dict, *, headers: dict, secret: str = "") -> Any:
        """POST a JSON body and decode a JSON answer. `secret` is removed from error text."""
        all_headers = {"User-Agent": self.user_agent, "Accept": "application/json",
                       "Content-Type": "application/json", **headers}
        return self._send(url, json.dumps(payload).encode(), all_headers, json.loads, secret)

    def request_bytes(self, url: str) -> bytes:
        """GET a file, with the same rate limit and retries as JSON requests."""
        return self._send(url, None, {"User-Agent": self.user_agent}, bytes)

    def _send(self, url: str, data: Optional[bytes], headers: dict, decode: Callable[[bytes], Any],
              secret: str = "") -> Any:
        last_error: Optional[HttpError] = None
        for attempt in range(self.max_retries + 1):
            if attempt:
                delay = self.backoff_base * (2 ** (attempt - 1))
                retry_after = getattr(last_error, "retry_after", None)
                if retry_after:
                    delay = max(delay, retry_after)
                log.warning("retrying %s in %.1fs (attempt %d): %s", url[:120], delay, attempt + 1, last_error)
                self.sleep(delay)
            self._throttle()
            req = urllib.request.Request(url, data=data, headers=headers)
            try:
                status, resp_headers, body = self.transport(req, self.timeout)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                last_error = HttpError(f"network error: {exc}")
                continue
            if status == 404:
                raise NotFound(f"404 for {url[:200]}", 404)
            if status in RETRY_STATUSES:
                last_error = HttpError(f"HTTP {status}", status)
                ra = {k.lower(): v for k, v in resp_headers.items()}.get("retry-after")
                if ra and str(ra).isdigit():
                    last_error.retry_after = float(ra)  # type: ignore[attr-defined]
                continue
            if status >= 300:
                if secret:  # before truncating, so no part of it survives
                    body = body.replace(secret.encode(), b"[redacted]")
                raise HttpError(f"HTTP {status} for {url[:200]}: {body[:300]!r}", status)
            try:
                return decode(body)
            except json.JSONDecodeError as exc:
                # WDQS reports query timeouts as a truncated 200 body.
                last_error = HttpError(f"invalid JSON response: {exc}")
                continue
        assert last_error is not None
        raise last_error
