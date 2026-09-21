"""
monarch.routers.projects — the delivery domain's write paths.

FOLLOWS monarch.routers.records EXACTLY, because that module set the shape: every
POST re-reads its subject from the database, re-checks permission against the
freshly read row, and validates its own input. A form is not an authorization —
the queue renders a Pick up button for one team, but the button posts a team id
like any other string, so the handler asks the database again rather than
believing it.

NOT REGISTERED FROM nav.STRIPS. None of these is a section: no strip names them,
so there is no registry entry to derive a guard from and each route states its
own. `_actor` is the single place the "signed in, CSRF valid" pair is checked.

THREE DIFFERENT GATES, on purpose, and they are not interchangeable:
    can_manage_project    assign, status, delete      Team Lead / admin
    can_note_on_project   update notes                assignees + the above
    can_enter_hours       hours                       assignees ONLY
See monarch.auth for why hours are the narrowest of the three.
"""

import math
from datetime import date

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import RedirectResponse

from monarch import auth, csrf, fiscal, kpis as palette, session, sim
from monarch.queries import audit, identity, kpis, projects, proposals, team_config
from monarch.rendering import note_for, render

router = APIRouter()


def _labels(slugs):
    """Human labels for an audit detail line, in display order.

    Reads the vocabulary rather than the slug, so a change log entry says
    "Technical Advisory" and keeps saying it after the KPI is renamed.
    """
    lookup = kpis.by_slug()
    return [lookup.get(s, {}).get("label", s) for s in slugs]


def _back(slug="projects", note=None):
    url = f"/{slug}"
    if note:
        url = f"{url}?note={note}"
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


async def _actor(request, back_to="projects"):
    """(user, None) when the request may proceed, or (None, response) when not.

    Identical in shape to the vacation and admin actors, and for the same reasons: returning the
    refusal keeps each handler a straight line, and pairing the session check
    with the CSRF check makes it impossible to write one without the other.
    """
    user = session.current_user(request)
    if not user:
        return None, RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    if not await csrf.validate_request(request):
        return None, _back(back_to, note="invalid")
    return user, None


def _load(user, project_id, need, back_to="projects"):
    """(project, assignee_ids, None) or (None, None, response).

    `need` takes (user, project, assignee_ids) so the three gates above share one
    loader. The SAME redirect answers "no such project" and "not your team", so
    the two cannot be told apart by watching responses — otherwise anyone signed
    in could map which project ids exist and which team holds them.
    """
    project = projects.get(project_id)
    if not project:
        return None, None, _back(back_to, note="notfound")
    ids = projects.assignee_ids(project_id)
    if not need(user, project, ids):
        return None, None, _back(back_to, note="notfound")
    return project, ids, None


# ── Pick-up, out of the queue ─────────────────────────────────────────────────


