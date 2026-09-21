"""The delivery domain: pick-up, assignment, hours and the three gates.

Two halves. The permission predicates and the
vocabulary need no database and always run. The schema guarantees — the
assignment cap, the grid upsert, the snapshot — carry the `postgres` marker,
because a UNIQUE constraint asserted only in Python is not a constraint.
"""

import inspect

import pytest

from monarch import auth
from monarch.queries import projects, proposals

MEMBER = {"id": 6, "role": "member", "team_id": 1}
OTHER_MEMBER = {"id": 7, "role": "member", "team_id": 1}
LEAD = {"id": 8, "role": "management", "team_id": 1}
OTHER_LEAD = {"id": 9, "role": "management", "team_id": 2}
ADMIN = {"id": 1, "role": "system_admin", "team_id": None}
EXEC = {"id": 10, "role": "executive", "team_id": 1}

PROJECT = {"id": 100, "team_id": 1, "name": "Ministry portal"}


# ── Vocabulary ────────────────────────────────────────────────────────────────


def test_every_delivery_status_has_a_label():
    """A status with no label renders as its raw key in the picker."""
    for status in projects.DELIVERY_STATUSES:
        assert projects.DELIVERY_STATUS_LABELS.get(status), status


def test_delivery_statuses_match_the_check_constraint():
    """Migration 0001 spells this list in SQL. Two statements, one vocabulary."""
    assert set(projects.DELIVERY_STATUSES) == {
        "queued", "assigned", "in_progress", "complete", "on_hold",
    }


def test_hours_no_longer_carry_a_kpi():
    """THE HIERARCHY INVERTED. An hour used to be filed under one module via
    monarch_hours.category; KPI attribution now belongs to the work item, so the
    same hour counts toward every KPI attached to it without being duplicated and
    without a caller choosing one. Migration 0005 dropped the column."""
    assert not hasattr(projects, "CATEGORY")
    assert "category" not in inspect.getsource(projects.log_hours)


def test_there_are_exactly_two_seats_and_an_uncapped_third_role():
    """THE CAP MOVED, it did not go. Until 0008 it was a table-wide
    UNIQUE (project_id, role), so a third role name would silently have lifted a
    CRM engagement from two people to three. It is now a PARTIAL unique index
    over the two named seats, and `contributor` sits outside it — uncapped on
    purpose, because a workshop the whole team attends has no primary.
    """
    assert projects.SEAT_ROLES == ("primary", "secondary")
    assert projects.CONTRIBUTOR == "contributor"
    assert projects.ASSIGNMENT_ROLES == ("primary", "secondary", "contributor")
    for role in projects.ASSIGNMENT_ROLES:
        assert projects.ASSIGNMENT_ROLE_LABELS.get(role), role


def test_unknown_status_and_role_are_refused_by_name():
    with pytest.raises(ValueError, match="delivery status"):
        projects._check_status("archived")
    with pytest.raises(ValueError, match="assignment role"):
        projects._check_role("reviewer")


# ── The three gates ───────────────────────────────────────────────────────────
# hours < notes < manage. They are not interchangeable and the gaps are the point.


def test_only_assignees_may_log_hours():
    """Not the Team Lead. Hours are an assertion by the person who did the work."""
    assert auth.can_enter_hours(MEMBER, PROJECT, [6, 7])
    assert not auth.can_enter_hours(LEAD, PROJECT, [6, 7])
    assert not auth.can_enter_hours(OTHER_MEMBER, PROJECT, [6])


def test_notes_are_wider_than_hours_and_include_the_lead():
    """"Client pushed kickoff" is the lead's to write, and every note is attributed."""
    assert auth.can_note_on_project(MEMBER, PROJECT, [6])
    assert auth.can_note_on_project(LEAD, PROJECT, [6])
    assert not auth.can_note_on_project(OTHER_MEMBER, PROJECT, [6])


def test_managing_is_the_lead_and_the_admin_only():
    assert auth.can_manage_project(LEAD, PROJECT)
    assert auth.can_manage_project(ADMIN, PROJECT)
    assert not auth.can_manage_project(MEMBER, PROJECT)
    assert not auth.can_manage_project(EXEC, PROJECT)


def test_a_lead_of_another_team_manages_nothing_here():
    """Team scope is checked BEFORE leadership: leading a team is not a role that
    travels. A shared engagement means two teams hold separate projects."""
    assert not auth.can_manage_project(OTHER_LEAD, PROJECT)
    assert not auth.can_view_project(OTHER_LEAD, PROJECT)


