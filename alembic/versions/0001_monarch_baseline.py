"""Monarch baseline: team config, projects, assignments, hours, updates, audit.

Revision ID: 0001_monarch_baseline
Revises:
Create Date: 2026-09-09

THIS MIGRATION RUNS AGAINST MONARCH'S DATABASE ONLY. Monarch and Kaiso Metrics
are separate databases on the same server. Nothing here may create, alter or
reference `users`, `teams`, `sessions` or `proposals` — those belong to Metrics,
and Monarch's role has no rights over them. Every reference across that line is a
plain integer or text column with NO foreign key, because PostgreSQL cannot
enforce one across databases. Integrity there is application code's job.

Alembic is used purely as an ordered migration runner over raw SQL. There is no
ORM: data access is monarch.db, which speaks Metrics' ?-placeholder dialect.
Alembic is here because Metrics has no working migration path — its init_db() is
dead code and schema changes ride along inside the sync pipeline — and Monarch
holds hours nobody can reconstruct, so it needs a real history from commit one.
"""

from alembic import op

revision = "0001_monarch_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── Per-team configuration ────────────────────────────────────────────────
    # team_id is a SOFT reference to kaiso.teams.id. No FK: different database.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_team_config (
            team_id      INTEGER PRIMARY KEY,
            service_flag TEXT NOT NULL,
            enabled      BOOLEAN NOT NULL DEFAULT TRUE,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)

    # ── Delivery projects ─────────────────────────────────────────────────────
    # KEYED ON crm_proposal_id (SuiteCRM's stable id), NEVER on proposals.id:
    # Metrics' sync purges proposals deleted in the CRM, and proposals.id is a
    # SERIAL, so a row deleted and re-synced returns under a different id.
    #
    # The snapshot columns are not a cache to be refreshed — they are what keeps
    # a project readable after its CRM record is purged. Detachment is DERIVED on
    # read (no matching proposal), never stored, so re-attachment needs no job.
    #
    # UNIQUE (crm_proposal_id, team_id): one delivery record PER TEAM per
    # proposal. A proposal flagged for both Technical and Business Advisory is one
    # CRM record and two independent delivery efforts.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_projects (
            id                      SERIAL PRIMARY KEY,
            crm_proposal_id         TEXT,
            team_id                 INTEGER NOT NULL,
            name                    TEXT NOT NULL,
            client                  TEXT,
            agency                  TEXT,
            proposal_no             TEXT,
            total_cost_ttd          NUMERIC(14,2),
            kickoff_date            DATE,
            planned_completion_date DATE,
            account_manager         TEXT,
            delivery_status         TEXT NOT NULL DEFAULT 'queued'
                                    CHECK (delivery_status IN
                                      ('queued','assigned','in_progress','complete','on_hold')),
            deleted_at              TIMESTAMPTZ,
            deleted_by              INTEGER,
            deletion_reason         TEXT,
            created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_projects_proposal_team
            ON monarch_projects (crm_proposal_id, team_id)
            WHERE crm_proposal_id IS NOT NULL AND deleted_at IS NULL
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_projects_team
            ON monarch_projects (team_id) WHERE deleted_at IS NULL
    """)

    # ── Assignment ────────────────────────────────────────────────────────────
    # UNIQUE (project_id, role) is what caps a project at two people, one primary
    # and one secondary — enforced by the database rather than by validation that
    # can be bypassed. user_id is a soft reference to kaiso.users.id.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_assignments (
            id          SERIAL PRIMARY KEY,
            project_id  INTEGER NOT NULL REFERENCES monarch_projects(id) ON DELETE CASCADE,
            user_id     INTEGER NOT NULL,
            role        TEXT NOT NULL CHECK (role IN ('primary','secondary')),
            assigned_by INTEGER,
            assigned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (project_id, role),
            UNIQUE (project_id, user_id)
        )
    """)

    # ── Hours ─────────────────────────────────────────────────────────────────
    # `category` is a column rather than a table so Quality Management, Training
    # and the rest arrive later without a migration. Operational Excellence is
    # the only one in use at launch.
    #
    # The UNIQUE key is the whole grid coordinate, so re-entering a week updates
    # in place instead of accumulating duplicates.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_hours (
            id           SERIAL PRIMARY KEY,
            project_id   INTEGER NOT NULL REFERENCES monarch_projects(id) ON DELETE CASCADE,
            user_id      INTEGER NOT NULL,
            category     TEXT NOT NULL DEFAULT 'operational_excellence',
            fiscal_year  TEXT NOT NULL,
            month_number SMALLINT NOT NULL CHECK (month_number BETWEEN 1 AND 12),
            week_number  SMALLINT NOT NULL CHECK (week_number BETWEEN 1 AND 5),
            hours        NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (hours >= 0),
            source       TEXT NOT NULL DEFAULT 'manual'
                         CHECK (source IN ('manual','assisted')),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (project_id, user_id, category, fiscal_year, month_number, week_number)
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_hours_user_fy
            ON monarch_hours (user_id, fiscal_year)
    """)

    # ── Update notes ──────────────────────────────────────────────────────────
    # APPEND ONLY. Nothing is edited in place, so this table IS the change log
    # for updates — which is why there is no updated_at and no edit path.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_updates (
            id         SERIAL PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES monarch_projects(id) ON DELETE CASCADE,
            user_id    INTEGER NOT NULL,
            entry_date DATE NOT NULL,
            note       TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_updates_project_recent
            ON monarch_updates (project_id, created_at DESC)
    """)

    # ── Audit ─────────────────────────────────────────────────────────────────
    # Records what happened after a permission check has already passed; it does
    # not gate anything. hours_at_deletion exists because a deletion's audit row
    # has to record what was made invisible, not merely that something was.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_audit (
            id                 SERIAL PRIMARY KEY,
            actor_id           INTEGER,
            actor_name         TEXT,
            entity             TEXT NOT NULL,
            record_id          INTEGER,
            record_label       TEXT,
            action             TEXT NOT NULL,
            detail             TEXT,
            hours_at_deletion  NUMERIC(10,2),
            created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_audit_recent
            ON monarch_audit (created_at DESC)
    """)


def downgrade() -> None:
    for table in ("monarch_audit", "monarch_updates", "monarch_hours",
                  "monarch_assignments", "monarch_projects", "monarch_team_config"):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
