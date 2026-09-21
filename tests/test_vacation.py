"""Vacation: the fiscal calendar it sits on, the permission rule, and the
guarantee that it is never counted as work.

Three tiers. The calendar is pure arithmetic and always runs. The permission
predicates need no database. The grid guarantees — the unique coordinate, the
provisioning, the separation from monarch_hours — carry the `postgres` marker,
because a UNIQUE constraint asserted only in Python is not a constraint.
"""

from datetime import date, timedelta

import pytest

from monarch import auth, config, fiscal
from monarch.queries import vacation

MEMBER = {"id": 6, "role": "member", "team_id": 1}
PEER = {"id": 7, "role": "member", "team_id": 1}
LEAD = {"id": 8, "role": "management", "team_id": 1}
OTHER_LEAD = {"id": 9, "role": "management", "team_id": 2}
ADMIN = {"id": 1, "role": "system_admin", "team_id": None}

ROW = {"user_id": 6, "team_id": 1}


# ── The fiscal calendar ───────────────────────────────────────────────────────


def test_week_one_starts_the_monday_on_or_before_the_first_of_october():
    """Not the 1st itself. 1 October 2025 is a Wednesday, so FY2026 opens on the
    Monday before it."""
    anchor = fiscal.year_anchor("FY2026")
    assert anchor == date(2025, 9, 29)
    assert anchor.weekday() == 0
    assert anchor <= date(2025, 10, 1)
    assert (date(2025, 10, 1) - anchor).days < 7


def test_the_anchor_is_the_first_itself_when_it_falls_on_a_monday():
    """1 October 2018 is a Monday; nothing should be pulled back into September."""
    assert fiscal.year_anchor("FY2019") == date(2018, 10, 1)


def test_the_start_month_is_configuration_not_a_literal():
    assert config.FISCAL_YEAR_START_MONTH == 10
    assert fiscal.FISCAL_YEAR_START_MONTH is config.FISCAL_YEAR_START_MONTH


def test_week_counts_are_computed_and_both_52_and_53_arise():
    """NOT HARDCODED. The count is anchor-to-anchor, which is the only way the
    occasional 53rd week appears at all."""
    counts = {fiscal.week_count(f"FY{y}") for y in range(1990, 2100)}
    assert counts == {52, 53}, counts
    assert fiscal.week_count("FY2024") == 53
    assert fiscal.week_count("FY2026") == 52


def test_a_54_week_year_is_arithmetically_impossible_here():
    """THE SPEC ASKED FOR 54 AND IT CANNOT HAPPEN, which is worth pinning rather
    than leaving as a surprise.

    Consecutive 1-Octobers are 365 or 366 days apart and the anchor is pulled back
    by the weekday of each, so successive anchors always land 364 or 371 days
    apart — 52 or 53 weeks, never 54. A 54-week year would need a different
    anchoring rule, and if the unit ever reports one it will be the deferred
    week-count override described in monarch.fiscal, not this formula.
    """
    gaps = {(fiscal.year_anchor(f"FY{y + 1}") - fiscal.year_anchor(f"FY{y}")).days
            for y in range(1990, 2100)}
    assert gaps == {364, 371}
    assert 54 not in {fiscal.week_count(f"FY{y}") for y in range(1901, 2200)}


def test_the_boundary_month_appears_twice_and_the_longer_run_wins():
    """FY2021 is a year where it happens: week 1 (28 Sep – 2 Oct 2020) has three of
    its five weekdays in September, so September owns week 1 AND the closing weeks.

    One column per month name, so the longer run keeps September and the orphan is
    handed to the month that follows it — the fiscal start month.

    FY2026 is deliberately checked too, as the case where it does NOT arise: week 1
    there leans into October on its own, so September is contiguous from the start
    and nothing needs moving.
    """
    raw = {}
    for idx, monday, _ in fiscal.weeks("FY2021"):
        raw.setdefault(fiscal._month_of_week(monday), []).append(idx)
    assert raw[12][0] == 1 and len(raw[12]) > 2, raw[12]      # split, before the rule

    resolved = fiscal.month_weeks("FY2021")
    assert resolved[12] == (49, 50, 51, 52)                   # the longer run kept it
    assert resolved[1][0] == 1                                # orphan went to October
    assert 1 not in resolved[12]
    assert len(resolved[1]) == 5                              # and October holds five, not six

    # The year where the boundary does not split at all.
    assert fiscal.month_weeks("FY2026")[12] == (49, 50, 51, 52)
    assert fiscal.month_weeks("FY2026")[1][0] == 1