def test_an_assignee_from_another_team_still_cannot_manage():
    """Assignment grants hours, never the lifecycle."""
    assert auth.can_enter_hours(MEMBER, PROJECT, [6])
    assert not auth.can_manage_project(MEMBER, PROJECT)


# ── Pick-up input ─────────────────────────────────────────────────────────────


def test_a_proposal_with_no_crm_id_cannot_be_picked_up():
    """suitecrm_id is what survives a purge and re-sync. Without it there is
    nothing stable to key on and the project could never re-attach."""
    with pytest.raises(ValueError, match="suitecrm_id"):
        projects.pick_up({"name": "Nameless"}, team_id=1)


def test_a_proposal_with_no_name_cannot_be_picked_up():
    with pytest.raises(ValueError, match="name"):
        projects.pick_up({"suitecrm_id": "abc-123", "name": "  "}, team_id=1)


def test_the_snapshot_is_the_one_the_queue_reads():
    """One tuple drives both the queue SELECT and the pick-up INSERT, so the two
    cannot drift onto different column sets."""
    for field in proposals.SNAPSHOT_FIELDS:
        assert field in ("name", "client", "agency", "proposal_no", "total_cost_ttd",
                         "kickoff_date", "planned_completion_date", "account_manager")


def test_an_unknown_service_flag_never_reaches_sql():
    """The flag is a COLUMN NAME and cannot be parameterised, so it is checked
    against the known set before interpolation."""
    with pytest.raises(ValueError, match="service flag"):
        proposals.is_flagged("abc-123", "svc_not_a_real_service")
    with pytest.raises(ValueError, match="service flag"):
        proposals.is_flagged("abc-123", "1=1; DROP TABLE proposals--")


# ── Schema guarantees ─────────────────────────────────────────────────────────
# These call the query layer, which opens its OWN connection per call — so the
# subject cannot be created on the `conn` fixture's connection, whose INSERT is
# uncommitted and therefore invisible to every subsequent call. It is created
# through the same layer instead, and the table is wiped either side so a
# session-scoped database does not carry rows between tests. Deleting the
# projects is enough: assignments, hours and updates are ON DELETE CASCADE.


@pytest.fixture
def clean_projects(migrated_db):
    from monarch.db import monarch_conn

    def wipe():
        with monarch_conn() as conn:
            conn.execute("DELETE FROM monarch_projects")

    wipe()
    yield
    wipe()


@pytest.fixture
def project(clean_projects):
    return projects.pick_up(
        {"suitecrm_id": "crm-1", "name": "Ministry portal"}, team_id=1)


@pytest.mark.postgres
def test_a_project_caps_at_one_primary_and_one_secondary(project):
    projects.assign(project, user_id=6, role="primary")
    projects.assign(project, user_id=7, role="secondary")
    assert len(projects.assignments_for(project)) == 2

    # Reassigning a seat REPLACES its occupant rather than adding a third.
    projects.assign(project, user_id=11, role="primary")
    rows = projects.assignments_for(project)
    assert len(rows) == 2
    assert {r["user_id"] for r in rows} == {11, 7}


@pytest.mark.postgres
def test_one_person_cannot_hold_both_seats(project):
    """UNIQUE (project_id, user_id). Assigning someone to the other seat MOVES
    them — it must not silently vacate a seat nobody asked to vacate."""
    projects.assign(project, user_id=6, role="secondary")
    projects.assign(project, user_id=6, role="primary")
    rows = projects.assignments_for(project)
    assert len(rows) == 1
    assert rows[0]["role"] == "primary"


@pytest.mark.postgres
def test_assigning_moves_a_queued_project_to_assigned(project):
    assert projects.get(project)["delivery_status"] == "queued"
    projects.assign(project, user_id=6, role="primary")
    assert projects.get(project)["delivery_status"] == "assigned"


@pytest.mark.postgres
def test_assigning_does_not_walk_a_later_status_backwards(project):
    """A second resource joining work already in progress must not reset it."""
    projects.assign(project, user_id=6, role="primary")
    projects.set_status(project, "in_progress")
    projects.assign(project, user_id=7, role="secondary")
    assert projects.get(project)["delivery_status"] == "in_progress"


@pytest.mark.postgres
def test_re_entering_a_week_replaces_that_cell(project):
    """The grid coordinate is a partial unique index, so a correction updates in
    place instead of accumulating a second row and double-counting."""
    projects.log_hours(project, 6, "FY2026", 3, 2, 7.5)
    projects.log_hours(project, 6, "FY2026", 3, 2, 4.0)
    assert len(projects.hours_for(project)) == 1
    assert float(projects.total_hours(project)) == 4.0


