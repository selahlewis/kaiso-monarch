"""The fiscal calendar hours are filed against.

One implementation, because two that disagreed by a month would file a week of
work into the wrong period with nothing on screen to show for it.

THE CONVENTION ASSUMED HERE — October to September, the year named for the
September it ends in — has not been confirmed against Metrics' own reporting.
If it differs, these are the tests that should change first.
"""

from datetime import date

from monarch import fiscal


def test_october_opens_the_fiscal_year():
    assert fiscal.fiscal_year(date(2026, 10, 1)) == "FY2027"
    assert fiscal.month_number(date(2026, 10, 1)) == 1


def test_september_closes_it():
    """Most of September closes the year — but not the last days of it.

    Weeks are Monday-anchored, so FY2028 opens on Monday 27 September 2027 and the
    days from there belong to the new year's week 1. Before the anchor, September
    is still month 12 of the closing year.
    """
    assert fiscal.fiscal_year(date(2027, 9, 24)) == "FY2027"
    assert fiscal.month_number(date(2027, 9, 24)) == 12
    assert fiscal.year_anchor("FY2028") == date(2027, 9, 27)
    assert fiscal.fiscal_year(date(2027, 9, 30)) == "FY2028"


def test_the_year_is_named_for_the_september_it_ends_in():
    """The turn of the calendar year is not the turn of the fiscal year."""
    assert fiscal.fiscal_year(date(2026, 12, 31)) == "FY2027"
    assert fiscal.fiscal_year(date(2027, 1, 1)) == "FY2027"


def test_january_is_the_fourth_fiscal_month():
    assert fiscal.month_number(date(2027, 1, 15)) == 4
    assert fiscal.month_label(4) == "January"


def test_weeks_are_numbered_within_the_month_not_across_the_year():
    """The CHECK constraint says BETWEEN 1 AND 5, so a year-wide week would fail.

    Weeks are MONDAY-ANCHORED now, not counted by day of the month: FY2027 opens
    Monday 28 September 2026, so 1 October falls in that first week and each
    following Monday starts the next one.
    """
    assert fiscal.year_anchor("FY2027") == date(2026, 9, 28)
    assert fiscal.week_number(date(2026, 10, 1)) == 1      # Thu of week 1
    assert fiscal.week_number(date(2026, 10, 5)) == 2      # the next Monday
    assert fiscal.week_number(date(2026, 10, 7)) == 2
    assert fiscal.week_number(date(2026, 10, 26)) == 5


def test_no_month_produces_a_sixth_week():
    """Anything above 5 violates the CHECK constraint on every grid table.

    Checked across the whole calendar rather than one month, because the cap is a
    property of how weeks are attributed to months, not of October.
    """
    for year in range(1990, 2100):
        for month, indexes in fiscal.month_weeks(f"FY{year}").items():
            assert 1 <= len(indexes) <= 5, (year, month, len(indexes))


def test_every_fiscal_month_has_a_label():
    for n in range(1, 13):
        assert fiscal.month_label(n) not in ("", str(n))


def test_the_picker_offers_the_years_either_side():
    assert fiscal.year_choices(date(2026, 9, 14)) == ["FY2025", "FY2026", "FY2027"]


def test_the_current_period_is_a_complete_coordinate():
    """14 September 2026 is the Monday opening September's third week of FY2026 —
    September holds four here, the first of them straddling August."""
    period = fiscal.current_period(date(2026, 9, 14))
    assert period == {"fiscal_year": "FY2026", "month_number": 12, "week_number": 3}
    # Whatever it returns must be a slot the grid actually has.
    assert fiscal.slot_dates(**period) == (date(2026, 9, 14), date(2026, 9, 18))


# ── The shape check ───────────────────────────────────────────────────────────
# monarch_hours.fiscal_year is TEXT with NO constraint behind it, and it is part
# of the grid coordinate the partial unique index keys on. These pin down the
# guard that stands in for the missing constraint.


def test_a_well_formed_fiscal_year_is_accepted():
    for value in ("FY2025", "FY2026", "FY2099", "  FY2026  "):
        assert fiscal.is_valid_fiscal_year(value), value


def test_a_blank_fiscal_year_is_refused():
    """The one that matters: ("", user, month, week) is a DISTINCT coordinate
    from ("FY2026", ...), so the row never upserts away and inflates the total
    for good."""
    for value in ("", "   ", None):
        assert not fiscal.is_valid_fiscal_year(value), repr(value)


def test_a_malformed_fiscal_year_is_refused():
    for value in ("2026", "FY26", "FY20266", "FYABCD", "FY2026; DROP TABLE"):
        assert not fiscal.is_valid_fiscal_year(value), value


def test_backdating_beyond_the_picker_is_still_valid():
    """A shape check, not membership of year_choices(): the picker's three-year
    window is a convenience, and backdating a week is legitimate."""
    assert fiscal.is_valid_fiscal_year("FY2019")
    assert "FY2019" not in fiscal.year_choices(date(2026, 9, 14))
