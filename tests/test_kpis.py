"""KPIs as tags on work items: the canonical set, and who may change it.

THE PERMISSION SPLIT IS THE POINT OF THIS FILE. A LOCAL work item is somebody
describing their own work. A CRM work item is a real client engagement, and what
it counts toward is a reporting judgement belonging to whoever is accountable for
the team's numbers — not to whoever happens to be assigned to it.

The schema half carries the `postgres` marker: a composite primary key asserted
only in Python is not a constraint.
"""

import pytest

from monarch import auth, kpis as palette
from monarch.queries import kpis, projects

MEMBER = {"id": 6, "role": "member", "team_id": 1}
PEER = {"id": 7, "role": "member", "team_id": 1}
LEAD = {"id": 8, "role": "management", "team_id": 1}
OTHER_LEAD = {"id": 9, "role": "management", "team_id": 2}
ADMIN = {"id": 1, "role": "system_admin", "team_id": None}
EXEC = {"id": 10, "role": "executive", "team_id": 1}
NO_TEAM = {"id": 11, "role": "member", "team_id": None}

LOCAL = {"id": 100, "team_id": 1, "origin": "local", "created_by": 6,
         "crm_proposal_id": None, "name": "SOW for WASA system"}
CRM = {"id": 101, "team_id": 1, "origin": "crm", "created_by": None,
       "crm_proposal_id": "abc-123", "name": "Digital Transformation RoadMap"}


# ── The palette and slug rules (no database) ──────────────────────────────────


def test_the_palette_has_twelve_slots_and_the_check_constraint_agrees():
    """A tone with no stylesheet class renders an unstyled chip, which looks like
    every other unstyled chip. The CHECK in migration 0006 says 1..12 too."""
    import pathlib

    assert palette.TONE_COUNT == 12
    assert set(palette.TONE_COLOURS) == set(range(1, 13))
    mig = (pathlib.Path(__file__).parent.parent / "alembic" / "versions"
           / "0006_editable_kpis.py").read_text()
    assert "tone BETWEEN 1 AND 12" in mig


def test_every_tone_has_a_class_and_its_colours_in_the_stylesheet():
    import pathlib

    css = (pathlib.Path(__file__).parent.parent / "static" / "css" / "monarch.css").read_text()
    for tone, (bg, fg) in palette.TONE_COLOURS.items():
        assert f".kpi-tone-{tone} " in css, tone
        assert bg in css and fg in css, tone


def test_tones_one_to_nine_are_the_original_nine_colours():
    """Seeded onto these tones by migration 0006, so nothing on screen changed on
    the day the set became editable."""
    assert palette.TONE_COLOURS[1] == ("#DBEAFE", "#1D4ED8")    # Technical Advisory
    assert palette.TONE_COLOURS[5] == ("#CCFBF1", "#0F766E")    # Operational Excellence
    assert palette.TONE_COLOURS[9] == ("#E2E8F0", "#475569")    # Collaboration


def test_an_unknown_tone_is_refused_and_never_renders_unstyled():
    with pytest.raises(ValueError, match="palette"):
        palette.check_tone(99)
    with pytest.raises(ValueError):
        palette.check_tone("blue")
    # Rendering falls back to the neutral slot rather than to no class at all.
    assert palette.tone_class(99) == "kpi-tone-9"
    assert palette.tone_class(None) == "kpi-tone-9"


def test_a_slug_is_derived_from_the_label_never_typed():
    """The slug is the primary key and the foreign key attachments carry, so it
    is permanent in a way the label is not."""
    assert palette.slugify("Procurement Support") == "procurement_support"
    assert palette.slugify("  AI & Data!!  ") == "ai_data"
    assert palette.slugify("Service Design 2") == "service_design_2"
    with pytest.raises(ValueError):
        palette.slugify("   ")
    with pytest.raises(ValueError):
        palette.slugify("!!!")


def test_a_retired_chip_is_greyed_rather_than_hidden():
    """Hiding it would silently rewrite what a work item was tagged as."""
    assert "is-retired" not in palette.chip_classes({"tone": 2})
    assert "is-retired" in palette.chip_classes({"tone": 2, "retired_at": "2026-09-16"})
    assert "kpi-tone-2" in palette.chip_classes({"tone": 2, "retired_at": "x"})