@pytest.mark.postgres
def test_two_people_log_the_same_week_independently(project):
    """user_id is part of the grid key: one person's correction is not another's."""
    projects.log_hours(project, 6, "FY2026", 3, 2, 7.5)
    projects.log_hours(project, 7, "FY2026", 3, 2, 3.0)
    assert float(projects.total_hours(project)) == 10.5
    assert projects.hours_by_user(project) == {6: 7.5, 7: 3.0}


@pytest.mark.postgres
def test_hours_rows_carry_no_category_column(project):
    """The column is gone, not merely unused — a leftover would invite a report to
    group by it and silently disagree with the work item's tags."""
    projects.log_hours(project, 6, "FY2026", 3, 2, 7.5)
    assert "category" not in projects.hours_for(project)[0]


@pytest.mark.postgres
def test_unassigning_keeps_the_hours_already_logged(project):
    """An assignment is who may log going forward, not a claim about the past."""
    projects.assign(project, user_id=6, role="primary")
    projects.log_hours(project, 6, "FY2026", 3, 2, 7.5)
    projects.unassign(project, "primary")
    assert projects.assignments_for(project) == []
    assert float(projects.total_hours(project)) == 7.5


@pytest.mark.postgres
def test_soft_delete_hides_the_project_but_keeps_its_hours(project):
    projects.log_hours(project, 6, "FY2026", 3, 2, 7.5)
    projects.soft_delete(project, deleted_by=8, reason="duplicate")
    assert projects.get(project) is None
    assert projects.for_team(1) == []
    # The hours are still there to be audited against.
    assert float(projects.total_hours(project)) == 7.5


@pytest.mark.postgres
def test_pick_up_is_idempotent_per_team(clean_projects):
    """Two leads clicking at once is an ordinary race, not an error."""
    proposal = {"suitecrm_id": "crm-9", "name": "Shared engagement"}
    first = projects.pick_up(proposal, team_id=1)
    second = projects.pick_up(proposal, team_id=1)
    assert first == second


@pytest.mark.postgres
def test_one_proposal_two_teams_is_two_projects(clean_projects):
    """A proposal flagged for both Technical and Business Advisory is one CRM
    record and two independent delivery efforts."""
    proposal = {"suitecrm_id": "crm-9", "name": "Shared engagement"}
    assert projects.pick_up(proposal, team_id=1) != projects.pick_up(proposal, team_id=2)


@pytest.mark.postgres
def test_a_deleted_project_can_be_picked_up_again(clean_projects):
    """The unique index is partial on deleted_at IS NULL, so a soft delete frees
    the proposal rather than blocking it forever."""
    proposal = {"suitecrm_id": "crm-9", "name": "Shared engagement"}
    first = projects.pick_up(proposal, team_id=1)
    projects.soft_delete(first, deleted_by=8)
    assert projects.pick_up(proposal, team_id=1) != first


@pytest.mark.postgres
def test_the_snapshot_is_written_at_pick_up(clean_projects):
    """Not a cache. It is what keeps the project readable after a CRM purge."""
    project_id = projects.pick_up({
        "suitecrm_id": "crm-7", "name": "Registry upgrade", "client": "MoH",
        "proposal_no": "P-2026-014", "total_cost_ttd": 480000,
    }, team_id=1)
    row = projects.get(project_id)
    assert row["client"] == "MoH"
    assert row["proposal_no"] == "P-2026-014"
    assert float(row["total_cost_ttd"]) == 480000.0


@pytest.mark.postgres
def test_for_user_totals_only_that_persons_hours(project):
    """My Work shows what YOU logged. A project total there reads as a personal
    figure and is inflated by whatever the other assignee entered."""
    projects.assign(project, user_id=6, role="primary")
    projects.assign(project, user_id=7, role="secondary")
    projects.log_hours(project, 6, "FY2026", 3, 2, 5.0)
    projects.log_hours(project, 7, "FY2026", 3, 2, 9.0)
    mine = projects.for_user(6)
    assert len(mine) == 1
    assert float(mine[0]["my_hours"]) == 5.0
    assert mine[0]["assignment_role"] == "primary"


@pytest.mark.postgres
def test_updates_are_append_only_and_team_scoped(project):
    projects.add_update(project, 6, "2026-09-14", "Kickoff booked")
    projects.add_update(project, 7, "2026-09-15", "Scope confirmed")
    assert len(projects.updates_for(project)) == 2
    assert len(projects.updates_for_team(1)) == 2
    assert projects.updates_for_team(2) == []
    with pytest.raises(ValueError, match="note"):
        projects.add_update(project, 6, "2026-09-15", "   ")
