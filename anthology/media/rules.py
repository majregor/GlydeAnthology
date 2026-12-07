"""Judge one candidate file: license, decoration, type, date made, labels.

Keyword lists come from config/media.toml so the owner can extend them.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Optional

from ..dates import PREC_CENTURY, PREC_DAY, PREC_DECADE, PREC_MONTH, PREC_YEAR, MONTHS, HistDate, historical_year
from ..wikidata import PREHISTORY_BEFORE
from .base import Candidate

STILL_IMAGE_MIME = ("image/jpeg", "image/png", "image/tiff", "image/gif", "image/svg+xml", "image/webp")
FIRST_PHOTOGRAPH_YEAR = 1826


# Where a candidate counts as the event's own main image.
MAIN_IMAGE_ORIGINS = ("p18", "lead")

# --- license (MC-2) ---------------------------------------------------------

def license_problem(name: str, non_free: bool = False) -> Optional[str]:
    """Why a license is not accepted, or None.

    Accepted: public domain, CC0, and CC BY, BY-SA, BY-NC and BY-NC-SA of any
    version. No-derivatives (ND) licenses are not accepted.
    """
    text = " ".join((name or "").split())
    if non_free:
        return f"license not accepted: {text or 'non-free'} (non-free file)"
    if not text:
        return "license unclear: none stated"
    low = text.lower()
    if low in ("public domain", "pd", "public domain mark", "public domain mark 1.0") or low.startswith(("pd-", "pd ")):
        return None
    if re.fullmatch(r"cc[ -]?(0|zero)( 1\.0)?( universal)?", low):
        return None
    cc = re.fullmatch(
        r"cc[ -]by(?:[ -](?:sa|nc|nc[ -]sa))?"
        r"(?:[ -]\d(?:\.\d)?(?:, ?\d(?:\.\d)?)*"          # version(s)
        r"(?:[ -](?!(?:sa|nc|nd)\b)[a-z]+)*)?",           # then a country port
        low,
    )
    return None if cc else f"license not accepted: {text}"


# --- date made (MC-6) -------------------------------------------------------

def parse_date_made(text: str) -> Optional[HistDate]:
    """Read the free-text "date taken or created" of a file."""
    if not text:
        return None
    try:
        return _parse_date(text)
    except ValueError:  # e.g. month 13
        return None


def _parse_date(text: str) -> Optional[HistDate]:
    # Machine-readable form added by Commons date templates.
    m = re.search(r"QS:P[^,]*,\s*([+-])(\d+)-(\d\d)-(\d\d)T[\d:]+Z/(\d+)", text)
    if m:
        year = int(m[2]) * (-1 if m[1] == "-" else 1)
        if year < 0:
            year += 1  # these years count from 1 BCE = -1
        precision = min(int(m[5]), PREC_DAY)
        month = int(m[3]) if precision >= PREC_MONTH else 0
        day = int(m[4]) if precision >= PREC_DAY else 0
        return HistDate(year, month or None, day or None, precision)
    m = re.search(r"\b(\d{1,4})\s*(?:BCE|BC)\b", text)
    if m:
        return HistDate(1 - int(m[1]), precision=PREC_YEAR)
    m = re.search(r"\b(\d{4})[-:](\d\d)[-:](\d\d)\b", text)
    if m and int(m[2]):
        return HistDate(int(m[1]), int(m[2]), int(m[3]) or None, PREC_DAY if int(m[3]) else PREC_MONTH)
    m = re.search(r"\b(\d{4})-(0[1-9]|1[0-2])\b(?!-)", text)
    if m:
        return HistDate(int(m[1]), int(m[2]), precision=PREC_MONTH)
    names = "|".join(MONTHS)
    m = re.search(rf"\b(?:(\d{{1,2}}) )?({names})(?: (\d{{1,2}}),)? (\d{{4}})\b", text, re.I)
    if m:
        month = [n.lower() for n in MONTHS].index(m[2].lower()) + 1
        day = m[1] or m[3]
        return HistDate(int(m[4]), month, int(day) if day else None, PREC_DAY if day else PREC_MONTH)
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)[ -]century\b", text, re.I)
    if m:
        return HistDate((int(m[1]) - 1) * 100 + 1, precision=PREC_CENTURY)
    m = re.search(r"\b(1\d{2}0|20\d0)s\b", text)
    if m:
        return HistDate(int(m[1]), precision=PREC_DECADE)
    m = re.search(r"\b(1\d{3}|20\d{2})\b", text) or re.match(r"\s*(?:c\.|ca\.|circa)?\s*(\d{3})\b", text, re.I)
    return HistDate(int(m[1]), precision=PREC_YEAR) if m else None


def _event_end(event: dict) -> Optional[int]:
    return event["end_year"] if event.get("end_year") is not None else event.get("start_year")


def made_near_event(made: Optional[HistDate], event: dict, later_after: int) -> bool:
    start = event.get("start_year")
    if made is None or start is None:
        return False
    return start - 1 <= made.year <= _event_end(event) + later_after


# --- the rules --------------------------------------------------------------

def _compile(patterns) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns]


def _matches(patterns: list[re.Pattern], texts) -> bool:
    return any(p.search(t) for p in patterns for t in texts)


def _stem(file: str) -> str:
    return file.split(":", 1)[-1]


class MediaRules:
    def __init__(self, raw: dict):
        dec = raw.get("decorative", {})
        self.icon_side = int(dec.get("min_long_side", 200))
        self.decorative_mime = set(dec.get("mime_types", []))
        self.decorative_names = _compile(dec.get("file_name_patterns", []))
        self.decorative_categories = _compile(dec.get("category_patterns", []))
        self.types = {k: _compile(v) for k, v in raw.get("types", {}).items()}
        self.prehistory = {k: _compile(v) for k, v in raw.get("prehistory", {}).items()}
        sens = raw.get("sensitive", {})
        self.sensitive_domains = set(sens.get("event_domains", []))
        self.sensitive_classes = set(sens.get("event_classes", []))
        self.sensitive_event = _compile(sens.get("event_keywords", []))
        self.sensitive_file = _compile(sens.get("file_category_keywords", []))

    @classmethod
    def load(cls, path: Path | str) -> "MediaRules":
        with open(path, "rb") as fh:
            return cls(tomllib.load(fh))

    def decorative_reason(self, c: Candidate, media_type: str) -> Optional[str]:
        name = _stem(c.file)
        if max(c.width, c.height) < self.icon_side:
            return "decorative: very small file"
        if _matches(self.decorative_names, [name]):
            return "decorative: file name"
        if _matches(self.decorative_categories, c.categories):
            return "decorative: category"
        # SVGs are mostly icons, charts and flags, but keep maps, and the
        # event's own main image (Wikidata P18 or the article's lead image).
        if c.mime in self.decorative_mime and media_type != "map" and c.origin not in MAIN_IMAGE_ORIGINS:
            return f"decorative: file type {c.mime}"
        return None

    def classify(self, c: Candidate, made: Optional[HistDate]) -> str:
        """photograph, artwork, map, document or artifact (MC-7)."""
        if c.type_hint:
            return c.type_hint
        for texts in ([*c.categories, _stem(c.file)], [c.description]):
            for media_type in ("map", "artwork", "document", "artifact"):
                if _matches(self.types.get(media_type, []), texts):
                    return media_type
        if made is not None and made.year < FIRST_PHOTOGRAPH_YEAR:
            return "artwork"
        if c.mime == "image/svg+xml":
            return "document"  # a drawing (diagram, chart, emblem), never a photograph
        return "photograph"

    def prehistory_kind(self, c: Candidate, media_type: str) -> Optional[str]:
        """"reconstruction", "archaeological site" or "artifact", if it is one."""
        texts = [*c.categories, _stem(c.file), c.description]
        for key, label in (("reconstruction", "reconstruction"), ("site", "archaeological site"),
                           ("artifact", "artifact")):
            if _matches(self.prehistory.get(key, []), texts):
                return label
        return "artifact" if media_type == "artifact" else None

    def sensitive_for_event(self, event: dict) -> bool:
        domains = {event.get("primary_domain"), *(event.get("secondary_domains") or [])}
        if domains & self.sensitive_domains or set(event.get("classes") or []) & self.sensitive_classes:
            return True
        return _matches(self.sensitive_event, [event.get("title") or "", event.get("description") or ""])

    def sensitive_file_categories(self, categories: list[str]) -> bool:
        return _matches(self.sensitive_file, categories)


def _verb(c: Candidate, media_type: str, made: HistDate) -> str:
    text = " ".join([*c.categories, _stem(c.file)]).lower()
    camera = bool(re.search(r"\d\d:\d\d", c.date_text)) and made.year >= FIRST_PHOTOGRAPH_YEAR
    if media_type == "photograph" or camera:
        return "photographed"
    if media_type == "artifact":  # the date of a modern picture, not of the object
        return "photographed" if made.year >= FIRST_PHOTOGRAPH_YEAR else "made"
    if "paint" in text:
        return "painted"
    if "engrav" in text:
        return "engraved"
    if "drawing" in text or media_type == "map":
        return "drawn"
    return "written" if media_type == "document" else "made"


def depiction_label(c: Candidate, media_type: str, made: Optional[HistDate], event: dict,
                    prehistory_kind: Optional[str], later_after: int) -> Optional[str]:
    """E.g. "painted 1851, 75 years after the event" (MC-6, MC-12)."""
    parts = [prehistory_kind] if prehistory_kind else []
    end = _event_end(event)
    if made is not None and end is not None and made.year - end > later_after:
        years = made.year - end
        precision = event.get("end_precision" if event.get("end_year") is not None else "start_precision")
        amount = f"{years:,}"
        if precision is not None and precision < PREC_YEAR:
            unit = 1000 if precision <= 6 else 100 if precision == PREC_CENTURY else 10
            amount = f"about {max(round(years / unit), 1) * unit:,}"
        year, bce = historical_year(made.year)
        when = f"{year}{' BCE' if bce else ''}"
        if made.precision == PREC_CENTURY or made.precision == PREC_DECADE:
            when = made.display()
        parts.append(f"{_verb(c, media_type, made)} {when}, {amount} years after the event")
    return "; ".join(parts) or None


def attribution_text(c: Candidate, author: str, site_name: str) -> str:
    """Ready-to-display credit line (MC-1)."""
    title = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", _stem(c.file))
    license_text = c.license + (f" ({c.license_url})" if c.license_url else "")
    return f'"{title}" by {author}, {license_text}, via {site_name}'


DESCRIPTION_CHARS = 150  # longest description kept in a media caption


def short_description(text: Optional[str], limit: int = DESCRIPTION_CHARS) -> str:
    """A Commons description without markup, on one line, trimmed at a word."""
    text = re.sub(r"<[^<>]*>", " ", text or "")
    text = re.sub(r"\[\[(?:[^\[\]|]*\|)?([^\[\]]*)\]\]", r"\1", text)  # [[target|label]]
    text = re.sub(r"\[https?://\S+\s*([^\]]*)\]", r"\1", text)             # [url label]
    text = re.sub(r"\{\{[^{}]*\}\}|'{2,}", " ", text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit + 1].rsplit(" ", 1)[0][:limit].rstrip(" ,;:.-") + "…"
    return text


def media_caption(description: Optional[str], label: Optional[str], attribution: Optional[str]) -> str:
    """One line: description, depiction label, attribution. Built without AI."""
    parts = [short_description(description).rstrip(" ."), label, attribution]
    return " — ".join(" ".join(p.split()) for p in parts if p)


def assess(c: Candidate, event: dict, rules: MediaRules, *, site_name: str, later_after: int) -> dict:
    """Everything about a file that does not depend on the other candidates.

    Returns media table columns. `rejected_reason` covers file type, license
    and decoration; size and duplicates are judged against the other files.
    """
    made = parse_date_made(c.date_text)
    media_type = rules.classify(c, made)
    prehistoric = event.get("start_year") is not None and event["start_year"] < PREHISTORY_BEFORE
    kind = rules.prehistory_kind(c, media_type) if prehistoric else None
    reason = None
    if c.mime not in STILL_IMAGE_MIME:
        reason = f"not a still image: {c.mime or 'unknown type'}"
    reason = reason or license_problem(c.license, c.non_free) or rules.decorative_reason(c, media_type)
    author = c.author or c.credit or "Unknown author"
    label = depiction_label(c, media_type, made, event, kind, later_after)
    attribution = attribution_text(c, author, site_name) if c.license else None
    description = short_description(c.description)
    return {
        "origin": c.origin,
        "type": media_type,
        "source_url": c.source_url,
        "original_url": c.original_url,
        "width": c.width,
        "height": c.height,
        "mime": c.mime,
        "made_year": made.year if made else None,
        "made_month": made.month if made else None,
        "made_day": made.day if made else None,
        "made_precision": made.precision if made else None,
        "depiction_label": label,
        "description": description,
        "caption": media_caption(description, label, attribution),
        "license": c.license or None,
        "license_url": c.license_url or None,
        "author": author,
        "attribution": attribution,
        "sensitive": int(rules.sensitive_for_event(event) or rules.sensitive_file_categories(c.categories)),
        "rejected_reason": reason,
        # not stored: used for ranking
        "trust": c.trust,
        "near": made_near_event(made, event, later_after),
        "preferred": kind is not None,
    }