@router.post("/projects/pick-up", include_in_schema=False)
async def pick_up(request: Request, suitecrm_id: str = Form(""), team_id: int = Form(0)):
    """Create a team's delivery project from a flagged proposal.

    FOUR THINGS ARE RE-CHECKED against the database, none of which the form is
    trusted for: that this user leads that team, that Monarch is switched on for
    it, that the proposal still exists, and that it actually carries that team's
    service flag. Without the last one the posted proposal id could name anything
    in the CRM mirror.
    """
    user, refusal = await _actor(request, back_to="queue")
    if refusal:
        return refusal

    if not auth.can_assign_resources(user):
        return _back("queue", note="norole")

    # A Team Lead acts for their own team only. An administrator is not scoped to
    # one - the two seeded admin accounts carry team_id NULL, so scoping them
    # would leave the only accounts that exist on day one unable to pick anything
    # up. Same reasoning as views._viewable_teams.
    if not auth.can_admin(user) and team_id != user.get("team_id"):
        return _back("queue", note="notfound")

    flag = team_config.service_flag_for(team_id)
    if not flag:
        return _back("queue", note="notconfigured")

    if not suitecrm_id or not proposals.is_flagged(suitecrm_id, flag):
        return _back("queue", note="notfound")

    proposal = proposals.get_proposal(suitecrm_id)
    if not proposal:
        return _back("queue", note="notfound")

    already = projects.for_proposal(suitecrm_id, team_id)
    try:
        project_id = projects.pick_up(proposal, team_id)
    except ValueError:
        return _back("queue", note="invalid")
    except Exception:
        return _back("queue", note="failed")

    if already:
        # Not an error. Two leads clicking at once, or a double submit — send them
        # to the project that exists rather than reporting a collision.
        return RedirectResponse(url=f"/projects/{project_id}",
                                status_code=status.HTTP_303_SEE_OTHER)

    audit.log(user, entity="project", action="pick_up", record_id=project_id,
              record_label=proposal.get("name"),
              detail=f"{proposals.SERVICE_FLAG_LABELS.get(flag, flag)} · CRM {suitecrm_id}")
    return RedirectResponse(url=f"/projects/{project_id}?note=pickedup",
                            status_code=status.HTTP_303_SEE_OTHER)


# ── Local work items ──────────────────────────────────────────────────────────


@router.post("/projects/new", include_in_schema=False)
async def create_local(request: Request, name: str = Form(""),
                       description: str = Form(""), kpi: list = Form(default=[])):
    """Raise a work item inside Monarch, with no proposal behind it.

    IT BELONGS TO THE CREATOR'S TEAM, taken from the session rather than the form.
    A team id in the body would let anyone file work against another team, and
    there is no legitimate reason to create an item anywhere but your own.

    `kpi` arrives as a repeated field from a multi-select; every slug goes through
    monarch.kpis before it reaches SQL.
    """
    user, refusal = await _actor(request, back_to="workspace")
    if refusal:
        return refusal
    if not auth.can_create_work_item(user):
        # Two different refusals: telling an executive to ask for a team they
        # already have is advice that cannot be acted on.
        return _back("workspace", note="noteam" if not auth.has_team(user) else "norole")

    try:
        project_id = projects.create_local(
            name=name,
            team_id=user["team_id"],
            created_by=user["id"],
            description=description,
            kpi_slugs=kpi,
        )
    except ValueError:
        return _back("workspace", note="invalid")
    except Exception:
        return _back("workspace", note="failed")

    audit.log(user, entity="work_item", action="create", record_id=project_id,
              record_label=name.strip(),
              detail=", ".join(_labels(kpi)) or None)
    return RedirectResponse(url=f"/projects/{project_id}?note=saved",
                            status_code=status.HTTP_303_SEE_OTHER)


# ── Detail ────────────────────────────────────────────────────────────────────


