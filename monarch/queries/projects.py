"""
monarch.queries.projects — the delivery domain, in Monarch's own database.

WHAT A PROJECT IS, and why it is not a record. Delivery work reaches Monarch from
the CRM: a proposal carries a service flag, a Team Lead picks it up, and the
result is a project somebody is assigned to. That lifecycle is the whole
difference from monarch.queries.records, whose rows are created by their own
owner and have nobody to assign. See migration 0002 for why they are two tables.

KEYED ON crm_proposal_id, NEVER proposals.id — see monarch.queries.proposals.
The snapshot columns are copied at pick-up and never refreshed: they are not a
cache, they are what keeps a project readable after its CRM record is purged.
DETACHMENT IS DERIVED ON READ (no matching proposal), never stored, so there is
no reconciliation job to fall behind and re-attachment needs no action at all.

NO CROSS-DATABASE JOINS EXIST. An assignment's user_id and a project's team_id
are soft references into the Metrics database. Every function here returns those
ids; turning them into names is the caller's job, through
monarch.queries.identity. That is why `assignments_for` returns rows rather than
"Sharon Baptiste, primary" — the name lives in a database this connection cannot
see.
"""

from monarch.db import monarch_conn
from monarch.queries import kpis
from monarch.queries.proposals import SNAPSHOT_FIELDS

# HOURS NO LONGER CARRY A KPI. They used to: monarch_hours had a `category`
# column and every hour was filed under one module. KPI attribution now belongs
# to the WORK ITEM (monarch_work_item_kpis), so an hour is just an hour against a
# piece of work and the same hour can count toward several KPIs without being
# duplicated. Migration 0005 dropped the column.

# How a work item came to exist. STORED on the row, never derived from whether
# crm_proposal_id resolves — see migration 0005 and monarch.auth.is_local.
ORIGINS = ("crm", "local")

# Ordered as the lifecycle runs, because this tuple drives the status picker and
# the order it reads in should be a change here, not in a template.
DELIVERY_STATUSES = ("queued", "assigned", "in_progress", "complete", "on_hold")

DELIVERY_STATUS_LABELS = {
    "queued": "Queued",
    "assigned": "Assigned",
    "in_progress": "In progress",
    "complete": "Complete",
    "on_hold": "On hold",
}

# The two named SEATS, capped at one each by a partial unique index. A CRM work
# item is a client engagement: somebody is accountable and somebody backs them
# up, which is a model rather than a limit.
SEAT_ROLES = ("primary", "secondary")

# Everyone else. Uncapped, unordered, and implying no accountability — a workshop
# the whole team attends has no primary. See migration 0008.
CONTRIBUTOR = "contributor"

ASSIGNMENT_ROLES = SEAT_ROLES + (CONTRIBUTOR,)

ASSIGNMENT_ROLE_LABELS = {
    "primary": "Primary",
    "secondary": "Secondary",
    "contributor": "Contributor",
}


def _check_status(status: str) -> str:
    if status not in DELIVERY_STATUSES:
        raise ValueError(f"Unknown delivery status {status!r}")
    return status


def _check_role(role: str) -> str:
    """Reject anything the UNIQUE (project_id, role) cap would not police.

    The database caps a project at one primary and one secondary. It does NOT
    police the spelling — a third role name would simply create a third row and
    quietly lift the cap, which is the failure this exists to prevent.
    """
    if role not in ASSIGNMENT_ROLES:
        raise ValueError(f"Unknown assignment role {role!r} — not one of {ASSIGNMENT_ROLES}")
    return role


# ── Pick-up ───────────────────────────────────────────────────────────────────


