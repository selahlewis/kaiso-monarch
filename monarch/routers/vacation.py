"""
monarch.routers.vacation — recording leave.

FOLLOWS monarch.routers.records AND .projects, which set the shape: every POST
re-reads its subject from the database, re-checks permission against the freshly
read row, and validates its own input. A form is not an authorization — the grid
renders a cell per person, but the POST carries a user id like any other string.

ONE WRITE PATH, because there is only one thing to do: set the hours in a cell.
There is no create (rows are provisioned — see monarch.queries.vacation) and no
delete (a week with nobody away is a zero, not a missing row).

NOTHING HERE TOUCHES monarch_hours. Vacation is absence and must never reach a
work total; the separation is structural, and a test asserts it.
"""

import math

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import RedirectResponse

from monarch import auth, csrf, fiscal, session
from monarch.queries import audit, vacation

router = APIRouter()


def _back(fiscal_year=None, team=None, note=None):
    url = "/vacation"
    params = []
    if fiscal_year:
        params.append(f"year={fiscal_year}")
    if team:
        params.append(f"team={team}")
    if note:
        params.append(f"note={note}")
    if params:
        url = f"{url}?{'&'.join(params)}"
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/vacation", include_in_schema=False)
async def set_vacation(
    request: Request,
    user_id: int = Form(0),
    fiscal_year: str = Form(""),
    month_number: int = Form(0),
    week_number: int = Form(0),
    hours: float = Form(0.0),
    team: str = Form(""),
):
    """Set one cell of one person's leave grid.

    THE SUBJECT IS THE ROW, NOT THE FORM. The posted user_id names whose grid is
    being written; the row is read back from the database and the permission
    check runs against THAT, so a member cannot write a colleague's cell by
    editing a hidden field, and a lead cannot write another team's.
    """
    actor = session.current_user(request)
    if not actor:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if not await csrf.validate_request(request):
        return _back(fiscal_year, team, note="invalid")

    # THE WHOLE COORDINATE, exactly as the hours paths validate it. fiscal_year is
    # TEXT with no constraint behind it and is part of the unique key, so a blank
    # one writes a row that upserts against nothing and shows under no year.
    #
    # `not math.isfinite(hours)` before the range test: NaN compares false against
    # every bound, so `hours < 0` alone waves it through, and PostgreSQL orders
    # numeric NaN ABOVE all values so CHECK (hours >= 0) accepts it too.
    if (not fiscal.is_valid_fiscal_year(fiscal_year)
            or not (1 <= month_number <= 12)
            or not (1 <= week_number <= 5)
            or not math.isfinite(hours)
            or hours < 0):
        return _back(fiscal_year, team, note="invalid")

    # The slot must exist in this year's calendar. A month holds three to five
    # weeks depending on the year, so week 5 of a four-week month is a coordinate
    # that resolves to no dates and would sit in the grid forever, invisible.
    if not fiscal.slot_dates(fiscal_year, month_number, week_number):
        return _back(fiscal_year, team, note="invalid")

    row = vacation.get_slot(user_id, fiscal_year, month_number, week_number)
    if not row:
        # Not provisioned. Same refusal as "not yours", so the two cannot be told
        # apart by watching responses.
        return _back(fiscal_year, team, note="notfound")
    if not auth.can_edit_vacation(actor, row):
        return _back(fiscal_year, team, note="notfound")

    try:
        vacation.set_hours(row["user_id"], row["team_id"], fiscal_year,
                           month_number, week_number, hours)
    except Exception:
        return _back(fiscal_year, team, note="failed")

    # Audited like every other write. `entity` is its own value rather than
    # reusing an hours one: a change to somebody's leave is not a change to
    # anybody's work, and the change log must not read as though it were.
    audit.log(actor, entity="vacation", action="set", record_id=row["user_id"],
              record_label=None,
              detail=f"{fiscal_year} M{month_number:02d} W{week_number} = {hours}")
    return _back(fiscal_year, team, note="saved")