@router.get("/projects/{project_id}", include_in_schema=False)
async def project_detail(request: Request, project_id: int):
    user = session.current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    project, assignee_ids, refusal = _load(
        user, project_id, lambda u, p, ids: auth.can_view_project(u, p))
    if refusal:
        return refusal

    assignments = projects.assignments_for(project_id)
    hours = projects.hours_for(project_id)
    updates = projects.updates_for(project_id)

    # Every user_id on this page resolved in ONE query across the database line.
    # An id with no row left (a deleted account) is simply absent, and the
    # template falls back to the id rather than blanking the row — the work those
    # hours record still happened.
    people_ids = ([a["user_id"] for a in assignments]
                  + [h["user_id"] for h in hours]
                  + [u["user_id"] for u in updates])
    # TEMPORARY (simulated users), removed with monarch/sim.py. A no-op unless
    # the harness is switched on — see sim.merge_users_by_ids.
    people = sim.merge_users_by_ids(identity.users_by_ids(people_ids), people_ids)

    # DETACHMENT IS DERIVED, never stored. No matching proposal means the CRM
    # record has been purged; the snapshot columns are what keep this page
    # readable, and a proposal that returns re-attaches with no action at all.
    attached = bool(project["crm_proposal_id"]) and bool(
        proposals.proposals_by_ids([project["crm_proposal_id"]]))

    candidates = []
    may_manage = auth.can_manage_project(user, project)
    if may_manage:
        # The team the PROJECT belongs to, not the user's — an administrator
        # assigning across teams must pick from the right one.
        candidates = sim.merge_team_members(
            identity.team_members(project["team_id"]), project["team_id"])

    return render(
        request, "pages/project.html", user, section=None,
        project=project,
        # No strip names this route. It is reached from Projects and belongs
        # under it, so that is what the rail highlights.
        active_slug="projects",
        note=note_for(request),
        assignments=assignments,
        assignment_roles=projects.ASSIGNMENT_ROLES,
        seat_roles=projects.SEAT_ROLES,
        assigned_ids=set(assignee_ids),
        role_labels=projects.ASSIGNMENT_ROLE_LABELS,
        people=people,
        candidates=candidates,
        hours=hours,
        hours_by_user=projects.hours_by_user(project_id),
        total_hours=projects.total_hours(project_id),
        updates=updates,
        attached=attached,
        statuses=projects.DELIVERY_STATUS_LABELS,
        kpi_slugs=projects.kpis_for(project_id),
        # What THIS item's team works to — not the whole vocabulary. A KPI the
        # team has switched off is absent from the toggles; one already attached
        # is carried through by the partial so an edit cannot strip it.
        kpi_choices=kpis.for_team(project["team_id"]),
        # The chips render either way; only the EDITOR is gated. Someone assigned
        # to a CRM project needs to see what it counts toward even though the
        # judgement is not theirs to change.
        may_edit_kpis=auth.can_edit_kpis(user, project),
        may_edit_details=auth.can_edit_work_item(user, project),
        is_local=auth.is_local(project),
        may_manage=may_manage,
        may_log_hours=auth.can_enter_hours(user, project, assignee_ids),
        may_note=auth.can_note_on_project(user, project, assignee_ids),
        period=fiscal.current_period(),
        year_choices=fiscal.year_choices(),
        month_labels=fiscal.MONTH_LABELS,
        today=date.today().isoformat(),
        page_title=project["name"],
        page_subtitle=project["client"] or project["agency"] or "Delivery project",
    )


# ── One save for the whole work item ──────────────────────────────────────────