def pick_up(proposal: dict, team_id: int) -> int:
    """Create this team's delivery project for a CRM proposal. Returns the id.

    The snapshot is taken FROM THE PROPOSAL PASSED IN, field by field out of
    proposals.SNAPSHOT_FIELDS, so the queue read and this write cannot drift onto
    different column sets.

    IDEMPOTENT BY DESIGN. uidx_monarch_projects_proposal_team already forbids a
    second live project for the same (proposal, team), so a double-submitted form
    returns the existing id instead of raising — two Team Leads clicking at once
    is an ordinary race, not an error anyone needs to see. A proposal flagged for
    two teams still yields two independent projects, which is the point of having
    team_id in the key at all.
    """
    crm_id = proposal.get("suitecrm_id")
    if not crm_id:
        raise ValueError("A proposal with no suitecrm_id cannot be picked up — "
                         "the CRM id is what survives a purge and re-sync.")
    name = (proposal.get("name") or "").strip()
    if not name:
        raise ValueError("A project needs a name.")

    existing = for_proposal(crm_id, team_id)
    if existing:
        return existing["id"]

    values = {f: proposal.get(f) for f in SNAPSHOT_FIELDS}
    values["name"] = name
    columns = ", ".join(SNAPSHOT_FIELDS)
    placeholders = ", ".join("?" for _ in SNAPSHOT_FIELDS)
    with monarch_conn() as conn:
        row = conn.execute(
            f"""INSERT INTO monarch_projects
                    (crm_proposal_id, team_id, origin, {columns})
                VALUES (?, ?, 'crm', {placeholders})
                RETURNING id""",
            (crm_id, team_id, *[values[f] for f in SNAPSHOT_FIELDS]),
        ).fetchone()
        return row["id"]


