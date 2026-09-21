"""
monarch.routers.views — the section handlers.

Each handler renders its section's shell with the real user, real team and real
navigation. Nothing here is stubbed with invented data: a placeholder that looks
like working software is harder to reason about than one that says what it is.

CROSS-DATABASE COMPOSITION HAPPENS HERE, not in SQL. A project's team and its
assignees live in the Metrics database and the project itself lives in Monarch's,
so every page that shows both reads each side separately and joins them in
Python. monarch.queries.identity is the only module that touches the Metrics
side; these handlers call it and merge.
"""

from monarch import auth, fiscal, kpis as palette, sim
from monarch.queries import (audit, identity, kpis as kpi_queries, projects,
                             proposals, team_config, vacation)
from monarch.rendering import note_for, render


def _name_for(people: dict, user_id):
    """A person's display name, falling back to their id.

    An assignment or an hours row can outlive the account that made it — the
    user_id is a soft reference with no foreign key across the database line. The
    work still happened, so the row is shown with the id rather than dropped or
    blanked.
    """
    person = people.get(user_id)
    if not person:
        return f"User {user_id}"
    return person.get("full_name") or person.get("username") or f"User {user_id}"


def _decorate(rows, people=None, attached_ids=None):
    """Add display names and attachment state to project rows, in place.

    `attached_ids` is the set of CRM ids that still resolve to a live proposal.
    DETACHMENT IS DERIVED FROM ITS ABSENCE, never stored — see
    monarch.queries.projects.
    """
    for row in rows:
        if attached_ids is not None:
            row["attached"] = (not row.get("crm_proposal_id")
                               or row["crm_proposal_id"] in attached_ids)
        if people is not None:
            row["assignee_names"] = [
                f"{projects.ASSIGNMENT_ROLE_LABELS.get(a['role'], a['role'])}: "
                f"{_name_for(people, a['user_id'])}"
                for a in row.get("assignments", [])
            ]
    return rows


def _attached_ids(rows):
    """The subset of these projects' CRM ids that still resolve. One query."""
    crm_ids = [r["crm_proposal_id"] for r in rows if r.get("crm_proposal_id")]
    if not crm_ids:
        return set()
    return set(proposals.proposals_by_ids(crm_ids))


async def workspace_page(request, user, section):
    """One screen for everything a person is on: work assigned to them, and the
    local work items they raised themselves.

    NO MORE "RECORDS". A member-created record and a locally-created work item
    were the same idea under two names, so they are now one thing — a work item
    with origin = 'local'. See migration 0005.

    KPIS ARE TAGS, NOT CONTAINERS. Nothing on this page is grouped BY a KPI any
    more; a work item carries however many it counts toward, and the chips say
    which.
    """
    assigned, mine, error = [], [], None
    try:
        assigned = projects.for_user(user["id"])
        _decorate(assigned, attached_ids=_attached_ids(assigned))
    except Exception as exc:
        error = f"Could not read your assigned work: {type(exc).__name__}"

    try:
        mine = projects.created_by(user["id"])
        _decorate(mine, attached_ids=_attached_ids(mine))
    except Exception as exc:
        error = error or f"Could not read the items you raised: {type(exc).__name__}"

    try:
        tags = projects.kpis_for_projects([r["id"] for r in assigned + mine])
        for row in assigned + mine:
            row["kpis"] = tags.get(row["id"], [])
    except Exception as exc:
        error = error or f"Could not read KPI tags: {type(exc).__name__}"

    return render(
        request, "pages/workspace.html", user, section,
        error=error,
        note=note_for(request),
        assigned=assigned,
        assigned_count=len(assigned),
        mine=mine,
        mine_count=len(mine),
        delivery_statuses=projects.DELIVERY_STATUS_LABELS,
        role_labels=projects.ASSIGNMENT_ROLE_LABELS,
        may_create=auth.can_create_work_item(user),
        kpi_choices=kpi_queries.for_team(user.get("team_id")),
    )


def _viewable_teams(user):
    """The teams whose queue this user may open, as [{id, name, abbreviation, flag}].

    A system_admin is not scoped to one team - auth.can_view_project already says
    so - and the two seeded admin accounts carry team_id = NULL, so scoping them
    to "their" team would leave the only accounts that exist on day one unable to
    see any queue at all.

    Everyone else gets exactly their own team, and only if Monarch is switched on
    for it. The team record comes from the Metrics database and its Monarch
    settings from Monarch's own, so this is a join in Python, not in SQL.
    """
    config_by_team = team_config.all_config()

    def enabled(team_id):
        row = config_by_team.get(team_id)
        return row.get("service_flag") if row and row.get("enabled") else None

    if auth.can_admin(user):
        candidates = identity.all_teams()
    elif auth.has_team(user):
        team = identity.get_team(user["team_id"])
        candidates = [team] if team else []
    else:
        return []

    out = []
    for team in candidates:
        flag = enabled(team["id"])
        if flag:
            out.append({**team, "flag": flag})
    return out