def test_who_may_edit_the_vocabulary():
    """Org-wide, so these take no work item and do no team check."""
    assert auth.can_edit_kpi_vocabulary(LEAD)
    assert auth.can_edit_kpi_vocabulary(EXEC)
    assert auth.can_edit_kpi_vocabulary(ADMIN)
    assert not auth.can_edit_kpi_vocabulary(MEMBER)
    assert not auth.can_edit_kpi_vocabulary({"role": "consulting", "team_id": 1})


def test_permanent_deletion_is_narrower_than_retiring():
    """Retiring is reversible and touches no work item. Deleting is neither."""
    assert auth.can_delete_kpi(ADMIN)
    assert not auth.can_delete_kpi(LEAD)
    assert not auth.can_delete_kpi(EXEC)
    assert not auth.can_delete_kpi(MEMBER)


# ── Who may create ────────────────────────────────────────────────────────────


def test_any_team_member_may_create_a_work_item():
    assert auth.can_create_work_item(MEMBER)
    assert auth.can_create_work_item(LEAD)
    assert auth.can_create_work_item(ADMIN) is False or auth.has_team(ADMIN) is False


def test_a_team_less_account_cannot_create_a_work_item():
    """An item is stamped with a team at creation and team-scoped for every read
    after that — the same reason a team-less account has no queue."""
    assert not auth.can_create_work_item(NO_TEAM)


def test_an_executive_cannot_create_a_work_item():
    """Carried over from the rule this replaces: they do not deliver work and do
    not appear in the assignment flow, so a create form would put hours in the
    scorecard against people who log none."""
    assert not auth.can_create_work_item(EXEC)


# ── Who may re-tag ────────────────────────────────────────────────────────────


def test_a_member_can_edit_kpis_on_a_local_item_they_created():
    assert auth.can_edit_kpis(MEMBER, LOCAL)
    assert auth.can_edit_work_item(MEMBER, LOCAL)


def test_a_member_cannot_edit_kpis_on_a_local_item_someone_else_created():
    assert not auth.can_edit_kpis(PEER, LOCAL)


def test_a_member_cannot_edit_kpis_on_a_crm_item_even_on_their_own_team():
    """THE CENTRAL RULE. A Metrics-derived project is a real client engagement and
    what it counts toward is a reporting judgement, not the assignee's call."""
    assert not auth.can_edit_kpis(MEMBER, CRM)
    assert not auth.can_edit_work_item(MEMBER, CRM)


def test_being_assigned_to_a_crm_item_does_not_confer_the_right_to_re_tag_it():
    """Assignment means you log hours against it. It does not mean you decide what
    it counts as — the two are deliberately different gates."""
    assignees = [MEMBER["id"]]
    assert auth.can_enter_hours(MEMBER, CRM, assignees)
    assert not auth.can_edit_kpis(MEMBER, CRM)


def test_a_team_lead_can_edit_kpis_on_both_kinds_for_their_own_team():
    assert auth.can_edit_kpis(LEAD, LOCAL)
    assert auth.can_edit_kpis(LEAD, CRM)
    assert auth.can_edit_work_item(LEAD, CRM)


def test_a_lead_of_another_team_can_edit_neither():
    """Team scope is checked first: leading a team is not a role that travels."""
    assert not auth.can_edit_kpis(OTHER_LEAD, LOCAL)
    assert not auth.can_edit_kpis(OTHER_LEAD, CRM)


def test_an_administrator_edits_across_teams():
    assert auth.can_edit_kpis(ADMIN, LOCAL)
    assert auth.can_edit_kpis(ADMIN, {"team_id": 7, "origin": "crm"})


def test_a_detached_crm_item_is_still_crm_and_still_refuses_a_member():
    """THE REGRESSION TEST FOR STORING ORIGIN RATHER THAN DERIVING IT.

    A purged proposal leaves crm_proposal_id set with nothing to resolve to. Had
    origin been derived from "does this resolve", a detached engagement would read
    as local and its assignee would silently gain the right to re-tag it. It is a
    stored fact about how the item was created, and it never changes.
    """
    detached = {**CRM, "crm_proposal_id": "purged-999"}   # no matching proposal
    assert auth.is_local(detached) is False
    assert not auth.can_edit_kpis(MEMBER, detached)
    assert auth.can_edit_kpis(LEAD, detached)