def create_local(name, team_id, created_by, description=None, kpi_slugs=()):
    """Create a work item somebody is raising inside Monarch. Returns the new id.

    NO SNAPSHOT AND NO CRM ID, because there is no proposal behind it. Every
    snapshot column is nullable and stays NULL; `name` is user-supplied rather
    than copied from anywhere.

    origin = 'local' is written EXPLICITLY rather than left to the column
    default. The default exists to backfill the rows that predate it; a new row
    should say what it is.

    KPIs are attached in the same transaction as the item, so an item cannot
    briefly exist untagged and be read in that state.

    THE CREATOR IS ASSIGNED AS PRIMARY, in that same transaction. Without it the
    feature does not work: hours may only be logged by someone assigned (see
    auth.can_enter_hours), and a local item is raised by the person about to do
    the work — so a member would create "SOW for WASA system" and immediately be
    refused when logging against it. A CRM item is different: it is picked up on
    someone else's behalf and a lead decides who takes it.

    The status therefore starts at 'assigned' rather than 'queued'. 'queued'
    means picked up with nobody on it, which is never true here.
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("A work item needs a name.")
    if team_id is None:
        raise ValueError("A work item belongs to a team.")
    slugs = kpis.check_slugs(kpi_slugs, team_id=team_id)

    with monarch_conn() as conn:
        row = conn.execute(
            """INSERT INTO monarch_projects
                   (team_id, origin, name, description, created_by, delivery_status)
               VALUES (?, 'local', ?, ?, ?, 'assigned')
               RETURNING id""",
            (team_id, name, (description or "").strip() or None, created_by),
        ).fetchone()
        project_id = row["id"]
        if created_by is not None:
            conn.execute(
                """INSERT INTO monarch_assignments (project_id, user_id, role, assigned_by)
                   VALUES (?,?,'primary',?)""",
                (project_id, created_by, created_by),
            )
        for slug in slugs:
            conn.execute(
                """INSERT INTO monarch_work_item_kpis (project_id, kpi_slug, added_by)
                   VALUES (?,?,?)
                   ON CONFLICT (project_id, kpi_slug) DO NOTHING""",
                (project_id, slug, created_by),
            )
        return project_id


# ── KPI tags ──────────────────────────────────────────────────────────────────
# Attached to the work ITEM, never to an hour. Every slug goes through
# monarch.queries.kpis.check_slugs before it reaches SQL, which rejects one that
# is unknown OR retired — a retired KPI keeps its existing attachments but takes
# no new ones. Since migration 0006 there is also a FOREIGN KEY to monarch_kpis,
# so an unknown slug is refused by the database as well; the Python check remains
# because it is the only thing that knows the difference between unknown and
# retired.


def kpis_for(project_id):
    """The slugs attached to one item, in canonical order."""
    with monarch_conn() as conn:
        rows = conn.execute(
            "SELECT kpi_slug FROM monarch_work_item_kpis WHERE project_id = ?",
            (project_id,),
        ).fetchall()
    return kpis.check_slugs([r["kpi_slug"] for r in rows],
                            allow=[r["kpi_slug"] for r in rows])


def kpis_for_projects(project_ids):
    """{project_id: [slugs]} for a list of items, in one query."""
    ids = [i for i in project_ids if i]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with monarch_conn() as conn:
        rows = conn.execute(
            f"""SELECT project_id, kpi_slug FROM monarch_work_item_kpis
                WHERE project_id IN ({placeholders})""",
            ids,
        ).fetchall()
    out = {}
    for row in rows:
        out.setdefault(row["project_id"], []).append(row["kpi_slug"])
    return {pid: kpis.check_slugs(slugs, allow=slugs) for pid, slugs in out.items()}


def set_kpis(project_id, slugs, added_by=None):
    """Replace an item's tags with exactly this set.

    A REPLACE RATHER THAN AN ADD, because the editor submits the whole selection:
    anything not in it was deselected, and a function that only ever added would
    make a KPI impossible to remove. The composite primary key still stops a
    duplicate arriving within one call.

    ALREADY-ATTACHED SLUGS ARE PERMITTED EVEN IF RETIRED. A retired KPI cannot be
    newly attached, but an item that already carries one must survive an edit to
    its other tags — otherwise saving any change would silently strip the
    historical tag that greying exists to preserve.
    """
    # Scoped to the item's own team, so a KPI that team has switched off cannot
    # be newly attached — while anything already on the item survives the edit.
    item = get(project_id) or {}
    wanted = kpis.check_slugs(slugs, allow=kpis_for(project_id),
                              team_id=item.get("team_id"))
    with monarch_conn() as conn:
        if wanted:
            placeholders = ",".join("?" for _ in wanted)
            conn.execute(
                f"""DELETE FROM monarch_work_item_kpis
                    WHERE project_id = ? AND kpi_slug NOT IN ({placeholders})""",
                (project_id, *wanted),
            )
            for slug in wanted:
                conn.execute(
                    """INSERT INTO monarch_work_item_kpis (project_id, kpi_slug, added_by)
                       VALUES (?,?,?)
                       ON CONFLICT (project_id, kpi_slug) DO NOTHING""",
                    (project_id, slug, added_by),
                )
        else:
            conn.execute("DELETE FROM monarch_work_item_kpis WHERE project_id = ?",
                         (project_id,))
    return wanted


def update_details(project_id, name, description=None):
    """Rename or re-describe a work item."""
    name = (name or "").strip()
    if not name:
        raise ValueError("A work item needs a name.")
    with monarch_conn() as conn:
        conn.execute(
            """UPDATE monarch_projects
               SET name = ?, description = ?, updated_at = NOW()
               WHERE id = ?""",
            (name, (description or "").strip() or None, project_id),
        )


def for_proposal(crm_proposal_id: str, team_id: int):
    """This team's live project for a CRM proposal, or None."""
    with monarch_conn() as conn:
        row = conn.execute(
            """SELECT * FROM monarch_projects
               WHERE crm_proposal_id = ? AND team_id = ? AND deleted_at IS NULL""",
            (crm_proposal_id, team_id),
        ).fetchone()
        return dict(row) if row else None