async def queue_page(request, user, section):
    """The Team Lead's landing view: proposals flagged for this team's service.

    Reads live from the Metrics database, then overlays what Monarch has already
    picked up out of its OWN database. The two cannot be joined — different
    databases — so the overlay is a dict lookup per row rather than a SQL join,
    and that is why picked_up_map fetches the whole team's set in one query.
    """
    rows, error = [], None
    teams, selected, picked = [], None, {}

    try:
        teams = _viewable_teams(user)
    except Exception as exc:
        error = f"Could not read the queue: {type(exc).__name__}"

    if not error and not teams:
        # Two different situations, and telling them apart is the whole point:
        # an account with no team at all, versus a team Monarch is not on for.
        if not auth.can_admin(user) and not auth.has_team(user):
            return render(
                request, "pages/no_team.html", user, section,
                summary="Monarch is organised by team, and this account has no team set.",
            )
        return render(
            request, "pages/queue.html", user, section,
            teams=[], selected=None, rows=[], error=None, picked={},
            may_pick_up=auth.can_assign_resources(user),
        )

    if teams:
        requested = request.query_params.get("team")
        selected = next((t for t in teams if str(t["id"]) == requested), teams[0])
        try:
            rows = proposals.flagged_proposals(selected["flag"], limit=50)
            picked = projects.picked_up_map(selected["id"])
        except Exception as exc:
            error = f"Could not read the queue: {type(exc).__name__}"

    return render(
        request, "pages/queue.html", user, section,
        teams=teams, selected=selected, rows=rows, error=error,
        note=note_for(request),
        picked=picked,
        picked_count=sum(1 for r in rows if r.get("suitecrm_id") in picked),
        may_pick_up=auth.can_assign_resources(user),
        delivery_statuses=projects.DELIVERY_STATUS_LABELS,
        flag_label=(proposals.SERVICE_FLAG_LABELS.get(selected["flag"], selected["flag"])
                    if selected else None),
    )


async def projects_page(request, user, section):
    """Every delivery project this user's team has picked up.

    SCOPED THE SAME WAY can_view_project IS, and for the same reason: a shared
    client engagement means two teams hold separate delivery records against one
    proposal, and a member of one has no business reading the other's.
    """
    rows, error = [], None

    if not auth.can_admin(user) and not auth.has_team(user):
        return render(
            request, "pages/no_team.html", user, section,
            summary="Monarch is organised by team, and this account has no team set.",
        )

    try:
        rows = projects.all_projects() if auth.can_admin(user) else projects.for_team(user["team_id"])
    except Exception as exc:
        error = f"Could not read your team's projects: {type(exc).__name__}"

    people, teams_by_id = {}, {}
    if rows:
        try:
            by_project = projects.assignments_for_projects([r["id"] for r in rows])
            for row in rows:
                row["assignments"] = by_project.get(row["id"], [])
            ids = [a["user_id"] for group in by_project.values() for a in group]
            # TEMPORARY (simulated users), removed with monarch/sim.py.
            people = sim.merge_users_by_ids(identity.users_by_ids(ids), ids)
            _decorate(rows, people=people, attached_ids=_attached_ids(rows))
            tags = projects.kpis_for_projects([r["id"] for r in rows])
            for row in rows:
                row["kpis"] = tags.get(row["id"], [])
            # Only an administrator sees more than one team here, so the lookup
            # is built only when it will actually be read.
            if auth.can_admin(user):
                teams_by_id = {t["id"]: t for t in identity.all_teams()}
        except Exception as exc:
            error = error or f"Could not resolve assignments: {type(exc).__name__}"

    return render(
        request, "pages/projects.html", user, section,
        error=error,
        note=note_for(request),
        rows=rows,
        teams_by_id=teams_by_id,
        show_team=auth.can_admin(user),
        statuses=projects.DELIVERY_STATUS_LABELS,
    )