def test_every_month_column_is_one_contiguous_run_covering_the_whole_year():
    for y in (2021, 2024, 2026, 2030):
        fy = f"FY{y}"
        mw = fiscal.month_weeks(fy)
        assert set(mw) == set(range(1, 13)), fy
        seen = []
        for idxs in mw.values():
            assert list(idxs) == list(range(idxs[0], idxs[0] + len(idxs))), (fy, idxs)
            seen += list(idxs)
        assert sorted(seen) == list(range(1, fiscal.week_count(fy) + 1)), fy


def test_no_month_ever_exceeds_the_five_weeks_the_check_constraint_allows():
    """The schema caps week_number at 5. A month holding six would be unstorable,
    and it is what the Monday-of-the-week assignment produced before weeks were
    attributed by where most of their weekdays fall."""
    for y in range(1990, 2100):
        for month, idxs in fiscal.month_weeks(f"FY{y}").items():
            assert 1 <= len(idxs) <= 5, (y, month, len(idxs))


def test_a_slot_resolves_to_real_monday_to_friday_dates():
    start, end = fiscal.slot_dates("FY2026", 1, 1)
    assert (start, end) == (date(2025, 9, 29), date(2025, 10, 3))
    assert start.weekday() == 0 and end.weekday() == 4
    assert fiscal.slot_label("FY2026", 12, 2) == "7 Sep – 11 Sep"
    # September's first week straddles the month end — it is still September's,
    # because four of its five weekdays fall there.
    assert fiscal.slot_label("FY2026", 12, 1) == "31 Aug – 4 Sep"


def test_a_slot_the_calendar_does_not_have_resolves_to_nothing():
    """November 2025 holds four weeks, so week 5 is not a coordinate. None rather
    than an exception: a listing should skip it, not fail the page."""
    assert fiscal.weeks_in_month("FY2026", 2) == 4
    assert fiscal.slot_dates("FY2026", 2, 5) is None
    assert fiscal.slot_label("FY2026", 2, 5) == ""
    assert fiscal.slot_dates("FY2026", 99, 1) is None


def test_a_date_in_the_boundary_week_belongs_to_the_year_whose_grid_holds_it():
    """29 September 2025 is a Monday and therefore week 1 of FY2026, even though
    the calendar month still says September. Labelling it FY2025 would file a week
    into a year with no column for it."""
    assert fiscal.fiscal_year(date(2025, 9, 29)) == "FY2026"
    assert fiscal.fiscal_year(date(2025, 9, 26)) == "FY2025"
    assert fiscal.fiscal_year(date(2026, 1, 15)) == "FY2026"
    slot = fiscal.slot_for(date(2025, 9, 29))
    assert slot == {"fiscal_year": "FY2026", "month_number": 1, "week_number": 1}


def test_current_period_is_always_a_slot_the_grid_actually_has():
    for offset in range(0, 400, 7):
        on = date(2025, 9, 1) + timedelta(days=offset)
        p = fiscal.current_period(on)
        assert fiscal.slot_dates(p["fiscal_year"], p["month_number"], p["week_number"]), (on, p)


# ── Permissions ───────────────────────────────────────────────────────────────


def test_a_member_edits_their_own_leave_and_not_a_colleagues():
    assert auth.can_edit_vacation(MEMBER, ROW)
    assert not auth.can_edit_vacation(PEER, ROW)