def test_an_item_with_no_origin_is_treated_as_crm():
    """The safe default: CRM is the narrower permission, so an unknown origin
    refuses a member rather than admitting one."""
    assert auth.is_local({"team_id": 1}) is False
    assert not auth.can_edit_kpis(MEMBER, {"team_id": 1, "created_by": 6})


# ── Schema ────────────────────────────────────────────────────────────────────


def _reset_state():
    """Projects gone, vocabulary back to the nine seeded and all un-retired.

    THE VOCABULARY RESET IS NOT OPTIONAL. The KPI set is now shared mutable state
    across the whole session: a test that retires a KPI and a later one that
    attaches it are order-dependent unless every fixture puts it back. Wiping
    only monarch_projects left exactly that hole, and it surfaced as two tests
    that passed alone and failed in the suite — the worst way for it to show up.
    """
    from monarch.db import monarch_conn

    with monarch_conn() as conn:
        conn.execute("DELETE FROM monarch_projects")
        conn.execute("DELETE FROM monarch_team_kpi_optouts")
        conn.execute("DELETE FROM monarch_kpis WHERE created_by IS NOT NULL")
        conn.execute("UPDATE monarch_kpis SET retired_at = NULL, retired_by = NULL")


@pytest.fixture
def clean_projects(migrated_db):
    _reset_state()
    yield
    _reset_state()


@pytest.mark.postgres
def test_the_composite_key_prevents_a_duplicate_attachment(clean_projects):
    """PRIMARY KEY (project_id, kpi_slug). A database guarantee, not a validation
    that can be bypassed."""
    import psycopg2

    from monarch.db import monarch_conn

    pid = projects.create_local("Local thing", team_id=1, created_by=6,
                                kpi_slugs=["governance"])
    with monarch_conn() as conn:
        with pytest.raises(psycopg2.errors.UniqueViolation):
            conn.execute(
                "INSERT INTO monarch_work_item_kpis (project_id, kpi_slug) VALUES (?,?)",
                (pid, "governance"),
            )
        conn.rollback()


@pytest.mark.postgres
def test_a_local_item_needs_no_snapshot(clean_projects):
    """Every snapshot column tolerates NULL: a local item has no proposal to fill
    them from, and a NOT NULL on any of them would break creation."""
    pid = projects.create_local("SOW for WASA system", team_id=1, created_by=6,
                                description="Scope of works")
    row = projects.get(pid)
    assert row["origin"] == "local"
    assert row["created_by"] == 6
    assert row["name"] == "SOW for WASA system"
    assert row["description"] == "Scope of works"
    for field in ("crm_proposal_id", "client", "agency", "proposal_no",
                  "total_cost_ttd", "kickoff_date", "planned_completion_date",
                  "account_manager"):
        assert row[field] is None, field


@pytest.mark.postgres
def test_a_picked_up_item_is_stamped_crm(clean_projects):
    pid = projects.pick_up({"suitecrm_id": "crm-1", "name": "Engagement"}, team_id=1)
    assert projects.get(pid)["origin"] == "crm"
    assert projects.get(pid)["created_by"] is None


@pytest.mark.postgres
def test_setting_kpis_replaces_the_whole_selection(clean_projects):
    """The editor submits everything selected, so anything absent was deselected.
    A function that only added would make a KPI impossible to remove."""
    pid = projects.create_local("Thing", team_id=1, created_by=6,
                                kpi_slugs=["governance", "innovation"])
    assert projects.kpis_for(pid) == ["governance", "innovation"]

    projects.set_kpis(pid, ["innovation", "architecture"], added_by=6)
    assert projects.kpis_for(pid) == ["architecture", "innovation"]

    projects.set_kpis(pid, [], added_by=6)
    assert projects.kpis_for(pid) == []


@pytest.mark.postgres
def test_an_unknown_slug_never_reaches_the_table(clean_projects):
    """Two guards now. check_slugs refuses it in Python, and since migration 0006
    there is a FOREIGN KEY to monarch_kpis behind that — which 0005 could not have
    had, because the canonical list lived in code with nothing to point at."""
    pid = projects.create_local("Thing", team_id=1, created_by=6)
    with pytest.raises(ValueError, match="Unknown or retired"):
        projects.set_kpis(pid, ["governance", "made_up"])
    assert projects.kpis_for(pid) == []