async def updates_page(request, user, section):
    """Every project update across the team, newest first. Append-only, so this
    view is a history rather than a list of editable rows.

    The note and its project name come from Monarch's database in one query; the
    AUTHOR does not, because user_id is a soft reference across the database
    line. Names are resolved in a second, bulk lookup.
    """
    rows, people, error = [], {}, None

    if not auth.can_admin(user) and not auth.has_team(user):
        return render(
            request, "pages/no_team.html", user, section,
            summary="Monarch is organised by team, and this account has no team set.",
        )

    try:
        rows = (projects.all_updates() if auth.can_admin(user)
                else projects.updates_for_team(user["team_id"]))
        ids = [r["user_id"] for r in rows]
        people = sim.merge_users_by_ids(identity.users_by_ids(ids), ids)
    except Exception as exc:
        error = f"Could not read updates: {type(exc).__name__}"

    for row in rows:
        row["author"] = _name_for(people, row["user_id"])

    return render(
        request, "pages/updates.html", user, section,
        error=error, rows=rows, note=note_for(request),
    )


async def vacation_page(request, user, section):
    """Leave by week. A member sees their own row; a lead sees the whole team.

    THE GRID IS PROVISIONED ON READ, not created by anyone. Nobody should have to
    make a row before recording leave, so every active member of every enabled
    team gets a row set for the selected year — idempotent, and a no-op after the
    first call. See monarch.queries.vacation.provision.

    NOT A WORK VIEW. Nothing here reads monarch_hours and nothing here contributes
    to one; see the module docstring in monarch.queries.vacation for why that
    separation is structural rather than remembered.
    """
    error = None
    selected_year = request.query_params.get("year") or fiscal.current_period()["fiscal_year"]
    if not fiscal.is_valid_fiscal_year(selected_year):
        selected_year = fiscal.current_period()["fiscal_year"]

    if not auth.can_admin(user) and not auth.has_team(user):
        return render(
            request, "pages/no_team.html", user, section,
            summary="Monarch is organised by team, and this account has no team set.",
        )

    # Which team's grid is on screen. A lead sees their own; an admin picks, with
    # the same shape of picker the queue uses.
    teams, selected_team = [], None
    try:
        teams = _viewable_teams(user)
        if teams:
            requested = request.query_params.get("team")
            selected_team = next((t for t in teams if str(t["id"]) == requested), teams[0])
    except Exception as exc:
        error = f"Could not read teams: {type(exc).__name__}"

    # month -> week count, so the form can say how many weeks a month holds and
    # the grid draws the real shape of the year rather than a flat twelve-by-five.
    shape = {m: len(idxs) for m, idxs in sorted(fiscal.month_weeks(selected_year).items())}

    rows, people = [], {}
    try:
        vacation.provision(selected_year)
        if auth.is_team_lead(user) and selected_team:
            rows = vacation.for_team(selected_team["id"], selected_year)
        else:
            rows = vacation.for_user(user["id"], selected_year)
        ids = [r["user_id"] for r in rows]
        people = sim.merge_users_by_ids(identity.users_by_ids(ids), ids)
    except Exception as exc:
        error = error or f"Could not read the vacation grid: {type(exc).__name__}"

    # One row per person, TOTALLED BY MONTH. A cell per week would be fifty-two
    # columns, which is unreadable at any width; the week-level detail that
    # actually gets acted on is the upcoming list below, where it carries real
    # dates. `months` is keyed by int so the template can index it directly.
    by_person = {}
    for row in rows:
        entry = by_person.setdefault(
            row["user_id"], {"user_id": row["user_id"], "months": {m: 0 for m in shape}})
        entry["months"][row["month_number"]] = (
            entry["months"].get(row["month_number"], 0) + float(row["hours"] or 0))
    grid = sorted(
        ({**e,
          "name": _name_for(people, e["user_id"]),
          "total": sum(e["months"].values())}
         for e in by_person.values()),
        key=lambda e: e["name"].lower(),
    )

    return render(
        request, "pages/vacation.html", user, section,
        error=error,
        note=note_for(request),
        grid=grid,
        shape=shape,
        month_labels=fiscal.MONTH_LABELS,
        selected_year=selected_year,
        year_choices=fiscal.year_choices(),
        teams=teams,
        selected=selected_team,
        is_lead_view=bool(auth.is_team_lead(user) and selected_team),
        # Planning information for whoever assigns work: who is away, soonest
        # first, with the week resolved to real dates.
        upcoming=[{**r, "name": _name_for(people, r["user_id"])}
                  for r in vacation.upcoming(rows)] if not error else [],
        slot_label=fiscal.slot_label,
        my_total=vacation.total_for_user(user["id"], selected_year) if not error else 0,
    )