def test_a_team_lead_edits_their_own_teams_leave_and_not_another_teams():
    """Deliberately wider than hours: a lead correcting the week somebody is away
    is fixing the schedule they plan against, not speaking for them."""
    assert auth.can_edit_vacation(LEAD, ROW)
    assert not auth.can_edit_vacation(OTHER_LEAD, ROW)


def test_an_administrator_edits_across_teams():
    assert auth.can_edit_vacation(ADMIN, ROW)
    assert auth.can_edit_vacation(ADMIN, {"user_id": 99, "team_id": 7})


def test_leave_is_not_the_hours_rule():
    """can_enter_hours is assignees-only and refuses the lead. The two must not be
    confused, so this pins that they disagree on the same person."""
    assert not auth.can_enter_hours(LEAD, {"team_id": 1}, [6])
    assert auth.can_edit_vacation(LEAD, ROW)


# ── Upcoming ──────────────────────────────────────────────────────────────────


def _row(month, week, hours=8, user_id=6):
    return {"user_id": user_id, "team_id": 1, "fiscal_year": "FY2026",
            "month_number": month, "week_number": week, "hours": hours}


def test_a_past_week_is_not_upcoming_and_the_current_one_is():
    """UPCOMING MEANS CALENDAR TIME, not row order. A week whose Friday has passed
    is behind us; a week we are in the middle of is not."""
    past = _row(1, 1)                       # 29 Sep – 3 Oct 2025
    future = _row(12, 2)                    # 14 Sep – 18 Sep 2026
    on = date(2026, 1, 15)
    got = vacation.upcoming([past, future], on=on)
    assert [r["month_number"] for r in got] == [12]

    # Standing inside the past row's own week, it is still upcoming.
    inside = vacation.upcoming([past], on=date(2025, 10, 1))
    assert len(inside) == 1
    assert inside[0]["label"] == "29 Sep – 3 Oct"


def test_upcoming_is_sorted_soonest_first():
    rows = [_row(12, 2), _row(6, 1), _row(9, 1)]
    got = vacation.upcoming(rows, on=date(2025, 10, 1))
    assert [r["starts_on"] for r in got] == sorted(r["starts_on"] for r in got)


def test_provisioned_empties_and_unresolvable_slots_are_not_upcoming():
    """A zero row means "this person has a grid", not "this person is away"."""
    assert vacation.upcoming([_row(6, 1, hours=0)], on=date(2025, 10, 1)) == []
    assert vacation.upcoming([_row(2, 5)], on=date(2025, 10, 1)) == []   # no such slot


# ── Schema and provisioning ───────────────────────────────────────────────────


@pytest.fixture
def clean_vacation(migrated_db):
    from monarch.db import monarch_conn

    def wipe():
        with monarch_conn() as conn:
            conn.execute("DELETE FROM monarch_vacation")
            conn.execute("DELETE FROM monarch_hours")

    wipe()
    yield
    wipe()


@pytest.mark.postgres
def test_the_unique_coordinate_updates_in_place(clean_vacation):
    vacation.set_hours(6, 1, "FY2026", 3, 2, 8)
    vacation.set_hours(6, 1, "FY2026", 3, 2, 16)
    rows = vacation.for_user(6, "FY2026")
    assert len(rows) == 1
    assert float(rows[0]["hours"]) == 16.0


@pytest.mark.postgres
def test_two_people_hold_the_same_slot_independently(clean_vacation):
    vacation.set_hours(6, 1, "FY2026", 3, 2, 8)
    vacation.set_hours(7, 1, "FY2026", 3, 2, 8)
    assert len(vacation.for_team(1, "FY2026")) == 2


@pytest.mark.postgres
def test_provisioning_is_idempotent(clean_vacation):
    """Safe to run on every request: the second call inserts nothing."""
    first = vacation.provision("FY2026", team_ids=[1], members=[(6, 1), (7, 1)])
    second = vacation.provision("FY2026", team_ids=[1], members=[(6, 1), (7, 1)])
    assert first > 0
    assert second == 0
    assert len(vacation.for_team(1, "FY2026")) == first


