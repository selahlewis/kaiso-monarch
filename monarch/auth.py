"""
monarch.auth — roles and permission predicates.

THE ROLE VOCABULARY IS SHARED WITH KAISO METRICS, because both apps read the
same `users.role` column out of the same Metrics database. A role added here and
not there is a role Metrics will fall back to its narrowest strip for, and vice
versa. Changing this tuple is a two-repo change.

`hod` was renamed to `management` for this unit: there was almost nothing an HoD
saw that a Team Lead did not already know. See scripts/grants.sql for the
accompanying UPDATE, and note it must be applied to the Metrics database, which
owns the column.

ROLE IS NOT TEAM. Which team's data a user sees comes from `users.team_id`, not
from their role — see monarch.nav for why this is kept apart. Encoding the team
in the role was tried in Metrics (a `team_abbr == "BD"` carve-out that split
every role in two) and removed; six nav strips turned out to be variations on
one question. Five roles, any number of teams.
"""

# ── Roles ─────────────────────────────────────────────────────────────────────
# 'member' is first because it is the FLOOR: the schema default, and what the CRM
# sync provisions. The default for a new account and the fallback for an unknown
# role are different things — see monarch.nav.strip_for.
#
# 'consulting' is the MONARCH-ONLY role: one account in the shared users table,
# one password, nothing duplicated and nothing to sync — but no access to Kaiso
# Metrics at all. It is for consulting staff who work engagements and have no
# business in the CRM pipeline.
#
# NAMED 'consulting', NOT 'delivery'. Operations already has a Delivery unit, and
# a role labelled Delivery in the admin picker would read as "that team" to
# everyone who saw it. The role names the work these accounts do, not the app's
# domain — Monarch tracks delivery, but this is not the Delivery unit's role.
#
# IT ONLY WORKS IF METRICS AGREES. Metrics must carry the same role with an EMPTY
# navigation strip, because its nav.strip_for FAILS OPEN: an unrecognised role
# falls back to the Executive strip, so adding this role here alone would hand
# these accounts the board view of Metrics rather than nothing. Refusing them at
# Metrics' login is not sufficient either — the session is shared, so someone who
# signs in at Monarch holds a cookie Metrics honours. The refusal has to be in
# Metrics' route guards. See scripts/grants.sql and the deployment notes.
ROLES = ("member", "consulting", "management", "executive", "system_admin")

DEFAULT_ROLE = ROLES[0]

# The human spelling of a role, everywhere one is shown. ONE table, so the rail
# and any future admin view cannot name the same role two ways.
ROLE_LABELS = {
    "member": "Member",
    "consulting": "Consulting",
    "management": "Management",
    "executive": "Executive",
    "system_admin": "System Admin",
}

# Roles that exist only to use Monarch. Named rather than spelled at call sites so
# the check cannot drift, and so the reason is written down once.
MONARCH_ONLY_ROLES = ("consulting",)


def is_monarch_only(user: dict) -> bool:
    return user.get("role") in MONARCH_ONLY_ROLES

# Roles that lead a team in Monarch: they hold the assignment queue and see every
# update for their own team. Named rather than spelled at each call site so the
# nav strip and the route guards share one definition.
TEAM_LEADERSHIP = ("management", "system_admin")


def role_label(user: dict) -> str:
    """"Management — SAO". The team is a DISPLAY concern, composed here.

    Deliberately not a stored string and not part of the role: a person moving
    team changes one integer, not their identity.
    """
    label = ROLE_LABELS.get(user.get("role"), ROLE_LABELS[DEFAULT_ROLE])
    abbr = user.get("team_abbr")
    return f"{label} — {abbr}" if abbr else label


# ── Predicates ────────────────────────────────────────────────────────────────


def is_team_lead(user: dict) -> bool:
    return user.get("role") in TEAM_LEADERSHIP


def can_admin(user: dict) -> bool:
    return user.get("role") == "system_admin"


def can_assign_resources(user: dict) -> bool:
    """Assigning people to a project is a Team Lead action."""
    return is_team_lead(user)