async def team_kpis_page(request, user, section):
    """Which of the org-wide KPIs this team works to.

    NARROWING ONLY. A lead cannot add a KPI or retire one — that is Admin
    Settings, and they cannot reach it. Here they decide which of the existing
    ones their own team uses, and a globally retired KPI does not appear at all
    because it is off for everybody regardless.

    An administrator gets the same team picker the queue uses, so they can set
    this for any team rather than only their own (they usually have none).
    """
    error = None
    teams, selected = [], None
    try:
        teams = _viewable_teams(user)
    except Exception as exc:
        error = f"Could not read teams: {type(exc).__name__}"

    if not error and not teams:
        return render(
            request, "pages/no_team.html", user, section,
            summary=("Monarch is not switched on for any team you lead, so there "
                     "is no KPI selection to make yet."),
        )

    requested = request.query_params.get("team")
    selected = next((t for t in teams if str(t["id"]) == requested), teams[0] if teams else None)

    rows, disabled = [], set()
    try:
        if selected:
            disabled = kpi_queries.disabled_for_team(selected["id"])
            # Every ACTIVE KPI, each flagged on or off. Retired ones are absent:
            # they are unavailable everywhere and are not this page's to restore.
            rows = [{**kpi, "enabled": kpi["slug"] not in disabled}
                    for kpi in kpi_queries.active()]
    except Exception as exc:
        error = error or f"Could not read the KPI selection: {type(exc).__name__}"

    return render(
        request, "pages/team_kpis.html", user, section,
        error=error,
        note=note_for(request),
        teams=teams,
        selected=selected,
        rows=rows,
        enabled_count=sum(1 for r in rows if r["enabled"]),
        may_edit=(auth.can_edit_team_kpis(user, selected["id"]) if selected else False),
    )


async def admin_page(request, user, section):
    """Teams, and which service flag each one's queue watches.

    THE FLAG IS READ AND SHOWN, not assumed. This page previously rendered every
    team as "not configured" as a literal, which is how monarch_team_config
    stayed empty on the server while the queue reported, correctly but
    uselessly, that Monarch was not switched on for any team — with no way to
    switch it on that did not involve hand-written SQL.
    """
    teams, config_by_team, error = [], {}, None
    try:
        teams = identity.all_teams()
    except Exception as exc:
        error = f"Could not read the Metrics database: {type(exc).__name__}"
    try:
        config_by_team = team_config.all_config()
    except Exception as exc:
        error = error or f"Could not read Monarch's team settings: {type(exc).__name__}"

    # The change log. Read in its OWN try: a failure here must not take the team
    # settings down with it, because the settings are the half of this page
    # somebody came to change.
    entries, audit_error = [], None
    try:
        entries = [{**row,
                    "entity_label": audit.entity_label(row["entity"]),
                    "action_label": audit.action_label(row["action"]),
                    "path": audit.path_for(row["entity"], row["record_id"])}
                   for row in audit.recent(limit=100)]
    except Exception as exc:
        audit_error = f"Could not read the change log: {type(exc).__name__}"

    rows = []
    for team in teams:
        row = config_by_team.get(team["id"]) or {}
        flag = row.get("service_flag")
        rows.append({
            **team,
            "service_flag": flag,
            "flag_label": proposals.SERVICE_FLAG_LABELS.get(flag, flag),
            "enabled": bool(row.get("enabled")) if row else False,
            "configured": bool(row),
        })

    # The KPI vocabulary, with what still carries each one. Usage drives the
    # delete warning, so it is read here rather than left to the template to ask
    # for row by row.
    kpi_rows, kpi_error = [], None
    try:
        for kpi in kpi_queries.all_kpis():
            stats = kpi_queries.usage(kpi["slug"])
            kpi_rows.append({
                **kpi,
                **stats,
                "blockers": (kpi_queries.deletion_blockers(kpi["slug"])
                             if auth.can_delete_kpi(user) else ["Administrators only."]),
            })
    except Exception as exc:
        kpi_error = f"Could not read the KPI vocabulary: {type(exc).__name__}"

    return render(
        request, "pages/admin.html", user, section, teams=rows, error=error,
        note=note_for(request),
        entries=entries, audit_error=audit_error,
        kpi_rows=kpi_rows, kpi_error=kpi_error,
        kpi_tones=sorted(palette.TONE_COLOURS),
        may_delete_kpi=auth.can_delete_kpi(user),
        service_flags=sorted(proposals.SERVICE_FLAG_LABELS.items(), key=lambda kv: kv[1]),
    )
