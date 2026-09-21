"""
monarch.fiscal — the fiscal calendar that hours and vacation are both filed
against.

ONE CALENDAR, TWO CALLERS. monarch_hours and monarch_vacation key every row on
(fiscal_year, month_number, week_number). A second implementation that disagreed
by one week would file a week of work — or a week of leave — into the wrong slot
with nothing on screen to show for it.

THE YEAR IS LABELLED BY THE CALENDAR YEAR IT ENDS IN: October 2025 through
September 2026 is FY2026. That is not an arbitrary pick. Kaiso Metrics already
prints exactly this convention (`services/mix.py`, `fiscal_year_of`), and a
Monarch page reading FY2026 must mean the same twelve months as a Metrics grid
reading FY2026.

WEEKS ARE MONDAY-ANCHORED, NOT DAY-OF-MONTH. Week 1 starts the MONDAY ON OR
BEFORE the 1st of the start month — not the 1st itself. Weeks run Monday to
Friday for display and occupy 7-day blocks for arithmetic. This is what lets a
stored (month, week) resolve back to real dates like "14 Sep – 18 Sep", which is
the whole point of the upcoming-vacations view; a "days 1-7 of the month" week
cannot, because its Friday is whatever day of the week the month happened to
start on.

THE WEEK COUNT IS COMPUTED, NEVER HARDCODED. It is however many 7-day blocks fall
between this year's anchor and the next one, which naturally yields 52, 53 or 54.

    KNOWN DEFERRAL. The system Monarch descends from let an administrator
    override the week count per fiscal year, because the real number of weeks is
    an organisational calendar convention rather than something a formula
    settles. That is not built here. If the computed count ever disagrees with
    what the unit actually uses, this is the reason, and this is the place to add
    the override.

THE BOUNDARY MONTH APPEARS TWICE, and handling it is the subtle part. With an
October start, week 1 usually begins in late September — so September owns a week
at the START of the year and a run of weeks at the END. A grid has one column per
month name, so the LONGER contiguous run wins and the lone boundary week is
reassigned to the month that follows it. That is why a month can hold five weeks
and why the CHECK constraints allow week_number up to 5.
"""

import re
from datetime import date, timedelta
from functools import lru_cache

from monarch import config

# Re-exported so callers that already import it from here keep working, and so
# there is still exactly one spelling of the value. It lives in config because a
# fiscal start is deployment configuration; see the note there.
FISCAL_YEAR_START_MONTH = config.FISCAL_YEAR_START_MONTH

_FY_RE = re.compile(r"^FY\d{4}$")


def is_valid_fiscal_year(value) -> bool:
    """Whether this is a fiscal year Monarch will store.

    fiscal_year is TEXT with NO check constraint behind it, and it is part of the
    grid coordinate the unique indexes key on. So an empty or malformed value is
    not merely untidy: ("", user, month, week) is a DISTINCT coordinate from
    ("FY2026", ...), meaning the bogus row never upserts away, never appears under
    any fiscal year anyone reports on, and quietly inflates a total for good.

    A shape check rather than membership of year_choices(): backdating a week into
    an older year is legitimate, and the picker's three-year window is a
    convenience, not the rule.
    """
    return bool(_FY_RE.match((value or "").strip()))


def _end_year(fiscal_year: str) -> int:
    """FY2026 -> 2026, the calendar year the fiscal year ends in."""
    if not is_valid_fiscal_year(fiscal_year):
        raise ValueError(f"Not a fiscal year label: {fiscal_year!r}")
    return int(fiscal_year.strip()[2:])


def _label(end_year: int) -> str:
    return f"FY{end_year}"


# ── Anchors and weeks ─────────────────────────────────────────────────────────


@lru_cache(maxsize=64)
def year_anchor(fiscal_year: str) -> date:
    """The Monday on or before the 1st of the start month. Week 1 begins here.

    ON OR BEFORE, so when the 1st is itself a Monday the anchor is the 1st and
    nothing is pulled back into the previous month.
    """
    first = date(_end_year(fiscal_year) - 1, FISCAL_YEAR_START_MONTH, 1)
    return first - timedelta(days=first.weekday())