def has_team(user: dict) -> bool:
    """Whether this account can take part in Monarch at all.

    Accounts provisioned by the Metrics CRM sync arrive with team_id NULL, and
    Monarch is team-scoped throughout, so a team-less account has no queue to
    look at and cannot be assigned work. This is a real state, not an error —
    surface it as "an administrator must assign a team" rather than showing an
    empty screen.
    """
    return user.get("team_id") is not None


def can_view_project(user: dict, project: dict) -> bool:
    """Own team only. System admins see across teams.

    Every Monarch query is team-scoped, so this is a second gate rather than the
    only one — but a shared client engagement means two teams hold separate
    delivery records against one proposal, and the wrong one must never open.
    """
    if can_admin(user):
        return True
    return user.get("team_id") is not None and project.get("team_id") == user["team_id"]


def can_enter_hours(user: dict, project: dict, assignee_ids) -> bool:
    """Only the people actually assigned may log hours against a project.

    A Team Lead assigns the work; they do not log it on someone's behalf. Hours
    are an assertion by the person who did the work, and keeping authorship
    intact is what makes them worth anything downstream.
    """
    return user.get("id") in set(assignee_ids)


def can_manage_project(user: dict, project: dict) -> bool:
    """Assign, set status, delete. A Team Lead on that team, or an administrator.

    WIDER THAN can_enter_hours AND NARROWER THAN can_view_project, and both gaps
    are the point. A project has no single owner the way a record does — it is
    the team's work — so the lifecycle belongs to whoever holds the queue it came
    out of, and to nobody else on the team.
    """
    return can_view_project(user, project) and (is_team_lead(user) or can_admin(user))


def can_note_on_project(user: dict, project: dict, assignee_ids) -> bool:
    """Write an update note. The people assigned, plus whoever manages it.

    DELIBERATELY WIDER THAN can_enter_hours, and the difference is what each one
    means. Hours are an assertion about work someone personally did, so nobody
    logs them on another person's behalf. An update note is an assertion about
    the PROJECT — "client pushed kickoff to March" is a Team Lead's to write, and
    every note carries its author, so a wider gate costs no attribution.
    """
    return (can_enter_hours(user, project, assignee_ids)
            or can_manage_project(user, project))


# ── Vacation ──────────────────────────────────────────────────────────────────
# Absence, not work. It has no project and nobody to assign, so none of the
# project predicates apply — and the edit rule is deliberately NOT the hours rule.


def can_edit_vacation(user: dict, row: dict) -> bool:
    """The person themselves, or a Team Lead for that person's team.

    WIDER THAN can_enter_hours ON PURPOSE, and the difference is the point. Hours
    are an assertion about work someone personally did, so nobody records them on
    another person's behalf — a lead who disagrees takes it up with the author.
    Leave is not an assertion, it is a fact about a calendar: a lead correcting
    the week someone is away is fixing the schedule they plan against, not
    speaking for them.

    An administrator may edit across teams, matching can_manage_project — the two
    seeded admin accounts carry team_id NULL, so a team-scoped rule would leave
    the only accounts that exist on day one unable to correct anything.
    """
    if user.get("id") is not None and row.get("user_id") == user["id"]:
        return True
    if can_admin(user):
        return True
    return (is_team_lead(user)
            and user.get("team_id") is not None
            and row.get("team_id") == user["team_id"])


# ── The KPI vocabulary ────────────────────────────────────────────────────────
# ORG-WIDE, unlike everything else in this module. Every other predicate here is
# team-scoped; the KPI set is one list shared by every team, so these two take no
# work item and do no team check — there is nothing to scope them to.


def can_edit_kpi_vocabulary(user: dict) -> bool:
    """Add a KPI, or retire one. Team leads and executives.

    Wider than it looks: a team lead editing this changes the vocabulary for
    every team, not just their own. That is accepted deliberately — the people
    accountable for what the numbers mean are the ones who need to name them —
    but it is why the irreversible half is not here.
    """
    return user.get("role") in ("management", "executive", "system_admin")


