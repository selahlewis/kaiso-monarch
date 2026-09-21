"""
monarch.queries.proposals — reads of the Metrics database's proposal mirror.

WHY A PROPOSAL REACHES MONARCH AT ALL: Metrics' CRM sync already derives a
per-service flag on every proposal, `svc_<service> = 1 if cost_<service> > 0`,
from SuiteCRM. Every proposal is costed even when the fee is waived, so the flag
is a reliable signal that a service is actually attached. Monarch reads it. There
is nothing to tick in SuiteCRM and nothing to write back.

Which flag a team watches is configuration, not code — `teams.monarch_service_flag`
holds it (SAO: svc_tech_advisory, BT: svc_business_advisory). A third team joining
is a row, not a release.

KEYED ON suitecrm_id, NEVER proposals.id. The sync purges proposals deleted in
the CRM and `proposals.id` is a SERIAL, so a row deleted and later re-synced
comes back under a different id. Metrics already carries four tables whose
linked_proposal_id gets silently NULLed by that purge. Monarch links on the
SuiteCRM id, which is stable, and snapshots what it needs — so a purge detaches a
project rather than gutting it, and a proposal that returns re-attaches on its
own.
"""

from monarch.db import kaiso_conn

# The service flags Metrics maintains. A team's configured flag is checked
# against this set before it reaches SQL: the column name cannot be parameterised
# and interpolating an unvalidated string into a query is how that becomes an
# injection point.
SERVICE_FLAGS = frozenset({
    "svc_business_development",
    "svc_business_advisory",
    "svc_tech_advisory",
    "svc_pm",
    "svc_procurement",
    "svc_contract_mgmt",
    "svc_software_dev",
    "svc_cybersecurity",
    "svc_change_mgmt",
    "svc_legal",
})

SERVICE_FLAG_LABELS = {
    "svc_tech_advisory": "Technical Advisory",
    "svc_business_advisory": "Business Advisory",
    "svc_pm": "Project Management",
    "svc_procurement": "Procurement",
    "svc_contract_mgmt": "Contract Management",
    "svc_software_dev": "Software Development",
    "svc_cybersecurity": "Cybersecurity",
    "svc_change_mgmt": "Change Management",
    "svc_legal": "Legal",
    "svc_business_development": "Business Development",
}

# The snapshot Monarch keeps its own copy of when a project is created. Listed
# once so the queue read and the snapshot write cannot drift apart.
SNAPSHOT_FIELDS = (
    "name", "client", "agency", "proposal_no", "total_cost_ttd",
    "kickoff_date", "planned_completion_date", "account_manager",
)


def _check_flag(flag: str) -> str:
    if flag not in SERVICE_FLAGS:
        raise ValueError(f"Unknown service flag {flag!r} — not one of Metrics' svc_* columns")
    return flag


def flagged_proposals(service_flag: str, limit: int = 200):
    """Proposals carrying a team's service flag, newest first.

    Returns everything flagged. Working out which of these Monarch has already
    picked up is a monarch-database question and is answered separately — the
    two cannot be joined, because they are different databases.
    """
    col = _check_flag(service_flag)
    with kaiso_conn() as conn:
        rows = conn.execute(
            f"""SELECT suitecrm_id, {", ".join(SNAPSHOT_FIELDS)},
                       status, bd_status, stage_status, client_signed_date, date_modified
                FROM proposals
                WHERE {col} = 1 AND suitecrm_id IS NOT NULL
                ORDER BY COALESCE(client_signed_date, date_modified, date_entered) DESC
                LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_proposal(suitecrm_id: str):
    """One proposal by its stable CRM id, or None if it has been purged."""
    with kaiso_conn() as conn:
        row = conn.execute(
            f"""SELECT suitecrm_id, {", ".join(SNAPSHOT_FIELDS)},
                       status, bd_status, stage_status, client_signed_date, date_modified
                FROM proposals WHERE suitecrm_id = ?""",
            (suitecrm_id,),
        ).fetchone()
        return dict(row) if row else None


def is_flagged(suitecrm_id: str, service_flag: str) -> bool:
    """Whether this proposal actually carries this team's service flag.

    THE PICK-UP PATH RE-ASKS THE DATABASE rather than trusting the form it
    rendered. The queue posts a proposal id and a team id; both are just strings
    in a request body, and without this check anyone signed in could pick up any
    proposal in the CRM mirror for a team whose queue it never appeared in. The
    flag goes through _check_flag first because a column name cannot be
    parameterised and this one reaches SQL by interpolation.
    """
    col = _check_flag(service_flag)
    with kaiso_conn() as conn:
        row = conn.execute(
            f"SELECT 1 AS ok FROM proposals WHERE suitecrm_id = ? AND {col} = 1",
            (suitecrm_id,),
        ).fetchone()
        return row is not None


def proposals_by_ids(suitecrm_ids):
    """Bulk fetch for attachment checking.

    A Monarch project whose id is absent from the result is DETACHED: its CRM
    record is gone. Derived on read rather than stored, so no reconciliation job
    exists to fall behind, and re-attachment needs no action at all.
    """
    ids = [i for i in suitecrm_ids if i]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with kaiso_conn() as conn:
        rows = conn.execute(
            f"""SELECT suitecrm_id, {", ".join(SNAPSHOT_FIELDS)}
                FROM proposals WHERE suitecrm_id IN ({placeholders})""",
            ids,
        ).fetchall()
        return {r["suitecrm_id"]: dict(r) for r in rows}