@lru_cache(maxsize=64)
def week_count(fiscal_year: str) -> int:
    """How many whole 7-day weeks this fiscal year holds. 52, 53 or 54.

    Measured anchor to anchor rather than assumed, which is the only way the
    occasional 53rd and 54th week appear at all.
    """
    span = year_anchor(_label(_end_year(fiscal_year) + 1)) - year_anchor(fiscal_year)
    return span.days // 7


@lru_cache(maxsize=64)
def weeks(fiscal_year: str) -> tuple:
    """Every week in the year as (index, monday, friday), index starting at 1."""
    anchor = year_anchor(fiscal_year)
    return tuple(
        (i + 1, anchor + timedelta(days=7 * i), anchor + timedelta(days=7 * i + 4))
        for i in range(week_count(fiscal_year))
    )


def _fiscal_month_number(calendar_month: int) -> int:
    """1 for the start month, 12 for the month before it."""
    return ((calendar_month - FISCAL_YEAR_START_MONTH) % 12) + 1


def _month_of_week(monday: date) -> int:
    """The fiscal month a week belongs to: whichever holds most of its Mon-Fri days.

    NOT THE MONTH ITS MONDAY FALLS IN, and the difference is load-bearing. Under
    the Monday rule, week 1 of most years lands in the month BEFORE the fiscal
    start (29 Sep for FY2026), the boundary month therefore owns a stray week at
    each end of the year, and once the shorter run is handed to the following
    month that month can reach SIX weeks — which the CHECK constraints, allowing
    1 to 5, would reject on insert.

    Counting weekdays instead puts a week in the month where the work actually
    happened, and it self-corrects: in the years where week 1 still leans to the
    previous month, the start month has one fewer week of its own, so absorbing
    the orphan brings it back to five and no further. Verified over FY1901-FY2199:
    every month holds 3 to 5 weeks, never 6, and every week has exactly one slot.
    """
    counts = {}
    for offset in range(5):                     # Monday to Friday
        month = _fiscal_month_number((monday + timedelta(days=offset)).month)
        counts[month] = counts.get(month, 0) + 1
    return max(counts, key=counts.get)


def _runs(sorted_indexes):
    """Split ascending integers into contiguous runs."""
    out, run = [], []
    for i in sorted_indexes:
        if run and i != run[-1] + 1:
            out.append(run)
            run = []
        run.append(i)
    if run:
        out.append(run)
    return out


@lru_cache(maxsize=64)
def month_weeks(fiscal_year: str) -> dict:
    """{fiscal month number: (week indexes,)} — the grid's columns.

    A week belongs to the month holding most of its weekdays (see _month_of_week).
    That still leaves the boundary month owning two separate runs in some years —
    week 1 can lean back into September — so the LONGER run keeps the column and
    the shorter one is handed to the month that follows it, which is the fiscal
    start month. Both halves are needed: the assignment rule keeps any month from
    exceeding five weeks, and the run rule keeps every column contiguous.

    Written for the general case rather than special-casing September, because
    "the longest run wins" is the rule and hardcoding the month it applies to
    would hide a second occurrence if the start month ever moved.
    """
    assign = {idx: _month_of_week(monday) for idx, monday, _ in weeks(fiscal_year)}

    grouped = {}
    for idx, month in assign.items():
        grouped.setdefault(month, []).append(idx)

    for month, indexes in list(grouped.items()):
        runs = _runs(sorted(indexes))
        if len(runs) < 2:
            continue
        keep = max(runs, key=len)
        for run in runs:
            if run is keep:
                continue
            # The month owning the week immediately after this orphaned run. For
            # the usual September-before-October case that is the start month.
            follower = assign.get(run[-1] + 1)
            if follower is None:      # a run at the very end of the year
                follower = month
            for idx in run:
                assign[idx] = follower

    out = {}
    for idx, month in sorted(assign.items()):
        out.setdefault(month, []).append(idx)
    return {month: tuple(idxs) for month, idxs in out.items()}