def picked_up_map(team_id: int) -> dict:
    """{crm_proposal_id: project row} for one team — what the queue marks as taken.

    The queue lists proposals out of the Metrics database and this comes out of
    Monarch's. They are different databases and cannot be joined, so the queue
    view overlays the two in Python. One query rather than one per row.
    """
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM monarch_projects
               WHERE team_id = ? AND deleted_at IS NULL AND crm_proposal_id IS NOT NULL""",
            (team_id,),
        ).fetchall()
        return {r["crm_proposal_id"]: dict(r) for r in rows}


# ── Reads ─────────────────────────────────────────────────────────────────────


def get(project_id):
    """One live project, or None if it does not exist or has been deleted."""
    with monarch_conn() as conn:
        row = conn.execute(
            "SELECT * FROM monarch_projects WHERE id = ? AND deleted_at IS NULL",
            (project_id,),
        ).fetchone()
        return dict(row) if row else None


def for_team(team_id):
    """Every live project on one team, with hours totalled across everyone."""
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT p.*, COALESCE(SUM(h.hours), 0) AS total_hours
               FROM monarch_projects p
               LEFT JOIN monarch_hours h ON h.project_id = p.id
               WHERE p.team_id = ? AND p.deleted_at IS NULL
               GROUP BY p.id
               ORDER BY p.created_at DESC""",
            (team_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def all_projects():
    """Every live project, any team. The administrator's cross-team read."""
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT p.*, COALESCE(SUM(h.hours), 0) AS total_hours
               FROM monarch_projects p
               LEFT JOIN monarch_hours h ON h.project_id = p.id
               WHERE p.deleted_at IS NULL
               GROUP BY p.id
               ORDER BY p.created_at DESC""",
        ).fetchall()
        return [dict(r) for r in rows]


def created_by(user_id):
    """Local work items this person raised, newest first, with their own hours.

    LOCAL ONLY. A CRM item is picked up rather than created, and its created_by is
    NULL, so this is the list of things somebody chose to start — which is what
    "mine" means on My Work.
    """
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT p.*, COALESCE(SUM(h.hours), 0) AS my_hours
               FROM monarch_projects p
               LEFT JOIN monarch_hours h
                 ON h.project_id = p.id AND h.user_id = ?
               WHERE p.created_by = ? AND p.origin = 'local' AND p.deleted_at IS NULL
               GROUP BY p.id
               ORDER BY p.created_at DESC""",
            (user_id, user_id),
        ).fetchall()
        return [dict(r) for r in rows]


def for_user(user_id):
    """Live projects this person is assigned to, with THEIR OWN hours totalled.

    `my_hours` is deliberately this user's own total and not the project's: My
    Work is the page someone opens to see what they have logged, and showing a
    project total there reads as a personal figure and inflates it by whatever
    the other assignee entered. The project total is on the project page, where
    it is labelled as one.
    """
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT p.*, a.role AS assignment_role,
                      COALESCE(SUM(h.hours), 0) AS my_hours
               FROM monarch_projects p
               JOIN monarch_assignments a
                 ON a.project_id = p.id AND a.user_id = ?
               LEFT JOIN monarch_hours h
                 ON h.project_id = p.id AND h.user_id = ?
               WHERE p.deleted_at IS NULL
               GROUP BY p.id, a.role
               ORDER BY p.created_at DESC""",
            (user_id, user_id),
        ).fetchall()
        return [dict(r) for r in rows]


# ── Assignment ────────────────────────────────────────────────────────────────


def assignments_for(project_id):
    """This project's assignment rows, primary first.

    Returns user_ids, not names — the name is in the Metrics database and this
    connection cannot see it. See the module docstring.
    """
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM monarch_assignments
               WHERE project_id = ?
               ORDER BY CASE role WHEN 'primary' THEN 0
                                  WHEN 'secondary' THEN 1 ELSE 2 END, user_id""",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def assignments_for_projects(project_ids):
    """{project_id: [assignment rows]} for a list of projects, in one query."""
    ids = [i for i in project_ids if i]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with monarch_conn() as conn:
        rows = conn.execute(
            f"""SELECT * FROM monarch_assignments
                WHERE project_id IN ({placeholders})
                ORDER BY CASE role WHEN 'primary' THEN 0
                                   WHEN 'secondary' THEN 1 ELSE 2 END, user_id""",
            ids,
        ).fetchall()
    out = {}
    for row in rows:
        out.setdefault(row["project_id"], []).append(dict(row))
    return out


def assignee_ids(project_id):
    """Just the user ids — what auth.can_enter_hours takes."""
    return [a["user_id"] for a in assignments_for(project_id)]