@pytest.mark.postgres
def test_tags_are_read_in_bulk_for_a_listing(clean_projects):
    a = projects.create_local("A", team_id=1, created_by=6, kpi_slugs=["governance"])
    b = projects.create_local("B", team_id=1, created_by=6,
                              kpi_slugs=["innovation", "collaboration"])
    got = projects.kpis_for_projects([a, b])
    assert got[a] == ["governance"]
    # Canonical order is the KPIS tuple, not alphabetical: innovation is seventh
    # and collaboration ninth, so this is the order every chip row renders in.
    assert got[b] == ["innovation", "collaboration"]


@pytest.mark.postgres
def test_deleting_a_work_item_takes_its_tags_with_it(clean_projects):
    """ON DELETE CASCADE. A tag pointing at nothing would still be counted by a
    query grouping on kpi_slug."""
    from monarch.db import monarch_conn

    pid = projects.create_local("Thing", team_id=1, created_by=6, kpi_slugs=["governance"])
    with monarch_conn() as conn:
        conn.execute("DELETE FROM monarch_projects WHERE id = ?", (pid,))
        left = conn.execute(
            "SELECT count(*) AS n FROM monarch_work_item_kpis WHERE project_id = ?", (pid,)
        ).fetchone()["n"]
    assert left == 0


@pytest.mark.postgres
def test_a_work_item_needs_a_name_and_a_team(clean_projects):
    with pytest.raises(ValueError, match="name"):
        projects.create_local("   ", team_id=1, created_by=6)
    with pytest.raises(ValueError, match="team"):
        projects.create_local("Thing", team_id=None, created_by=6)


# ── The editable vocabulary ───────────────────────────────────────────────────


@pytest.fixture
def clean_vocab(migrated_db):
    """The same reset as clean_projects, under the name these tests read better by.

    The nine seeded rows are LEFT: the seed is part of the schema (migration
    0006), so wiping the table would be wiping a migration's work, and every
    other test that renders a chip depends on them being there. Only rows a test
    created are removed.
    """
    _reset_state()
    yield
    _reset_state()


@pytest.mark.postgres
def test_the_nine_are_seeded_with_their_original_tones(clean_vocab):
    seeded = {k["slug"]: k for k in kpis.all_kpis()}
    assert len(seeded) == 9
    assert seeded["technical_advisory"]["tone"] == 1
    assert seeded["operational_excellence"]["label"] == "Operational Excellence"
    assert all(k["retired_at"] is None for k in seeded.values())


@pytest.mark.postgres
def test_a_lead_can_add_a_kpi_and_it_becomes_available(clean_vocab):
    slug = kpis.create("Service Design", tone=11, created_by=8)
    assert slug == "service_design"
    assert slug in kpis.active_slugs()
    assert kpis.get(slug)["tone"] == 11


@pytest.mark.postgres
def test_adding_a_duplicate_is_refused_and_says_so(clean_vocab):
    with pytest.raises(ValueError, match="already exists"):
        kpis.create("Governance", tone=2)


@pytest.mark.postgres
def test_a_retired_kpi_must_be_restored_not_recreated(clean_vocab):
    """Recreating would make a second row the old attachments do not point at."""
    kpis.retire("innovation", retired_by=8)
    with pytest.raises(ValueError, match="retired"):
        kpis.create("Innovation", tone=7)
    assert kpis.restore("innovation")
    assert "innovation" in kpis.active_slugs()


@pytest.mark.postgres
def test_retiring_hides_it_from_pickers_but_keeps_existing_tags(clean_vocab):
    """THE POINT OF SOFT DELETE. Attribution that was true does not stop having
    been true because the vocabulary moved on."""
    pid = projects.create_local("Thing", team_id=1, created_by=6,
                                kpi_slugs=["innovation", "governance"])
    kpis.retire("innovation", retired_by=8)

    assert "innovation" not in kpis.active_slugs()
    assert "innovation" not in [k["slug"] for k in kpis.active()]
    # Still attached, still resolvable for rendering.
    assert "innovation" in projects.kpis_for(pid)
    assert kpis.by_slug()["innovation"]["retired_at"] is not None


