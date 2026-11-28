"""Historical dates: BCE, deep time, ranges and precision (PRD ED-5, ED-6).

Years are stored as *astronomical* years: 1 BCE is year 0, 44 BCE is -43.
This is the numbering the Wikidata Query Service uses for xsd:dateTime values,
so values from SPARQL can be stored without conversion.

Precision follows Wikidata's scale:
  0 = billion years ... 3 = million years, 4 = 100,000 years, 5 = 10,000 years,
  6 = millennium, 7 = century, 8 = decade, 9 = year, 10 = month, 11 = day.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

PREC_BILLION_YEARS = 0
PREC_MILLION_YEARS = 3
PREC_100K_YEARS = 4
PREC_10K_YEARS = 5
PREC_MILLENNIUM = 6
PREC_CENTURY = 7
PREC_DECADE = 8
PREC_YEAR = 9
PREC_MONTH = 10
PREC_DAY = 11

# "Years ago" is measured from this reference year for deep-time display.
PRESENT_YEAR = 2000
# Astronomical year of 10,000 BCE; earlier dates display as "years ago".
DEEP_TIME_BEFORE = -9999

MONTHS = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]

_TIME_RE = re.compile(
    r"^(?P<sign>[+-])?(?P<year>\d+)-(?P<month>\d{2})-(?P<day>\d{2})"
)


@dataclass(frozen=True)
class HistDate:
    """A single point in history at a given precision."""

    year: int  # astronomical year
    month: Optional[int] = None
    day: Optional[int] = None
    precision: int = PREC_YEAR

    def __post_init__(self) -> None:
        if not 0 <= self.precision <= PREC_DAY:
            raise ValueError(f"precision out of range: {self.precision}")
        if self.month is not None and not 1 <= self.month <= 12:
            raise ValueError(f"month out of range: {self.month}")
        if self.day is not None and not 1 <= self.day <= 31:
            raise ValueError(f"day out of range: {self.day}")

    @property
    def is_bce(self) -> bool:
        return self.year <= 0

    def sort_key(self) -> tuple[int, int, int]:
        return (self.year, self.month or 0, self.day or 0)

    def display(self) -> str:
        return format_date(self)

    def to_dict(self) -> dict:
        return {
            "year": self.year,
            "month": self.month,
            "day": self.day,
            "precision": self.precision,
        }

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> Optional["HistDate"]:
        if not data or data.get("year") is None:
            return None
        return cls(
            year=int(data["year"]),
            month=data.get("month"),
            day=data.get("day"),
            precision=int(data.get("precision", PREC_YEAR)),
        )


def parse_wikidata_time(value: str, precision: int) -> HistDate:
    """Parse a WDQS time string such as "-0043-03-15T00:00:00Z".

    Month and day are kept only when the precision covers them, because
    Wikidata pads coarse dates with "-01-01" (or "-00-00").
    """
    match = _TIME_RE.match(value.strip())
    if not match:
        raise ValueError(f"unparseable Wikidata time: {value!r}")
    year = int(match.group("year"))
    if match.group("sign") == "-":
        year = -year
    precision = int(precision)
    if not 0 <= precision <= PREC_DAY:
        raise ValueError(f"precision out of range: {precision}")
    month = int(match.group("month")) or None
    day = int(match.group("day")) or None
    if precision < PREC_MONTH:
        month = None
    if precision < PREC_DAY:
        day = None
    return HistDate(year=year, month=month, day=day, precision=precision)


def to_xsd(year: int) -> str:
    """Format the start of an astronomical year as an xsd:dateTime literal."""
    sign = "-" if year < 0 else ""
    return f"{sign}{abs(year):04d}-01-01T00:00:00Z"


def historical_year(year: int) -> tuple[int, bool]:
    """Convert an astronomical year to (historical year, is_bce)."""
    if year <= 0:
        return 1 - year, True
    return year, False


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _years_ago(year: int) -> str:
    ago = PRESENT_YEAR - year
    if ago >= 1_000_000:
        millions = round(ago / 1_000_000, 1)
        text = f"{millions:g}"
        return f"c. {text} million years ago"
    rounded = int(round(ago, -3)) if ago >= 10_000 else ago
    return f"c. {rounded:,} years ago"


def format_date(d: HistDate) -> str:
    """Human-readable display text for a date at its precision.

    Deep time (coarse precision, or anything before 10,000 BCE) is shown as
    "c. N years ago", which reads better than "144th millennium BCE".
    """
    if d.precision <= PREC_10K_YEARS or d.year < DEEP_TIME_BEFORE:
        return _years_ago(d.year)
    hy, bce = historical_year(d.year)
    era = " BCE" if bce else ""
    if d.precision == PREC_MILLENNIUM:
        n = (hy - 1) // 1000 + 1
        return f"{_ordinal(n)} millennium{era}"
    if d.precision == PREC_CENTURY:
        n = (hy - 1) // 100 + 1
        return f"{_ordinal(n)} century{era}"
    if d.precision == PREC_DECADE:
        return f"{hy - hy % 10}s{era}"
    if d.precision >= PREC_MONTH and d.month:
        month = MONTHS[d.month - 1]
        if d.precision >= PREC_DAY and d.day:
            return f"{d.day} {month} {hy}{era}"
        return f"{month} {hy}{era}"
    return f"{hy}{era}"


def format_range(start: Optional[HistDate], end: Optional[HistDate]) -> str:
    """Display text for a single date or a start–end range."""
    if start is None and end is None:
        return ""
    if end is None or (start is not None and end == start):
        return format_date(start)  # type: ignore[arg-type]
    if start is None:
        return f"until {format_date(end)}"
    s_text, e_text = format_date(start), format_date(end)
    if s_text == e_text:
        return s_text
    both_plain_years = start.precision == end.precision == PREC_YEAR
    if both_plain_years and start.is_bce == end.is_bce:
        s_year, bce = historical_year(start.year)
        e_year, _ = historical_year(end.year)
        return f"{s_year}–{e_year}{' BCE' if bce else ''}"
    if both_plain_years and start.is_bce and not end.is_bce:
        return f"{s_text} – {e_text} CE"
    return f"{s_text} – {e_text}"


def more_precise(a: HistDate, b: HistDate) -> HistDate:
    """Return the more precise of two dates (the first one on a tie)."""
    return b if b.precision > a.precision else a


def dates_agree(a: HistDate, b: HistDate) -> bool:
    """True when two dates are the same at the coarser of their precisions."""
    prec = min(a.precision, b.precision)
    if prec <= PREC_10K_YEARS:
        unit = 10 ** (9 - prec)
        return a.year // unit == b.year // unit
    if prec == PREC_MILLENNIUM:
        return _bucket(a.year, 1000) == _bucket(b.year, 1000)
    if prec == PREC_CENTURY:
        return _bucket(a.year, 100) == _bucket(b.year, 100)
    if prec == PREC_DECADE:
        return a.year // 10 == b.year // 10
    if a.year != b.year:
        return False
    if prec >= PREC_MONTH and a.month != b.month:
        return False
    if prec >= PREC_DAY and a.day != b.day:
        return False
    return True


def _bucket(year: int, size: int) -> tuple[bool, int]:
    hy, bce = historical_year(year)
    return bce, (hy - 1) // size


# Eras used for per-bucket ranking and per-era export. Each tuple is
# (slug, label, start astronomical year inclusive, end exclusive).
ERAS: list[tuple[str, str, int, int]] = [
    ("paleolithic", "Paleolithic (before 10,000 BCE)", -10**10, -9999),
    ("neolithic", "Neolithic (10,000–3000 BCE)", -9999, -2999),
    ("ancient", "Ancient (3000 BCE–500 CE)", -2999, 500),
    ("medieval", "Medieval (500–1500)", 500, 1500),
    ("early-modern", "Early modern (1500–1800)", 1500, 1800),
    ("modern", "Modern (1800–1945)", 1800, 1945),
    ("contemporary", "Contemporary (1945–present)", 1945, 10**6),
]


def era_of(year: int) -> str:
    """Slug of the era that contains an astronomical year."""
    for slug, _label, lo, hi in ERAS:
        if lo <= year < hi:
            return slug
    return ERAS[-1][0]


def era_label(slug: str) -> str:
    for s, label, _lo, _hi in ERAS:
        if s == slug:
            return label
    raise KeyError(slug)
