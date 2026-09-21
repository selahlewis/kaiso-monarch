"""
monarch.queries.team_config — per-team Monarch settings, in Monarch's database.

This is configuration Monarch owns, so it lives here rather than as a column on
Metrics' `teams` table: Monarch's role cannot write to that database, and it
should not be able to. `team_id` is a SOFT reference to kaiso.teams.id — no
foreign key exists or can exist across two databases, so a row here may outlive
the team it names. Reads join in application code and tolerate the miss.

Which service flag a team watches (SAO: Technical Advisory, BT: Business
Advisory) is a row, not a release. A third team enabling Monarch is an INSERT.
"""

from monarch.db import monarch_conn
from monarch.queries.proposals import SERVICE_FLAGS


def get(team_id: int):
    with monarch_conn() as conn:
        row = conn.execute(
            """SELECT team_id, service_flag, enabled
               FROM monarch_team_config WHERE team_id = ?""",
            (team_id,),
        ).fetchone()
        return dict(row) if row else None


def all_config() -> dict:
    with monarch_conn() as conn:
        rows = conn.execute(
            "SELECT team_id, service_flag, enabled FROM monarch_team_config"
        ).fetchall()
        return {r["team_id"]: dict(r) for r in rows}


def service_flag_for(team_id: int):
    """The flag this team's queue watches, or None if Monarch is off for them."""
    row = get(team_id)
    if not row or not row.get("enabled"):
        return None
    return row.get("service_flag")


def upsert(team_id: int, service_flag: str, enabled: bool = True):
    if service_flag not in SERVICE_FLAGS:
        raise ValueError(f"Unknown service flag {service_flag!r}")
    with monarch_conn() as conn:
        conn.execute(
            """INSERT INTO monarch_team_config (team_id, service_flag, enabled)
               VALUES (?,?,?)
               ON CONFLICT (team_id) DO UPDATE
                 SET service_flag = EXCLUDED.service_flag,
                     enabled      = EXCLUDED.enabled""",
            (team_id, service_flag, enabled),
        )
