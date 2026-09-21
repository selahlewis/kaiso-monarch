"""
monarch.queries.vacation — absence, on the same grid as hours and counted as none
of it.

VACATION IS NOT WORK, AND NOT A WORK ITEM. It is not one of the KPIs and must not
become one; it has no project, no assignment and nobody to deliver it. It borrows
only the SHAPE of the hours grid — (fiscal_year, month, week) — because that is
how the unit already thinks about a working year.

NOTHING HERE TOUCHES monarch_hours, and nothing in monarch.queries.projects or
monarch.queries.records touches monarch_vacation. That separation is the whole
design: there are no utilisation rollups in Monarch yet, so this is a rule being
encoded before there is anything to fix rather than a bug being repaired
afterwards. A test asserts a vacation row contributes nothing to an hours total.

PROVISIONING RATHER THAN CREATION. Nobody should have to create their own leave
row before recording leave, so the grid is ensured on read: every active member
of every Monarch-enabled team gets a row set for the year being viewed. It is
idempotent and cheap enough to run on every request — see `provision`.
"""

from datetime import date

from monarch.db import monarch_conn
from monarch.queries import identity, team_config


def enabled_team_ids() -> list:
    """Teams Monarch is switched on for. Provisioning is scoped to these.

    A team with no service flag has no queue and no delivery work in Monarch, so
    filling its people's leave grid would be inventing rows nobody asked for.
    """
    return [tid for tid, row in team_config.all_config().items()
            if row.get("enabled") and row.get("service_flag")]


def provision(fiscal_year: str, team_ids=None, members=None) -> int:
    """Ensure a row set exists for every active member of every enabled team.

    IDEMPOTENT and cheap enough to run on every request. In the steady state it
    costs ONE select: the users who already hold rows for this year are read in a
    single query and skipped, so a page load after the first inserts nothing and
    issues no writes at all.

    EVERY ACTIVE MEMBER REGARDLESS OF ROLE, including team leads and system admins
    who have a team. The predecessor restricted this to two job roles, but that
    rule was about who appears in utilisation reporting, not about who takes
    leave. Leads take leave.

    THE SLOTS COME FROM THE CALENDAR, not from a fixed 12x5. A month holds three,
    four or five weeks depending on the year (monarch.fiscal.month_weeks), and
    provisioning a flat sixty rows would create cells that resolve to no dates —
    invisible in the grid, unresolvable in the upcoming list, and wrong in a
    COUNT. Rows are created with hours = 0: a zero row means "this person has a
    grid", not "this person is away".

    Someone who joins a team mid-year is provisioned on the next page load. A
    person who somehow holds a PARTIAL set is not topped up — they are treated as
    provisioned. That only arises if the calendar itself changes under existing
    rows, which is the deferred week-count override in monarch.fiscal.
    """
    from monarch import fiscal

    teams = list(team_ids) if team_ids is not None else enabled_team_ids()
    if not teams:
        return 0

    # Members come from the KAISO database and rows go into Monarch's, so this
    # cannot be one statement — different databases.
    #
    # `members` is an injection point for tests, which have Monarch's database but
    # not Metrics'. Production never passes it; identity.team_members is the one
    # source, and it is what filters to ACTIVE accounts.
    if members is not None:
        wanted = [(u, t) for u, t in members if t in teams]
    else:
        # TEMPORARY (simulated users), removed with monarch/sim.py. A no-op unless
        # the harness is switched on — without it a simulated account has no grid
        # of its own, and "a member records their own leave" is the one path the
        # harness exists to exercise.
        from monarch import sim

        wanted = [(m["id"], team_id)
                  for team_id in teams
                  for m in sim.merge_team_members(identity.team_members(team_id), team_id)]
    if not wanted:
        return 0

    slots = [(month, week)
             for month, indexes in sorted(fiscal.month_weeks(fiscal_year).items())
             for week in range(1, len(indexes) + 1)]
    if not slots:
        return 0

    with monarch_conn() as conn:
        held = {r["user_id"] for r in conn.execute(
            "SELECT DISTINCT user_id FROM monarch_vacation WHERE fiscal_year = ?",
            (fiscal_year,),
        ).fetchall()}

        missing = [(u, t) for u, t in wanted if u not in held]
        if not missing:
            return 0

        created = 0
        for user_id, team_id in missing:
            values = ",".join("(?,?,?,?,?,0)" for _ in slots)
            params = []
            for month, week in slots:
                params += [user_id, team_id, fiscal_year, month, week]
            cur = conn.execute(
                f"""INSERT INTO monarch_vacation
                        (user_id, team_id, fiscal_year, month_number, week_number, hours)
                    VALUES {values}
                    ON CONFLICT (user_id, fiscal_year, month_number, week_number)
                    DO NOTHING""",
                params,
            )
            created += max(cur.rowcount, 0)
    return created