@pytest.mark.postgres
def test_a_retired_kpi_cannot_be_newly_attached(clean_vocab):
    pid = projects.create_local("Thing", team_id=1, created_by=6)
    kpis.retire("innovation", retired_by=8)
    with pytest.raises(ValueError, match="Unknown or retired"):
        projects.set_kpis(pid, ["innovation"])


@pytest.mark.postgres
def test_editing_other_tags_does_not_strip_a_retired_one(clean_vocab):
    """Otherwise saving any unrelated change would silently discard the historical
    tag that greying exists to preserve."""
    pid = projects.create_local("Thing", team_id=1, created_by=6,
                                kpi_slugs=["innovation", "governance"])
    kpis.retire("innovation", retired_by=8)

    projects.set_kpis(pid, ["innovation", "architecture"], added_by=6)
    assert set(projects.kpis_for(pid)) == {"innovation", "architecture"}


@pytest.mark.postgres
def test_deletion_is_blocked_while_the_kpi_is_still_in_use(clean_vocab):
    """Retire first: there is no reason to reach for the irreversible step
    before the reversible one."""
    kpis.create("Temp", tone=12, created_by=8)
    blockers = kpis.deletion_blockers("temp")
    assert any("Retire it first" in b for b in blockers)


@pytest.mark.postgres
def test_current_year_hours_block_deletion_and_older_years_do_not(clean_vocab):
    """THE RULE. This year's attribution must not change underneath whoever is
    reporting on it; a closed year is a judgement somebody may deliberately make.

    A work item has no fiscal year of its own, so the hours logged against it are
    what date it.
    """
    from monarch import fiscal

    current = fiscal.current_period()["fiscal_year"]
    older = f"FY{int(current[2:]) - 1}"

    pid = projects.create_local("Thing", team_id=1, created_by=6, kpi_slugs=["innovation"])
    kpis.retire("innovation", retired_by=8)

    # Hours in the current year: blocked.
    projects.log_hours(pid, 6, current, 3, 2, 7.5)
    blockers = kpis.deletion_blockers("innovation")
    assert any(current in b for b in blockers), blockers
    assert kpis.usage("innovation")["current_year_items"] == 1

    # Move them to last year: allowed, and the warning names the year.
    from monarch.db import monarch_conn
    with monarch_conn() as conn:
        conn.execute("UPDATE monarch_hours SET fiscal_year = ? WHERE project_id = ?",
                     (older, pid))
    assert kpis.deletion_blockers("innovation") == []
    stats = kpis.usage("innovation")
    assert stats["current_year_items"] == 0
    assert stats["fiscal_years"] == [older]
    assert stats["items"] == 1


@pytest.mark.postgres
def test_an_unused_retired_kpi_can_be_deleted(clean_vocab):
    kpis.create("Temp", tone=12, created_by=8)
    kpis.retire("temp", retired_by=8)
    assert kpis.deletion_blockers("temp") == []
    assert kpis.delete("temp")
    assert kpis.get("temp") is None


@pytest.mark.postgres
def test_deleting_a_kpi_cascades_to_its_attachments(clean_vocab):
    """The FOREIGN KEY added in 0006 is what does this. A tag pointing at nothing
    would still be counted by a query grouping on kpi_slug."""
    from monarch.db import monarch_conn

    kpis.create("Temp", tone=12, created_by=8)
    pid = projects.create_local("Thing", team_id=1, created_by=6, kpi_slugs=["temp"])
    kpis.retire("temp", retired_by=8)
    assert kpis.delete("temp")

    assert projects.kpis_for(pid) == []
    with monarch_conn() as conn:
        left = conn.execute(
            "SELECT count(*) AS n FROM monarch_work_item_kpis WHERE kpi_slug = ?", ("temp",)
        ).fetchone()["n"]
    assert left == 0


