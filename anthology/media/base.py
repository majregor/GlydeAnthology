"""What every media source hands to the rest of the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol


@dataclass
class Candidate:
    """One file a source offers for an event, with its metadata as plain text."""

    file: str                   # the source's stable key for the file
    origin: str                 # where the source found it, e.g. "p18"
    trust: int                  # 0 is the most trusted
    type_hint: Optional[str] = None  # set when the origin settles the type
    source_url: str = ""
    original_url: str = ""
    width: int = 0
    height: int = 0
    mime: str = ""
    license: str = ""
    license_url: str = ""
    non_free: bool = False
    author: str = ""
    credit: str = ""
    date_text: str = ""         # when the media was made, as the source says it
    categories: list[str] = field(default_factory=list)
    description: str = ""


class Source(Protocol):
    name: str          # stored with every item
    site_name: str     # used in attribution text

    def prepare(self, events: list[dict]) -> None:
        """Fetch what can be batched for these events. Must not raise."""

    def collect(self, event: dict, limit: int) -> list[Candidate]:
        """At most `limit` still-image candidates for one event."""

    def thumbnail_urls(self, files: list[tuple[str, int, str]], size: int) -> dict[str, str]:
        """Resized copies of (file, long side, original URL) fitting in `size` pixels.

        Never returns an original file's URL.
        """

    def download(self, url: str) -> bytes:
        """The bytes of a resized copy."""
