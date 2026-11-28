import pytest

from anthology.dates import (
    PREC_CENTURY, PREC_DAY, PREC_DECADE, PREC_MILLENNIUM, PREC_MILLION_YEARS,
    PREC_MONTH, PREC_YEAR, HistDate, dates_agree, era_of, format_date,
    format_range, historical_year, parse_wikidata_time, to_xsd,
)


def test_parse_day_precision_ce():
    d = parse_wikidata_time("+1453-05-29T00:00:00Z", PREC_DAY)
    assert d == HistDate(1453, 5, 29, PREC_DAY)
    assert format_date(d) == "29 May 1453"


def test_parse_bce_uses_astronomical_numbering():
    # WDQS gives 44 BCE as astronomical year -43.
    d = parse_wikidata_time("-0043-03-15T00:00:00Z", PREC_DAY)
    assert d.year == -43 and d.is_bce
    assert format_date(d) == "15 March 44 BCE"
    assert historical_year(0) == (1, True)
    assert format_date(HistDate(0)) == "1 BCE"


def test_coarse_precision_drops_padding_month_and_day():
    d = parse_wikidata_time("+1450-01-01T00:00:00Z", PREC_DECADE)
    assert (d.month, d.day) == (None, None)
    m = parse_wikidata_time("+1969-07-01T00:00:00Z", PREC_MONTH)
    assert (m.month, m.day) == (7, None)
    assert format_date(m) == "July 1969"


def test_deep_time_value():
    d = parse_wikidata_time("-3300000-01-01T00:00:00Z", PREC_MILLION_YEARS)
    assert d.year == -3_300_000
    assert format_date(d) == "c. 3.3 million years ago"
    assert format_date(HistDate(-300_000, precision=4)) == "c. 302,000 years ago"
    # Even a fine precision reads as "years ago" before 10,000 BCE.
    assert format_date(HistDate(-143_000, precision=PREC_MILLENNIUM)) == "c. 145,000 years ago"


@pytest.mark.parametrize("year,prec,text", [
    (1453, PREC_CENTURY, "15th century"),
    (1401, PREC_CENTURY, "15th century"),
    (1400, PREC_CENTURY, "14th century"),
    (-499, PREC_CENTURY, "5th century BCE"),   # 500 BCE
    (-43, PREC_CENTURY, "1st century BCE"),
    (1999, PREC_MILLENNIUM, "2nd millennium"),
    (-2999, PREC_MILLENNIUM, "3rd millennium BCE"),  # 3000 BCE
    (1453, PREC_DECADE, "1450s"),
    (2011, PREC_CENTURY, "21st century"),
    (1112, PREC_CENTURY, "12th century"),
    (-776, PREC_YEAR, "777 BCE"),
])
def test_display_by_precision(year, prec, text):
    assert format_date(HistDate(year, precision=prec)) == text


def test_ranges():
    assert format_range(HistDate(1760), HistDate(1840)) == "1760–1840"
    assert format_range(HistDate(-2599), HistDate(-2399)) == "2600–2400 BCE"
    assert format_range(HistDate(-26), HistDate(476)) == "27 BCE – 476 CE"
    assert format_range(HistDate(1939, 9, 1, PREC_DAY), HistDate(1945, 9, 2, PREC_DAY)) == "1 September 1939 – 2 September 1945"
    assert format_range(HistDate(1969, 7, 20, PREC_DAY), None) == "20 July 1969"
    assert format_range(HistDate(1401, precision=PREC_CENTURY), HistDate(1500, precision=PREC_CENTURY)) == "15th century"


def test_dates_agree_at_coarser_precision():
    assert dates_agree(HistDate(1453, 5, 29, PREC_DAY), HistDate(1453, precision=PREC_YEAR))
    assert not dates_agree(HistDate(1453, 5, 29, PREC_DAY), HistDate(1453, 4, 6, PREC_DAY))
    assert dates_agree(HistDate(1455, precision=PREC_YEAR), HistDate(1401, precision=PREC_CENTURY))
    assert not dates_agree(HistDate(1500, precision=PREC_YEAR), HistDate(1501, precision=PREC_CENTURY))
    assert dates_agree(HistDate(-3_300_000, precision=3), HistDate(-3_200_000, precision=3))
    assert not dates_agree(HistDate(-3_300_000, precision=3), HistDate(-2_999_999, precision=3))


def test_xsd_and_eras():
    assert to_xsd(-43) == "-0043-01-01T00:00:00Z"
    assert to_xsd(0) == "0000-01-01T00:00:00Z"
    assert to_xsd(1453) == "1453-01-01T00:00:00Z"
    assert to_xsd(-3_300_000) == "-3300000-01-01T00:00:00Z"
    assert era_of(-3_300_000) == "paleolithic"
    assert era_of(-9999) == "neolithic"      # 10,000 BCE
    assert era_of(-2999) == "ancient"        # 3000 BCE
    assert era_of(1453) == "medieval"
    assert era_of(1500) == "early-modern"
    assert era_of(2024) == "contemporary"


def test_dict_round_trip():
    d = HistDate(-43, 3, 15, PREC_DAY)
    assert HistDate.from_dict(d.to_dict()) == d
    assert HistDate.from_dict(None) is None
    with pytest.raises(ValueError):
        HistDate(2000, 13)