@pytest.mark.postgres
def test_the_foreign_key_refuses_an_unknown_slug_at_the_database(clean_vocab):
    """Below the Python check, which 0005 could not have had."""
    import psycopg2

    from monarch.db import monarch_conn

    pid = projects.create_local("Thing", team_id=1, created_by=6)
    with monarch_conn() as conn:
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO monarch_work_item_kpis (project_id, kpi_slug) VALUES (?,?)",
                (pid, "no_such_kpi"),
            )
        conn.rollback()


@pytest.mark.postgres
def test_hours_no_longer_carry_a_source_column(clean_vocab):
    """Dropped in 0006. After `category` went it was the last unused
    classification on an hours row — the same shape of column, kept for a feature
    nine to twelve months out."""
    from monarch.db import monarch_conn

    with monarch_conn() as conn:
        n = conn.execute(
            """SELECT count(*) AS n FROM information_schema.columns
               WHERE table_name = 'monarch_hours' AND column_name = 'source'"""
        ).fetchone()["n"]
    assert n == 0


@pytest.mark.postgres
def test_the_creator_of_a_local_item_can_log_hours_against_it(clean_vocab):
    """Without this the feature does not work at all. Hours may only be logged by
    someone assigned, and a local item is raised by the person about to do the
    work — so the creator takes the primary seat in the same transaction."""
    from monarch import auth

    pid = projects.create_local("SOW for WASA system", team_id=1, created_by=6)
    item = projects.get(pid)
    assert item["delivery_status"] == "assigned"       # never 'queued': someone is on it

    assignees = projects.assignee_ids(pid)
    assert assignees == [6]
    assert auth.can_enter_hours({"id": 6, "role": "member", "team_id": 1}, item, assignees)

    projects.log_hours(pid, 6, "FY2026", 3, 2, 7.5)
    assert float(projects.total_hours(pid)) == 7.5


@pytest.mark.postgres
def test_a_picked_up_crm_item_is_not_auto_assigned(clean_vocab):
    """The opposite case, and the reason this is not done for both: a CRM item is
    picked up on someone else's behalf, and a lead decides who takes it."""
    pid = projects.pick_up({"suitecrm_id": "crm-x", "name": "Engagement"}, team_id=1)
    assert projects.assignee_ids(pid) == []
    assert projects.get(pid)["delivery_status"] == "queued"


# ── Per-team availability ─────────────────────────────────────────────────────


def test_a_lead_sets_their_own_teams_selection_and_no_others():
    """Team-scoped, unlike the org-wide vocabulary. Narrowing, never widening."""
    assert auth.can_edit_team_kpis(LEAD, 1)
    assert not auth.can_edit_team_kpis(LEAD, 2)
    assert auth.can_edit_team_kpis(ADMIN, 1)
    assert auth.can_edit_team_kpis(ADMIN, 2)
    assert not auth.can_edit_team_kpis(MEMBER, 1)


def test_an_executive_shapes_the_vocabulary_but_not_a_teams_selection():
    """They are accountable for what the numbers mean; which KPIs a particular
    team works to is that lead's business."""
    assert auth.can_edit_kpi_vocabulary(EXEC)
    assert not auth.can_edit_team_kpis(EXEC, 1)


@pytest.mark.postgres
def test_a_team_sees_everything_until_it_opts_out(clean_vocab):
    """OPT-OUT, NOT OPT-IN. A team with no rows sees the whole active set, so
    adding a KPI org-wide reaches every team without nine switch-ons."""
    assert kpis.disabled_for_team(1) == set()
    assert len(kpis.for_team(1)) == len(kpis.active())

    kpis.set_team_enabled(1, "procurement_support", enabled=False, disabled_by=8)
    assert kpis.disabled_for_team(1) == {"procurement_support"}
    assert "procurement_support" not in kpis.team_slugs(1)
    # Another team is untouched.
    assert "procurement_support" in kpis.team_slugs(2)


@pytest.mark.postgres
def test_a_newly_added_kpi_reaches_every_team_at_once(clean_vocab):
    kpis.set_team_enabled(1, "innovation", enabled=False, disabled_by=8)
    kpis.create("Service Design", tone=11, created_by=8)
    assert "service_design" in kpis.team_slugs(1)
    assert "service_design" in kpis.team_slugs(2)