def can_edit_team_kpis(user: dict, team_id) -> bool:
    """Switch a KPI on or off FOR ONE TEAM. A lead of that team, or an admin.

    TEAM-SCOPED, unlike can_edit_kpi_vocabulary above — which is the whole point
    of having both. A lead cannot add a KPI or retire one for anybody else; they
    decide which of the existing ones their own team uses. Narrowing, never
    widening: a globally retired KPI stays unavailable whatever a team says.

    Executives are absent deliberately. They shape the org-wide vocabulary
    because they are accountable for what the numbers mean; which KPIs a
    particular team works to is that team lead's business.
    """
    if can_admin(user):
        return True
    return (is_team_lead(user)
            and user.get("team_id") is not None
            and team_id is not None
            and int(team_id) == int(user["team_id"]))


def can_delete_kpi(user: dict) -> bool:
    """Permanently remove a KPI, and every attachment with it. ADMINS ONLY.

    Narrower than can_edit_kpi_vocabulary on purpose. Retiring is reversible and
    changes nothing about existing work items; deleting is neither. The one
    action that can strip a tag off work somebody already did belongs to the
    org-wide role, in the same place as every other global setting.
    """
    return can_admin(user)


# ── Work items ────────────────────────────────────────────────────────────────
# A work item is either CRM (pulled from the Metrics proposal queue) or LOCAL
# (created by somebody inside Monarch). Both live in monarch_projects; `origin`
# says which, and it is STORED rather than derived — see migration 0005 for why
# deriving it from crm_proposal_id would quietly hand a member edit rights over a
# detached client engagement.


def is_local(work_item: dict) -> bool:
    """Whether this item was created inside Monarch rather than pulled from the CRM.

    Reads the stored column and defaults to CRM for anything that somehow lacks
    one. The safe default: CRM is the NARROWER permission, so an unknown origin
    refuses a member rather than admitting one.
    """
    return work_item.get("origin") == "local"


def can_create_work_item(user: dict) -> bool:
    """Any team member may create a local work item. Executives may not.

    A team is required because an item is stamped with one at creation and
    team-scoped for every read after that — the same reason a team-less account
    has no queue.

    EXECUTIVES ARE EXCLUDED, carried over from the rule this replaces. They do not
    deliver work and do not appear in Monarch's assignment flow at all; giving
    them a create form would put hours in the scorecard against people who log
    none. The KPI change did not alter who delivers.
    """
    return user.get("role") != "executive" and has_team(user)


def can_edit_work_item(user: dict, work_item: dict) -> bool:
    """Rename or re-describe an item. LOCAL: its creator or a team lead.
    CRM: team leads only.

    Team-scoped either way through can_view_project, so a lead edits their own
    team's items and an administrator edits across teams.
    """
    if not can_view_project(user, work_item):
        return False
    if can_admin(user) or is_team_lead(user):
        return True
    return (is_local(work_item)
            and user.get("id") is not None
            and work_item.get("created_by") == user["id"])


def can_edit_kpis(user: dict, work_item: dict) -> bool:
    """Attach and detach KPIs. LOCAL: the creator, or a team lead.
    CRM: TEAM LEADS ONLY.

    THE CRM RULE IS THE POINT OF THIS FUNCTION. A Metrics-derived project
    represents a real client engagement, and which KPIs it counts toward is a
    reporting judgement — it belongs to whoever is accountable for the team's
    numbers, not to whoever happens to be assigned to the work. Being assigned to
    a project means you log hours against it; it does not mean you decide what it
    counts as.

    A LOCAL item is different because the person who created it is the person
    describing their own work, and nobody else has a prior claim on what it is.

    Deliberately the same shape as can_edit_work_item. They are kept as two
    functions rather than one alias because they answer different questions and
    are free to diverge — a later rule might let an assignee rename an item
    without letting them re-tag it.
    """
    if not can_view_project(user, work_item):
        return False
    if can_admin(user) or is_team_lead(user):
        return True
    return (is_local(work_item)
            and user.get("id") is not None
            and work_item.get("created_by") == user["id"])