def assign(project_id, user_id, role, assigned_by=None):
    """Put one person in one seat. Replaces whoever held it.

    TWO CONSTRAINTS, TWO MEANINGS, and both are load-bearing:
      UNIQUE (project_id, role)     caps the project at one primary, one secondary
      UNIQUE (project_id, user_id)  stops one person holding both seats

    The first is an upsert — reassigning the primary seat is an ordinary act. The
    second is not, and must not be turned into one: silently moving someone from
    secondary to primary on a form that said "assign primary" would vacate a seat
    nobody asked to vacate. So that case is removed first, deliberately, in the
    same transaction.

    A project sitting at 'queued' moves to 'assigned' here, because that is what
    the status means and leaving it behind makes the queue lie. Any later status
    is left alone: assigning a second resource to work already in progress must
    not walk it backwards.
    """
    if role not in SEAT_ROLES:
        raise ValueError(f"{role!r} is not a seat — use set_assignees for contributors")
    with monarch_conn() as conn:
        # Same person, other seat. Vacating it explicitly rather than letting the
        # UNIQUE (project_id, user_id) collision decide which one they end up in.
        conn.execute(
            "DELETE FROM monarch_assignments WHERE project_id = ? AND user_id = ? AND role <> ?",
            (project_id, user_id, role),
        )
        conn.execute(
            # The conflict target must repeat the partial index's predicate:
            # since 0008 the uniqueness on (project_id, role) holds for the two
            # SEATS only, and PostgreSQL will not match a partial index without
            # being told which one.
            """INSERT INTO monarch_assignments (project_id, user_id, role, assigned_by)
               VALUES (?,?,?,?)
               ON CONFLICT (project_id, role) WHERE role IN ('primary','secondary')
               DO UPDATE SET user_id = EXCLUDED.user_id,
                             assigned_by = EXCLUDED.assigned_by,
                             assigned_at = NOW()""",
            (project_id, user_id, role, assigned_by),
        )
        conn.execute(
            """UPDATE monarch_projects
               SET delivery_status = 'assigned', updated_at = NOW()
               WHERE id = ? AND delivery_status = 'queued'""",
            (project_id,),
        )


def set_assignees(project_id, user_ids, assigned_by=None):
    """Make the people on this item exactly `user_ids`. Returns (added, removed).

    FOR A LOCALLY-RAISED ITEM, where "who is on this" is a flat list rather than
    two seats — a workshop the whole team attends has no primary and no
    secondary, and making people raise the same work item several times to record
    attendance was the schema forcing them to lie to it.

    EXISTING SEATS ARE PRESERVED. Somebody already primary who is still in the
    list keeps that role; only people being ADDED come in as contributors. A local
    item that started life with a primary (every one created before 0008 did) is
    therefore not quietly reshuffled by an unrelated save.

    Nobody is removed for being a seat-holder: the list is the list.
    """
    wanted = {int(u) for u in (user_ids or ()) if u not in (None, "")}
    with monarch_conn() as conn:
        held = {r["user_id"]: r["role"] for r in conn.execute(
            "SELECT user_id, role FROM monarch_assignments WHERE project_id = ?",
            (project_id,),
        ).fetchall()}

        removed = sorted(set(held) - wanted)
        for user_id in removed:
            conn.execute(
                "DELETE FROM monarch_assignments WHERE project_id = ? AND user_id = ?",
                (project_id, user_id),
            )

        added = sorted(wanted - set(held))
        for user_id in added:
            conn.execute(
                """INSERT INTO monarch_assignments (project_id, user_id, role, assigned_by)
                   VALUES (?,?,?,?)
                   ON CONFLICT (project_id, user_id) DO NOTHING""",
                (project_id, user_id, CONTRIBUTOR, assigned_by),
            )

        # Same transition the seat path makes: work with somebody on it is not
        # queued any more. A later status is left alone rather than walked back.
        if wanted:
            conn.execute(
                """UPDATE monarch_projects
                   SET delivery_status = 'assigned', updated_at = NOW()
                   WHERE id = ? AND delivery_status = 'queued'""",
                (project_id,),
            )
    return added, removed


def unassign(project_id, role):
    """Vacate one seat. Hours already logged by that person are untouched.

    Deliberately NOT a delete of their hours: they did the work, and an
    assignment is who may log going forward, not a claim about the past.
    """
    _check_role(role)
    with monarch_conn() as conn:
        conn.execute(
            "DELETE FROM monarch_assignments WHERE project_id = ? AND role = ?",
            (project_id, role),
        )


# ── Status and deletion ───────────────────────────────────────────────────────