@pytest.mark.postgres
def test_switching_one_back_on_removes_the_optout(clean_vocab):
    kpis.set_team_enabled(1, "innovation", enabled=False, disabled_by=8)
    assert kpis.set_team_enabled(1, "innovation", enabled=True)
    assert kpis.disabled_for_team(1) == set()
    # Idempotent: turning on something already on changes nothing.
    assert not kpis.set_team_enabled(1, "innovation", enabled=True)


@pytest.mark.postgres
def test_a_global_retirement_beats_a_teams_selection(clean_vocab):
    """The two answer different questions, and this layer can only narrow."""
    kpis.retire("innovation", retired_by=8)
    assert "innovation" not in kpis.team_slugs(1)
    # A team cannot switch a retired KPI back on for itself.
    with pytest.raises(ValueError, match="Unknown or retired"):
        kpis.set_team_selection(1, ["innovation"])


@pytest.mark.postgres
def test_the_whole_selection_is_submitted_so_absence_is_off(clean_vocab):
    on, off = kpis.set_team_selection(1, ["governance", "architecture"], actor_id=8)
    assert on == []
    assert "innovation" in off and "governance" not in off
    assert kpis.team_slugs(1) == {"governance", "architecture"}

    on, off = kpis.set_team_selection(1, ["governance", "architecture", "innovation"],
                                      actor_id=8)
    assert on == ["innovation"]
    assert off == []


@pytest.mark.postgres
def test_a_disabled_kpi_cannot_be_newly_attached_on_that_team(clean_vocab):
    kpis.set_team_enabled(1, "innovation", enabled=False, disabled_by=8)
    pid = projects.create_local("Thing", team_id=1, created_by=6)
    with pytest.raises(ValueError, match="Unknown or retired"):
        projects.set_kpis(pid, ["innovation"])
    # ...but the same KPI is fine for a team that has not switched it off.
    other = projects.create_local("Other", team_id=2, created_by=6,
                                  kpi_slugs=["innovation"])
    assert projects.kpis_for(other) == ["innovation"]


@pytest.mark.postgres
def test_switching_one_off_does_not_untag_existing_work(clean_vocab):
    """THE RULE THAT MATTERS. Anything else silently rewrites what an item was
    tagged as — the same failure the greying in 0006 prevents."""
    pid = projects.create_local("Thing", team_id=1, created_by=6,
                                kpi_slugs=["innovation", "governance"])
    kpis.set_team_enabled(1, "innovation", enabled=False, disabled_by=8)

    assert "innovation" in projects.kpis_for(pid)
    # And editing the OTHER tags leaves it alone.
    projects.set_kpis(pid, ["innovation", "architecture"], added_by=6)
    assert set(projects.kpis_for(pid)) == {"innovation", "architecture"}


@pytest.mark.postgres
def test_deleting_a_kpi_takes_every_teams_optout_with_it(clean_vocab):
    """Otherwise a team's list stays shorter than it is, for a reason nobody can
    see — the opt-out would name a KPI that no longer exists."""
    from monarch.db import monarch_conn

    kpis.create("Temp", tone=12, created_by=8)
    kpis.set_team_enabled(1, "temp", enabled=False, disabled_by=8)
    kpis.retire("temp", retired_by=8)
    assert kpis.delete("temp")

    with monarch_conn() as conn:
        left = conn.execute(
            "SELECT count(*) AS n FROM monarch_team_kpi_optouts WHERE kpi_slug = ?",
            ("temp",),
        ).fetchone()["n"]
    assert left == 0


# ── More than two people on a locally-raised item ─────────────────────────────


@pytest.mark.postgres
def test_a_local_item_takes_the_whole_team(clean_vocab):
    """A workshop the whole team attends has no primary and no secondary. Two
    seats meant raising the same work item several times under one name just to
    record who was there — the schema forcing people to lie to it."""
    pid = projects.create_local("Delivery workshop", team_id=1, created_by=6)
    added, removed = projects.set_assignees(pid, [6, 7, 11, 12, 13, 14, 15],
                                            assigned_by=8)
    assert removed == []
    assert sorted(projects.assignee_ids(pid)) == [6, 7, 11, 12, 13, 14, 15]
    assert len(projects.assignments_for(pid)) == 7


