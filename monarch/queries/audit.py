"""
monarch.queries.audit — the change log, in Monarch's own database.

RECORDS WHAT HAPPENED. IT DOES NOT GATE ANYTHING. Every function here is called
AFTER a permission check has already passed, so a missing audit row is a gap in
the log, never a hole in authorization. Writing it the other way round — a guard
that also logs — is how a logging failure becomes an outage.

`actor_name` is stored alongside `actor_id` on purpose. The id is a soft
reference to kaiso.users.id with no foreign key across the database boundary, so
the name cannot be joined back reliably — and an audit row that reads
"user 41 deleted it" is not an audit row anyone can act on a year later.

hours_at_deletion exists because a deletion's audit row has to record what was
made invisible, not merely that something was.
"""

from monarch.db import monarch_conn


# ── Vocabulary ────────────────────────────────────────────────────────────────
# The human spelling of what the writers above record. ONE table, following
# auth.ROLE_LABELS and kpis.LABELS: the route that writes an entity and
# the page that renders it are different modules, and a template inventing its
# own wording is how the same action comes to be called two things.
#
# An entity or action with no entry renders as its raw key rather than blank —
# an unlabelled row is still evidence, and hiding it would be the one failure an
# audit log must not have.

# THE ENTITY IS THE SUBJECT, NOT THE EVENT. Several entities share a label on
# purpose: `project`, `project_assignment`, `project_hours` and `project_update`
# all carry a project's id in record_id and a project's name in record_label, so
# the thing the row points AT is a project in every case. What differs is the
# verb, and that is the action's job.
#
# Splitting the noun across both columns is what produced "assigned assignment"
# and "added a note to project update" on the first pass — each half naming the
# same thing once.
ENTITY_LABELS = {
    "project": "project",
    "project_assignment": "project",
    "project_hours": "project",
    "project_update": "project",
    "work_item": "work item",
    "work_item_kpis": "work item",
    "record": "record",
    "record_hours": "record",
    "record_update": "record",
    "team_config": "team",
    "kpi": "KPI",
    "team_kpis": "KPI selection for team",
    # Absence, not work. Its own entity so the change log never reads as though
    # somebody's leave were somebody's hours.
    "vacation": "leave for",
}

# Verb phrases that read straight into the entity label above:
# "<who> assigned a resource to <project> <name>".
ACTION_LABELS = {
    "append": "added a note to",
    "assign": "assigned a resource to",
    "configure": "set",
    "create": "created",
    "retire": "retired",
    "restore": "restored",
    "delete": "deleted",
    "log": "logged hours on",
    "pick_up": "picked up",
    "rename": "renamed",
    "tag": "set the KPIs on",
    "status": "changed the status of",
    "unassign": "removed a resource from",
    "set": "recorded",
    "upsert": "configured",
}

# Which detail page an entity's record_id points at. Absent means the subject has
# no page of its own — a team's settings live on this very screen — and the row
# renders unlinked rather than pointing somewhere that 404s.
ENTITY_PATHS = {
    "project": "/projects",
    "project_assignment": "/projects",
    "project_hours": "/projects",
    "project_update": "/projects",
    "work_item": "/projects",
    "work_item_kpis": "/projects",
    "record": "/records",
    "record_hours": "/records",
    "record_update": "/records",
}


def entity_label(entity):
    return ENTITY_LABELS.get(entity, entity)


def action_label(action):
    return ACTION_LABELS.get(action, action)


def path_for(entity, record_id):
    """The subject's URL, or None when it has no page or no id."""
    prefix = ENTITY_PATHS.get(entity)
    return f"{prefix}/{record_id}" if prefix and record_id else None


def log(actor, entity, action, record_id=None, record_label=None,
        detail=None, hours_at_deletion=None):
    """Append one row. Never raises — see below.

    A failure to write the log must not fail the action that was already
    permitted and already done. The alternative is a user whose record WAS
    deleted being shown an error saying it was not.
    """
    actor = actor or {}
    try:
        with monarch_conn() as conn:
            conn.execute(
                """INSERT INTO monarch_audit
                       (actor_id, actor_name, entity, record_id, record_label,
                        action, detail, hours_at_deletion)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (actor.get("id"),
                 actor.get("full_name") or actor.get("username"),
                 entity, record_id, record_label, action, detail, hours_at_deletion),
            )
    except Exception:
        pass


def recent(limit=100):
    with monarch_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM monarch_audit ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