def set_status(project_id, status):
    _check_status(status)
    with monarch_conn() as conn:
        conn.execute(
            "UPDATE monarch_projects SET delivery_status = ?, updated_at = NOW() WHERE id = ?",
            (status, project_id),
        )


def soft_delete(project_id, deleted_by, reason=None):
    """Hide a project without removing its hours.

    SOFT, because the hours underneath are original records that exist nowhere
    else — there is no upstream system to re-import them from. The audit row
    carries the total at the moment of deletion; see monarch.queries.audit.
    """
    with monarch_conn() as conn:
        conn.execute(
            """UPDATE monarch_projects
               SET deleted_at = NOW(), deleted_by = ?, deletion_reason = ?
               WHERE id = ? AND deleted_at IS NULL""",
            (deleted_by, (reason or "").strip() or None, project_id),
        )


# ── Hours against a project ───────────────────────────────────────────────────


def log_hours(project_id, user_id, fiscal_year, month_number, week_number, hours):
    """Upsert one cell of the hours grid for a project.

    THERE IS NO CATEGORY ANY MORE. An hour belongs to a work item, and the work
    item carries the KPIs — so the same hour counts toward every KPI attached to
    the item, without the row being duplicated or a caller being trusted to pick
    one. See monarch.kpis.

    Re-entering a week UPDATES that cell rather than adding a second row — the
    partial unique index from migration 0002 is the grid coordinate.
    """
    with monarch_conn() as conn:
        conn.execute(
            """INSERT INTO monarch_hours
                   (project_id, user_id, fiscal_year,
                    month_number, week_number, hours)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT (project_id, user_id,
                            fiscal_year, month_number, week_number)
                 WHERE project_id IS NOT NULL
               DO UPDATE SET hours = EXCLUDED.hours, updated_at = NOW()""",
            (project_id, user_id, fiscal_year,
             month_number, week_number, hours),
        )


def hours_for(project_id):
    """Every hours row on this project, everyone's, newest period first."""
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM monarch_hours WHERE project_id = ?
               ORDER BY fiscal_year DESC, month_number DESC, week_number DESC""",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def total_hours(project_id):
    with monarch_conn() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(hours), 0) AS total FROM monarch_hours WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        return row["total"] if row else 0


def hours_by_user(project_id):
    """{user_id: total} — who has logged what, for the project page's breakdown."""
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT user_id, COALESCE(SUM(hours), 0) AS total
               FROM monarch_hours WHERE project_id = ?
               GROUP BY user_id""",
            (project_id,),
        ).fetchall()
        return {r["user_id"]: r["total"] for r in rows}


# ── Update notes against a project ────────────────────────────────────────────


def add_update(project_id, user_id, entry_date, note):
    """Append one dated note. APPEND ONLY — there is no edit path, by design."""
    note = (note or "").strip()
    if not note:
        raise ValueError("An update needs a note.")
    with monarch_conn() as conn:
        conn.execute(
            """INSERT INTO monarch_updates (project_id, user_id, entry_date, note)
               VALUES (?,?,?,?)""",
            (project_id, user_id, entry_date, note),
        )


def updates_for(project_id, limit=50):
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM monarch_updates WHERE project_id = ?
               ORDER BY entry_date DESC, created_at DESC LIMIT ?""",
            (project_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def updates_for_team(team_id, limit=100):
    """Every project update across one team, newest first, with the project name.

    The project name is joined from monarch_projects — same database, so this one
    IS a SQL join. The author's name is not: user_id is a soft reference across
    the database line and the caller resolves it.
    """
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT u.*, p.name AS project_name, p.team_id
               FROM monarch_updates u
               JOIN monarch_projects p ON p.id = u.project_id
               WHERE p.team_id = ? AND p.deleted_at IS NULL
               ORDER BY u.entry_date DESC, u.created_at DESC
               LIMIT ?""",
            (team_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def all_updates(limit=100):
    """Every project update, any team. The administrator's cross-team read."""
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT u.*, p.name AS project_name, p.team_id
               FROM monarch_updates u
               JOIN monarch_projects p ON p.id = u.project_id
               WHERE p.deleted_at IS NULL
               ORDER BY u.entry_date DESC, u.created_at DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