def for_user(user_id, fiscal_year):
    """One person's grid for a year, as a list of rows."""
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM monarch_vacation
               WHERE user_id = ? AND fiscal_year = ?
               ORDER BY month_number, week_number""",
            (user_id, fiscal_year),
        ).fetchall()
        return [dict(r) for r in rows]


def for_team(team_id, fiscal_year):
    """A whole team's grid. The Team Lead's view, and the point of the feature:
    you cannot sensibly assign a resource without knowing who is away."""
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM monarch_vacation
               WHERE team_id = ? AND fiscal_year = ?
               ORDER BY user_id, month_number, week_number""",
            (team_id, fiscal_year),
        ).fetchall()
        return [dict(r) for r in rows]


def get(vacation_id):
    with monarch_conn() as conn:
        row = conn.execute(
            "SELECT * FROM monarch_vacation WHERE id = ?", (vacation_id,)
        ).fetchone()
        return dict(row) if row else None


def get_slot(user_id, fiscal_year, month_number, week_number):
    """One cell, by its grid coordinate rather than its id."""
    with monarch_conn() as conn:
        row = conn.execute(
            """SELECT * FROM monarch_vacation
               WHERE user_id = ? AND fiscal_year = ?
                 AND month_number = ? AND week_number = ?""",
            (user_id, fiscal_year, month_number, week_number),
        ).fetchone()
        return dict(row) if row else None


def set_hours(user_id, team_id, fiscal_year, month_number, week_number, hours):
    """Upsert one cell. Re-entering a week REPLACES it rather than adding to it.

    team_id is written on insert so a row provisioned for one team keeps its own
    team even if the person later moves — the same reasoning as
    monarch_projects.team_id on a local item. Deliberately NOT updated on conflict: the leave
    was taken while they were on that team.
    """
    with monarch_conn() as conn:
        conn.execute(
            """INSERT INTO monarch_vacation
                   (user_id, team_id, fiscal_year, month_number, week_number, hours)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT (user_id, fiscal_year, month_number, week_number)
               DO UPDATE SET hours = EXCLUDED.hours, updated_at = NOW()""",
            (user_id, team_id, fiscal_year, month_number, week_number, hours),
        )


def total_for_user(user_id, fiscal_year):
    with monarch_conn() as conn:
        row = conn.execute(
            """SELECT COALESCE(SUM(hours), 0) AS total FROM monarch_vacation
               WHERE user_id = ? AND fiscal_year = ?""",
            (user_id, fiscal_year),
        ).fetchone()
        return row["total"] if row else 0


def upcoming(rows, on: date = None, limit: int = 25):
    """Leave that has not yet passed, soonest first.

    UPCOMING MEANS CALENDAR TIME, NOT ROW ORDER. Each row's (month, week) is
    resolved to real dates through monarch.fiscal; a week whose FRIDAY is already
    behind us is not upcoming, and a week we are in the middle of is.

    Pure — it filters rows the caller already read, so the sort and the date
    arithmetic stay testable without a database. Rows with hours = 0 are skipped:
    those are the provisioned empties, not absences. A row whose slot does not
    resolve is skipped rather than raising, so one bad coordinate cannot take the
    page down.
    """
    from monarch import fiscal

    today = on or date.today()
    out = []
    for row in rows:
        if not row.get("hours") or float(row["hours"]) <= 0:
            continue
        span = fiscal.slot_dates(row["fiscal_year"], row["month_number"], row["week_number"])
        if not span:
            continue
        start, end = span
        if end < today:
            continue
        out.append({**row, "starts_on": start, "ends_on": end,
                    "label": fiscal.slot_label(row["fiscal_year"],
                                               row["month_number"], row["week_number"])})
    out.sort(key=lambda r: (r["starts_on"], r["user_id"]))
    return out[:limit]
