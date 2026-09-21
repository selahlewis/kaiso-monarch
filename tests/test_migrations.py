"""Schema guarantees that must hold from the first commit.

Marked `postgres`: these run the real migration against a real database, which
is the only way they mean anything.
"""

import psycopg2
import pytest

pytestmark = pytest.mark.postgres


def _tables(conn):
    rows = conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
    ).fetchall()
    return {r["table_name"] for r in rows}


def test_migration_creates_monarch_tables(conn):
    tables = _tables(conn)
    for expected in ("monarch_projects", "monarch_assignments", "monarch_hours",
                     "monarch_updates", "monarch_audit", "monarch_team_config"):
        assert expected in tables


def test_migration_does_not_create_kaiso_tables(conn):
    """Monarch must never own users, teams, sessions or proposals.

    They live in the Metrics database. A duplicate here would be read by nobody
    and written by nobody, and would be very hard to notice - until two apps
    disagree about who someone is.
    """
    tables = _tables(conn)
    for forbidden in ("users", "teams", "sessions", "proposals", "clients", "opportunities"):
        assert forbidden not in tables, f"Monarch must not own {forbidden!r}"


def test_every_monarch_table_is_prefixed(conn):
    unprefixed = {t for t in _tables(conn)
                  if not t.startswith("monarch_") and t != "alembic_version"}
    assert not unprefixed, f"unprefixed tables in Monarch's database: {sorted(unprefixed)}"


def test_assignment_is_capped_at_two_people(conn):
    """UNIQUE (project_id, role) is the cap - enforced by the database, not by
    validation a future code path could bypass."""
    conn.execute(
        "INSERT INTO monarch_projects (crm_proposal_id, team_id, name) VALUES (?,?,?)",
        ("crm-1", 1, "Test project"),
    )
    pid = conn.execute(
        "SELECT id FROM monarch_projects WHERE crm_proposal_id=?", ("crm-1",)
    ).fetchone()["id"]
    conn.execute("INSERT INTO monarch_assignments (project_id, user_id, role) VALUES (?,?,?)",
                 (pid, 10, "primary"))
    conn.execute("INSERT INTO monarch_assignments (project_id, user_id, role) VALUES (?,?,?)",
                 (pid, 11, "secondary"))
    with pytest.raises(psycopg2.errors.UniqueViolation):
        conn.execute("INSERT INTO monarch_assignments (project_id, user_id, role) VALUES (?,?,?)",
                     (pid, 12, "primary"))
    conn.rollback()


def test_one_delivery_record_per_team_per_proposal(conn):
    """A shared engagement is two delivery records, one per team - but a team
    cannot pick the same proposal up twice."""
    conn.execute("INSERT INTO monarch_projects (crm_proposal_id, team_id, name) VALUES (?,?,?)",
                 ("crm-2", 1, "Shared engagement"))
    conn.execute("INSERT INTO monarch_projects (crm_proposal_id, team_id, name) VALUES (?,?,?)",
                 ("crm-2", 2, "Shared engagement"))
    with pytest.raises(psycopg2.errors.UniqueViolation):
        conn.execute("INSERT INTO monarch_projects (crm_proposal_id, team_id, name) VALUES (?,?,?)",
                     ("crm-2", 1, "Shared engagement"))
    conn.rollback()


def test_hours_cannot_be_negative(conn):
    conn.execute("INSERT INTO monarch_projects (crm_proposal_id, team_id, name) VALUES (?,?,?)",
                 ("crm-3", 1, "Hours project"))
    pid = conn.execute(
        "SELECT id FROM monarch_projects WHERE crm_proposal_id=?", ("crm-3",)
    ).fetchone()["id"]
    with pytest.raises(psycopg2.errors.CheckViolation):
        conn.execute(
            """INSERT INTO monarch_hours
               (project_id, user_id, fiscal_year, month_number, week_number, hours)
               VALUES (?,?,?,?,?,?)""",
            (pid, 10, "FY2026-2027", 10, 1, -5),
        )
    conn.rollback()


def test_soft_delete_columns_exist(conn):
    """Deletion is a soft delete: an audit row pointing at hours that no longer
    exist is a far weaker record than a retained row."""
    rows = conn.execute(
        """SELECT column_name FROM information_schema.columns
           WHERE table_name='monarch_projects'"""
    ).fetchall()
    cols = {r["column_name"] for r in rows}
    assert {"deleted_at", "deleted_by", "deletion_reason"} <= cols