@pytest.mark.postgres
def test_provisioning_creates_exactly_the_calendars_slots(clean_vacation):
    """Not a flat twelve-by-five. A month holds three to five weeks, and a row for
    a slot the year does not have would resolve to no dates and sit invisible."""
    vacation.provision("FY2026", team_ids=[1], members=[(6, 1), (7, 1)])
    rows = vacation.for_team(1, "FY2026")
    per_person = {}
    for r in rows:
        per_person.setdefault(r["user_id"], []).append((r["month_number"], r["week_number"]))
    for user_id, slots in per_person.items():
        assert len(slots) == fiscal.week_count("FY2026"), user_id
        for month, week in slots:
            assert fiscal.slot_dates("FY2026", month, week), (month, week)


@pytest.mark.postgres
def test_provisioning_covers_only_monarch_enabled_teams(clean_vacation):
    """A team with no service flag has no delivery work in Monarch, so filling its
    people's grid would be inventing rows nobody asked for."""
    assert vacation.provision("FY2026", team_ids=[], members=[(6, 1)]) == 0
    assert vacation.for_team(1, "FY2026") == []
    # A member of a team that is not in the enabled list is skipped even when the
    # caller hands them over.
    assert vacation.provision("FY2026", team_ids=[1], members=[(6, 2)]) == 0
    assert vacation.for_team(2, "FY2026") == []


def test_provisioning_reaches_only_active_accounts():
    """ACTIVE MEMBERS ONLY, and the filter lives in exactly one place.

    provision() does not filter by is_active itself — it delegates to
    identity.team_members, which is the single read of the users table and is
    where the condition belongs. Asserted against the source because the two
    databases cannot be joined, so there is nothing to assert against in SQL from
    here.
    """
    import inspect

    from monarch.queries import identity

    source = inspect.getsource(identity.team_members)
    assert "is_active" in source
    assert "team_id = ?" in source
    assert "identity.team_members" in inspect.getsource(vacation.provision)


@pytest.mark.postgres
def test_enabled_team_ids_skips_unconfigured_and_switched_off_teams(clean_vacation):
    """Monarch-enabled means a service flag AND the switch on. A team with neither
    has no delivery work here, so filling its people's grid invents rows."""
    from monarch.queries import team_config

    team_config.upsert(1, "svc_tech_advisory", enabled=True)
    team_config.upsert(2, "svc_business_advisory", enabled=False)
    ids = vacation.enabled_team_ids()
    assert 1 in ids
    assert 2 not in ids
    assert 99 not in ids            # never configured at all


@pytest.mark.postgres
def test_vacation_contributes_nothing_to_any_hours_total(clean_vacation):
    """THE RULE THIS FEATURE EXISTS TO KEEP. Vacation shares the grid's shape and
    none of its meaning: it is absence, the opposite of billable work, and must
    never reach a utilisation figure or a KPI rollup.

    There are no such rollups yet, which is exactly why this is pinned now — it is
    a rule being encoded before there is anything to break, rather than a bug
    repaired afterwards. The separation is structural: a query over monarch_hours
    cannot see a vacation row, because it is not in that table.
    """
    from monarch.db import monarch_conn
    from monarch.queries import projects

    project_id = projects.pick_up(
        {"suitecrm_id": "crm-vac", "name": "Something billable"}, team_id=1)
    projects.log_hours(project_id, 6, "FY2026", 3, 2, 10)
    vacation.set_hours(6, 1, "FY2026", 3, 2, 40)

    assert float(projects.total_hours(project_id)) == 10.0
    with monarch_conn() as conn:
        total = conn.execute("SELECT COALESCE(SUM(hours),0) AS t FROM monarch_hours").fetchone()
        assert float(total["t"]) == 10.0
        cols = conn.execute(
            """SELECT count(*) AS n FROM information_schema.columns
               WHERE table_name = 'monarch_hours' AND column_name LIKE '%vacation%'"""
        ).fetchone()
        assert cols["n"] == 0
    assert float(vacation.total_for_user(6, "FY2026")) == 40.0
    projects.soft_delete(project_id, deleted_by=8)
