"""Member-created records: the three non-delivery pillars.

Revision ID: 0002_records
Revises: 0001_monarch_baseline
Create Date: 2026-09-14

MONARCH'S DATABASE ONLY, like every migration here. Nothing below creates,
alters or references `users`, `teams`, `sessions` or `proposals`.

WHY A SECOND TABLE RATHER THAN A COLUMN ON monarch_projects. A delivery project
is picked up from the CRM queue by a Team Lead, is keyed on a SuiteCRM id and is
assigned to people. A record is none of those things: a team member creates it
for themselves, it has no upstream system, and there is nobody to assign. Folding
both into one table would have meant `crm_proposal_id`, `delivery_status` and
every assignment row carrying "not applicable for half the rows", and a
`can_view_project` that had to ask which kind it was looking at first. Two tables
that each mean one thing.

WHAT THEY SHARE is hours and update notes, so those two tables now point at
EITHER a project or a record — exactly one, enforced by a CHECK rather than by
convention. That is the part that had to change here, and it is why this is a
migration rather than a new table on its own.

OPERATIONAL EXCELLENCE IS NOT A PILLAR HERE, and the CHECK constraint says so.
Hours under Operational Excellence are hours against a delivery project; a record
carrying that pillar would be a project entered by hand, bypassing the queue and
the snapshot that keeps it readable after a CRM purge.
"""

from alembic import op

revision = "0002_records"
down_revision = "0001_monarch_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── Records ───────────────────────────────────────────────────────────────
    # user_id and team_id are SOFT references to kaiso.users.id / kaiso.teams.id.
    # No FK: different database.
    #
    # team_id is copied from the creator at creation time rather than looked up
    # on read. That is deliberate denormalisation: a record belongs to the team
    # the work was done for, and someone moving team should not silently drag
    # their history across the boundary with them.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_records (
            id           SERIAL PRIMARY KEY,
            pillar       TEXT NOT NULL CHECK (pillar IN
                           ('quality_management',
                            'growth_of_market',
                            'training_personal_growth')),
            user_id      INTEGER NOT NULL,
            team_id      INTEGER NOT NULL,
            title        TEXT NOT NULL,
            description  TEXT,
            record_status TEXT NOT NULL DEFAULT 'in_progress'
                          CHECK (record_status IN ('in_progress','complete','on_hold')),
            start_date   DATE,
            target_date  DATE,
            deleted_at      TIMESTAMPTZ,
            deleted_by      INTEGER,
            deletion_reason TEXT,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_records_owner
            ON monarch_records (user_id, pillar) WHERE deleted_at IS NULL
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_records_team
            ON monarch_records (team_id, pillar) WHERE deleted_at IS NULL
    """)

    # ── Hours: against a project OR a record ──────────────────────────────────
    # The baseline's UNIQUE (project_id, ...) has to go, and not because the grid
    # coordinate stopped mattering. With project_id nullable, PostgreSQL treats
    # every NULL as distinct, so that constraint would permit unlimited duplicate
    # rows for record hours while still looking like it was doing its job. Two
    # partial unique indexes restore the guarantee on each side.
    op.execute("""
        DO $$
        DECLARE cname TEXT;
        BEGIN
            SELECT conname INTO cname FROM pg_constraint
             WHERE conrelid = 'monarch_hours'::regclass AND contype = 'u';
            IF cname IS NOT NULL THEN
                EXECUTE format('ALTER TABLE monarch_hours DROP CONSTRAINT %I', cname);
            END IF;
        END $$;
    """)
    op.execute("ALTER TABLE monarch_hours ALTER COLUMN project_id DROP NOT NULL")
    op.execute("""
        ALTER TABLE monarch_hours
            ADD COLUMN IF NOT EXISTS record_id INTEGER
                REFERENCES monarch_records(id) ON DELETE CASCADE
    """)
    # EXACTLY ONE. Not "at least one" — an hours row belonging to both a project
    # and a record has no meaning, and nothing downstream would know which total
    # to count it in.
    op.execute("""
        ALTER TABLE monarch_hours
            ADD CONSTRAINT ck_monarch_hours_one_target
            CHECK ((project_id IS NULL) <> (record_id IS NULL))
    """)
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_hours_project_grid
            ON monarch_hours (project_id, user_id, category,
                              fiscal_year, month_number, week_number)
            WHERE project_id IS NOT NULL
    """)
    # No `category` in the record key: a record already names its pillar, so the
    # category on these rows is DERIVED from it (see monarch.queries.records) and
    # including it would key the grid on a column that cannot vary.
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_hours_record_grid
            ON monarch_hours (record_id, user_id,
                              fiscal_year, month_number, week_number)
            WHERE record_id IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_hours_record
            ON monarch_hours (record_id) WHERE record_id IS NOT NULL
    """)

    # ── Update notes: against a project OR a record ───────────────────────────
    # Still append-only. Same CHECK, same reasoning.
    op.execute("ALTER TABLE monarch_updates ALTER COLUMN project_id DROP NOT NULL")
    op.execute("""
        ALTER TABLE monarch_updates
            ADD COLUMN IF NOT EXISTS record_id INTEGER
                REFERENCES monarch_records(id) ON DELETE CASCADE
    """)
    op.execute("""
        ALTER TABLE monarch_updates
            ADD CONSTRAINT ck_monarch_updates_one_target
            CHECK ((project_id IS NULL) <> (record_id IS NULL))
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_updates_record_recent
            ON monarch_updates (record_id, created_at DESC) WHERE record_id IS NOT NULL
    """)


def downgrade() -> None:
    # Rows referencing a record go with it — ON DELETE CASCADE has already
    # removed them by the time the columns are dropped.
    op.execute("DELETE FROM monarch_hours WHERE record_id IS NOT NULL")
    op.execute("DELETE FROM monarch_updates WHERE record_id IS NOT NULL")

    op.execute("ALTER TABLE monarch_updates DROP CONSTRAINT IF EXISTS ck_monarch_updates_one_target")
    op.execute("DROP INDEX IF EXISTS idx_monarch_updates_record_recent")
    op.execute("ALTER TABLE monarch_updates DROP COLUMN IF EXISTS record_id")
    op.execute("ALTER TABLE monarch_updates ALTER COLUMN project_id SET NOT NULL")

    op.execute("ALTER TABLE monarch_hours DROP CONSTRAINT IF EXISTS ck_monarch_hours_one_target")
    op.execute("DROP INDEX IF EXISTS uidx_monarch_hours_project_grid")
    op.execute("DROP INDEX IF EXISTS uidx_monarch_hours_record_grid")
    op.execute("DROP INDEX IF EXISTS idx_monarch_hours_record")
    op.execute("ALTER TABLE monarch_hours DROP COLUMN IF EXISTS record_id")
    op.execute("ALTER TABLE monarch_hours ALTER COLUMN project_id SET NOT NULL")
    op.execute("""
        ALTER TABLE monarch_hours
            ADD CONSTRAINT monarch_hours_grid_key
            UNIQUE (project_id, user_id, category, fiscal_year, month_number, week_number)
    """)

    op.execute("DROP TABLE IF EXISTS monarch_records CASCADE")