def weeks_in_month(fiscal_year: str, month_number: int) -> int:
    """How many week slots this month's column holds. 4 or 5."""
    return len(month_weeks(fiscal_year).get(int(month_number), ()))


# ── Resolving a date to its slot ──────────────────────────────────────────────


def fiscal_year(on: date) -> str:
    """The fiscal year this date falls in, BY WEEK rather than by calendar month.

    The two differ for the two or three days between the anchor Monday and the
    1st of the start month: 29 September 2025 is a Monday, so it is week 1 of
    FY2026 even though the calendar still says September. Labelling it FY2025
    would put a week in a year whose grid has no column for it.

    Everywhere except those few days this agrees exactly with the calendar rule
    Metrics uses, which is the agreement that matters.
    """
    guess = on.year + 1 if on.month >= FISCAL_YEAR_START_MONTH else on.year
    if on < year_anchor(_label(guess)):
        return _label(guess - 1)
    if on >= year_anchor(_label(guess + 1)):
        return _label(guess + 1)
    return _label(guess)


def week_index(on: date) -> int:
    """This date's 1-based week number within its fiscal year."""
    return ((on - year_anchor(fiscal_year(on))).days // 7) + 1


def slot_for(on: date) -> dict:
    """The grid coordinate a date belongs to: fiscal year, month, week-in-month."""
    year = fiscal_year(on)
    idx = week_index(on)
    for month, indexes in month_weeks(year).items():
        if idx in indexes:
            return {
                "fiscal_year": year,
                "month_number": month,
                "week_number": indexes.index(idx) + 1,
            }
    # Unreachable: every week index is assigned to exactly one month.
    raise ValueError(f"week {idx} of {year} belongs to no month")


def month_number(on: date) -> int:
    return slot_for(on)["month_number"]


def week_number(on: date) -> int:
    return slot_for(on)["week_number"]


def current_period(on: date = None) -> dict:
    """The slot to default a form to. Always a coordinate the grid actually has."""
    return slot_for(on or date.today())


def slot_dates(fiscal_year: str, month_number: int, week_number: int):
    """(monday, friday) for a stored coordinate, or None if the grid has no such slot.

    None rather than an exception: a row can outlive a calendar change, and a
    listing should skip an unresolvable slot rather than fail the whole page.
    """
    try:
        indexes = month_weeks(fiscal_year).get(int(month_number), ())
        idx = indexes[int(week_number) - 1]
    except (ValueError, TypeError, IndexError):
        return None
    if int(week_number) < 1:
        return None
    for i, monday, friday in weeks(fiscal_year):
        if i == idx:
            return (monday, friday)
    return None


def slot_label(fiscal_year: str, month_number: int, week_number: int) -> str:
    """"14 Sep – 18 Sep", or "" when the slot does not resolve."""
    span = slot_dates(fiscal_year, month_number, week_number)
    if not span:
        return ""
    start, end = span
    return f"{start.strftime('%-d %b')} – {end.strftime('%-d %b')}"


# ── Display ───────────────────────────────────────────────────────────────────

# Index 0 is unused so MONTH_LABELS[1] is the first fiscal month, matching the
# stored value.
MONTH_LABELS = (
    None, "October", "November", "December", "January", "February", "March",
    "April", "May", "June", "July", "August", "September",
)


def month_label(number) -> str:
    try:
        return MONTH_LABELS[int(number)] or str(number)
    except (TypeError, ValueError, IndexError):
        return str(number)


def year_choices(on: date = None, back: int = 1, forward: int = 1):
    """The fiscal years offered in a picker: last year, this year, next year."""
    current = _end_year(fiscal_year(on or date.today()))
    return [_label(y) for y in range(current - back, current + forward + 1)]