@pytest.mark.postgres
def test_a_crm_item_still_caps_at_two_seats(clean_vocab):
    """The cap is a model, not a limitation: somebody is accountable for a client
    engagement and somebody backs them up. The partial unique index keeps it."""
    import psycopg2

    from monarch.db import monarch_conn

    pid = projects.pick_up({"suitecrm_id": "crm-seats", "name": "Engagement"}, team_id=1)
    projects.assign(pid, 6, "primary")
    projects.assign(pid, 7, "secondary")
    with monarch_conn() as conn:
        with pytest.raises(psycopg2.errors.UniqueViolation):
            conn.execute(
                """INSERT INTO monarch_assignments (project_id, user_id, role)
                   VALUES (?,?,'primary')""", (pid, 11))
        conn.rollback()
    assert len(projects.assignments_for(pid)) == 2


@pytest.mark.postgres
def test_one_person_appears_once_whatever_the_role(clean_vocab):
    """UNIQUE (project_id, user_id) survives. Otherwise somebody could be primary
    AND contributor and be counted twice by anything totalling people."""
    import psycopg2

    from monarch.db import monarch_conn

    pid = projects.create_local("Workshop", team_id=1, created_by=6)
    with monarch_conn() as conn:
        with pytest.raises(psycopg2.errors.UniqueViolation):
            conn.execute(
                """INSERT INTO monarch_assignments (project_id, user_id, role)
                   VALUES (?,?,'contributor')""", (pid, 6))   # 6 is already primary
        conn.rollback()


@pytest.mark.postgres
def test_setting_the_list_preserves_an_existing_seat(clean_vocab):
    """Every local item created before 0008 has its creator as primary. An
    unrelated save must not quietly reshuffle that into a contributor."""
    pid = projects.create_local("Workshop", team_id=1, created_by=6)
    assert projects.assignments_for(pid)[0]["role"] == "primary"

    projects.set_assignees(pid, [6, 7, 11], assigned_by=8)
    roles = {a["user_id"]: a["role"] for a in projects.assignments_for(pid)}
    assert roles[6] == "primary"          # kept
    assert roles[7] == "contributor"
    assert roles[11] == "contributor"


@pytest.mark.postgres
def test_removing_somebody_keeps_the_hours_they_logged(clean_vocab):
    """An assignment is who may log going forward, not a claim about the past —
    the same rule the seat path follows."""
    pid = projects.create_local("Workshop", team_id=1, created_by=6)
    projects.set_assignees(pid, [6, 7], assigned_by=8)
    projects.log_hours(pid, 7, "FY2026", 3, 2, 6.0)

    added, removed = projects.set_assignees(pid, [6], assigned_by=8)
    assert removed == [7]
    assert projects.assignee_ids(pid) == [6]
    assert float(projects.total_hours(pid)) == 6.0


@pytest.mark.postgres
def test_every_assignee_on_a_local_item_may_log_hours(clean_vocab):
    """The whole point: nine people at a workshop all record their own time
    against one work item rather than nine copies of it."""
    from monarch import auth

    pid = projects.create_local("Workshop", team_id=1, created_by=6)
    projects.set_assignees(pid, [6, 7, 11], assigned_by=8)
    item = projects.get(pid)
    ids = projects.assignee_ids(pid)
    for user_id in (6, 7, 11):
        assert auth.can_enter_hours({"id": user_id, "role": "member", "team_id": 1},
                                    item, ids)
        projects.log_hours(pid, user_id, "FY2026", 3, 2, 4.0)
    assert float(projects.total_hours(pid)) == 12.0


@pytest.mark.postgres
def test_assign_refuses_a_contributor_through_the_seat_path(clean_vocab):
    """Two functions, two meanings. Seats are single-occupancy and upsert;
    contributors are a set."""
    pid = projects.create_local("Workshop", team_id=1, created_by=6)
    with pytest.raises(ValueError, match="not a seat"):
        projects.assign(pid, 7, "contributor")


@pytest.mark.postgres
def test_filling_the_list_moves_a_queued_item_to_assigned(clean_vocab):
    pid = projects.pick_up({"suitecrm_id": "crm-q", "name": "Engagement"}, team_id=1)
    assert projects.get(pid)["delivery_status"] == "queued"
    projects.set_assignees(pid, [6, 7], assigned_by=8)
    assert projects.get(pid)["delivery_status"] == "assigned"