@router.post("/projects/{project_id}/save", include_in_schema=False)
async def save_work_item(
    request: Request,
    project_id: int,
    # Which blocks the page actually rendered. A checkbox group submits NOTHING
    # when everything is unticked, which is indistinguishable from "that block
    # was not on the page" — so the block says it was there, and only then is an
    # empty selection read as "clear them all".
    has_kpis: str = Form(""),
    has_assignment: str = Form(""),
    name: str = Form(""),
    description: str = Form(""),
    delivery_status: str = Form(""),
    kpi: list = Form(default=[]),
    primary: str = Form(""),
    secondary: str = Form(""),
    assignee: list = Form(default=[]),
    fiscal_year: str = Form(""),
    month_number: str = Form(""),
    week_number: str = Form(""),
    hours: str = Form(""),
    entry_date: str = Form(""),
    note: str = Form(""),
):
    """Apply every change the page offers, in one request.

    THE PAGE HAS ONE SAVE BUTTON, so this has one endpoint. It used to be seven —
    details, status, KPIs, assign, unassign, hours, notes — each its own form and
    its own button, which made changing three things on a work item three round
    trips and three chances to forget one.

    FIVE PERMISSIONS, CHECKED SEPARATELY. The page renders a block only when the
    viewer may use it, but a form is not an authorization: each part is re-checked
    here against the freshly read item, and a part the viewer may not change is
    IGNORED rather than refused. Ignored, because the alternative punishes someone
    for a field they never saw — a member logging hours should not be told "no"
    because a forged `delivery_status` rode along.

    VALIDATED IN FULL BEFORE ANYTHING IS APPLIED. A bad week number must not leave
    the name saved and the hours not, which is the one thing a combined save can
    get badly wrong: a page that is half-written after a failure is worse than
    either outcome.

    HOURS AND NOTES ARE OPTIONAL ADDITIONS, not fields with a current value. Both
    are left alone when blank — they are events appended to a history, so "no
    change" is the empty box, and saving twice does not append twice.
    """
    back = f"projects/{project_id}"
    user, refusal = await _actor(request, back_to=back)
    if refusal:
        return refusal

    project = projects.get(project_id)
    if not project or not auth.can_view_project(user, project):
        return _back(back, note="notfound")

    assignee_ids = projects.assignee_ids(project_id)
    may_details = auth.can_edit_work_item(user, project)
    may_kpis = auth.can_edit_kpis(user, project)
    may_manage = auth.can_manage_project(user, project)
    may_hours = auth.can_enter_hours(user, project, assignee_ids)
    may_note = auth.can_note_on_project(user, project, assignee_ids)

    # ── Validate everything first ─────────────────────────────────────────────
    wants_hours = str(hours).strip() != ""
    if may_hours and wants_hours:
        try:
            month_i, week_i, hours_f = int(month_number), int(week_number), float(hours)
        except (TypeError, ValueError):
            return _back(back, note="invalid")
        # THE WHOLE COORDINATE, as every other hours path validates it. NaN is
        # checked before the range test: it compares false against every bound,
        # and PostgreSQL orders numeric NaN above all values so the CHECK accepts
        # it too.
        if (not fiscal.is_valid_fiscal_year(fiscal_year)
                or not (1 <= month_i <= 12)
                or not (1 <= week_i <= 5)
                or not math.isfinite(hours_f)
                or hours_f < 0
                or not fiscal.slot_dates(fiscal_year, month_i, week_i)):
            return _back(back, note="invalid")

    if may_details and name is not None and name.strip() == "" and str(name) != "":
        return _back(back, note="invalid")

    # A LOCALLY-RAISED ITEM POSTS A FLAT LIST; a CRM one posts two seats. The
    # difference is the model, not the form: a client engagement has somebody
    # accountable and somebody backing them up, and a workshop the whole team
    # attends has neither. See migration 0008.
    flat_assignment = auth.is_local(project)
    members, ids = {}, []
    if may_manage and has_assignment:
        raw = assignee if flat_assignment else [s for s in (primary, secondary) if s]
        if raw:
            try:
                ids = [int(s) for s in raw if s not in (None, "")]
            except (TypeError, ValueError):
                return _back(back, note="invalid")
            if len(set(ids)) != len(ids):
                # Two seats naming the same person. UNIQUE (project_id, user_id)
                # would refuse it anyway; saying so is better than a 500.
                return _back(back, note="sameperson")
            members = sim.merge_users_by_ids(identity.users_by_ids(ids), ids)
            for user_id in ids:
                member = members.get(user_id)
                if not member or member.get("team_id") != project["team_id"]:
                    return _back(back, note="notmember")

    # ── Apply ─────────────────────────────────────────────────────────────────
    changed = []
    try:
        if may_details and name.strip() and (
                name.strip() != project["name"]
                or (description or "").strip() != (project.get("description") or "")):
            projects.update_details(project_id, name, description)
            audit.log(user, entity="work_item", action="rename", record_id=project_id,
                      record_label=name.strip())
            changed.append("details")

        if may_manage and delivery_status and delivery_status != project["delivery_status"]:
            projects.set_status(project_id, delivery_status)
            audit.log(user, entity="work_item", action="status", record_id=project_id,
                      record_label=project["name"], detail=delivery_status)
            changed.append("status")

        if may_kpis and has_kpis:
            before = projects.kpis_for(project_id)
            applied = projects.set_kpis(project_id, kpi, added_by=user["id"])
            if applied != before:
                audit.log(user, entity="work_item_kpis", action="tag",
                          record_id=project_id, record_label=project["name"],
                          detail=", ".join(_labels(applied)) or "none")
                changed.append("kpis")

        if may_manage and has_assignment and flat_assignment:
            added, removed = projects.set_assignees(project_id, ids,
                                                    assigned_by=user["id"])
            if added or removed:
                def _who(uid):
                    person = members.get(uid) or {}
                    return person.get("full_name") or person.get("username") or f"User {uid}"
                detail = []
                if added:
                    detail.append("added " + ", ".join(_who(u) for u in added))
                if removed:
                    detail.append(f"removed {len(removed)}")
                audit.log(user, entity="project_assignment", action="assign",
                          record_id=project_id, record_label=project["name"],
                          detail="; ".join(detail))
                changed.append("assignment")

        if may_manage and has_assignment and not flat_assignment:
            for role, raw in (("primary", primary), ("secondary", secondary)):
                held = next((a for a in projects.assignments_for(project_id)
                             if a["role"] == role), None)
                wanted_id = int(raw) if raw else None
                if wanted_id == (held or {}).get("user_id"):
                    continue
                if wanted_id is None:
                    projects.unassign(project_id, role)
                    audit.log(user, entity="project_assignment", action="unassign",
                              record_id=project_id, record_label=project["name"],
                              detail=projects.ASSIGNMENT_ROLE_LABELS.get(role, role))
                else:
                    projects.assign(project_id, wanted_id, role, assigned_by=user["id"])
                    who = members.get(wanted_id, {})
                    audit.log(user, entity="project_assignment", action="assign",
                              record_id=project_id, record_label=project["name"],
                              detail=f"{projects.ASSIGNMENT_ROLE_LABELS.get(role, role)}: "
                                     f"{who.get('full_name') or who.get('username')}")
                changed.append("assignment")

        if may_hours and wants_hours:
            projects.log_hours(project_id, user["id"], fiscal_year,
                               int(month_number), int(week_number), float(hours))
            audit.log(user, entity="project_hours", action="log", record_id=project_id,
                      record_label=project["name"],
                      detail=f"{fiscal_year} M{int(month_number):02d} "
                             f"W{int(week_number)} = {float(hours)}")
            changed.append("hours")

        if may_note and (note or "").strip():
            projects.add_update(project_id, user["id"],
                                entry_date or date.today().isoformat(), note)
            audit.log(user, entity="project_update", action="append",
                      record_id=project_id, record_label=project["name"])
            changed.append("note")
    except ValueError:
        return _back(back, note="invalid")
    except Exception:
        return _back(back, note="failed")

    return _back(back, note="saved" if changed else "nochange")


# ── Deletion ──────────────────────────────────────────────────────────────────


@router.post("/projects/{project_id}/delete", include_in_schema=False)
async def delete_project(request: Request, project_id: int, reason: str = Form("")):
    """Soft delete, with the hours total recorded in the audit row.

    The total is read BEFORE the delete: the point of hours_at_deletion is to
    record what was made invisible, and reading it afterwards would be reading it
    through the filter that just hid it.
    """
    back = f"projects/{project_id}"
    user, refusal = await _actor(request, back_to=back)
    if refusal:
        return refusal
    project, _ids, refusal = _load(
        user, project_id, lambda u, p, ids: auth.can_manage_project(u, p), back_to=back)
    if refusal:
        return refusal

    try:
        total = projects.total_hours(project_id)
        projects.soft_delete(project_id, deleted_by=user["id"], reason=reason)
    except Exception:
        return _back(back, note="failed")

    audit.log(user, entity="project", action="delete", record_id=project_id,
              record_label=project["name"], detail=(reason or "").strip() or None,
              hours_at_deletion=total)
    return _back("projects", note="projectdeleted")
