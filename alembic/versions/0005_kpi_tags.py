"""KPIs become tags on work items, and records fold into projects.

Revision ID: 0005_kpi_tags
Revises: 0004_vacation
Create Date: 2026-09-16

MONARCH'S DATABASE ONLY. Nothing here creates, alters or references `users`,
`teams`, `sessions` or `proposals`; a test asserts the boundary.

THE HIERARCHY INVERTS. Until now a KPI was a container and hours were logged
*under* one: monarch_hours carried `category`, and a member-created record
carried a `pillar`. Now a WORK ITEM is the thing and a KPI is a label on it, so a
piece of work can count toward several and its attribution can change without the
work moving. That is what monarch_work_item_kpis is for.

RECORDS BECOME LOCAL WORK ITEMS. monarch_records was "created by a user inside
Monarch, no CRM, takes hours and update notes" — which is exactly what this change
calls a LOCAL work item. Keeping both would leave Monarch with two overlapping
answers to "where does my work go". So monarch_projects gains `origin`, and the
records table goes.

`origin` IS STORED, NEVER DERIVED FROM crm_proposal_id IS NULL. This is the part
worth being careful about. A purged CRM proposal leaves its project DETACHED —
crm_proposal_id still set, no matching proposal — and detachment is already
derived on read. If origin were derived the same way, a detached CRM project
would start reading as local, and an ordinary member would silently gain the right
to edit the KPIs of a real client engagement. Origin is a fact about how the item
was created; it never changes.

THIS MIGRATION REFUSES TO RUN OVER DATA. Dropping `category` and dropping
monarch_records are both lossy, and the deployment was expected to hold neither.
Rather than trust that, each drop is guarded by a check that raises and rolls the
whole migration back. Alembic runs this in a transaction, so a refusal leaves the
schema exactly as it was.
"""

from alembic import op

revision = "0005_kpi_tags"
down_revision = "0004_vacation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── Guards ────────────────────────────────────────────────────────────────
    # A count, not an assumption. If either fires, this needs a data migration
    # that decides where the existing rows go — not a DROP.
    op.execute("""
        DO $$
        DECLARE n bigint;
        BEGIN
            SELECT count(*) INTO n FROM monarch_hours;
            IF n <> 0 THEN
                RAISE EXCEPTION
                  'monarch_hours holds % row(s). Dropping `category` would discard '
                  'their KPI attribution. This migration expects an empty table; '
                  'write a data migration that maps each row onto a work-item tag '
                  'before dropping the column.', n;
            END IF;

            SELECT count(*) INTO n FROM monarch_records;
            IF n <> 0 THEN
                RAISE EXCEPTION
                  'monarch_records holds % row(s). They would become local work '
                  'items, not disappear. Write the INSERT ... SELECT that moves '
                  'them into monarch_projects with origin = ''local'' before '
                  'dropping the table.', n;
            END IF;
        END $$;
    """)

    # ── 1. Work items gain an origin and an author ────────────────────────────
    # DEFAULT 'crm' backfills correctly: every project that exists today was
    # picked up from the proposal queue.
    op.execute("""
        ALTER TABLE monarch_projects
            ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'crm'
    """)
    op.execute("""
        ALTER TABLE monarch_projects
            DROP CONSTRAINT IF EXISTS ck_monarch_projects_origin
    """)
    op.execute("""
        ALTER TABLE monarch_projects
            ADD CONSTRAINT ck_monarch_projects_origin
            CHECK (origin IN ('crm','local'))
    """)
    # Soft reference to kaiso.users.id. No FK: different database.
    op.execute("ALTER TABLE monarch_projects ADD COLUMN IF NOT EXISTS created_by INTEGER")
    # A CRM item describes itself through its snapshot; a local one has nothing to
    # copy from, so it carries a sentence of its own. Nullable: optional on the
    # form, and absent on every row that predates this.
    op.execute("ALTER TABLE monarch_projects ADD COLUMN IF NOT EXISTS description TEXT")
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_projects_origin
            ON monarch_projects (team_id, origin) WHERE deleted_at IS NULL
    """)

    # A LOCAL ITEM HAS NO SNAPSHOT. Every snapshot column is already nullable —
    # only `name` is NOT NULL, and a local item supplies its own. Asserted rather
    # than assumed, because a NOT NULL added later on any of these would break
    # local creation with a constraint error nobody would expect.
    op.execute("""
        DO $$
        DECLARE bad text;
        BEGIN
            SELECT string_agg(column_name, ', ') INTO bad
            FROM information_schema.columns
            WHERE table_name = 'monarch_projects'
              AND is_nullable = 'NO'
              AND column_name IN ('client','agency','proposal_no','total_cost_ttd',
                                  'kickoff_date','planned_completion_date','account_manager');
            IF bad IS NOT NULL THEN
                RAISE EXCEPTION 'snapshot column(s) % are NOT NULL; a local work '
                                'item has no proposal to fill them from', bad;
            END IF;
        END $$;
    """)

    # ── 2. The KPI tags ───────────────────────────────────────────────────────
    # The composite primary key is what stops the same KPI being attached twice —
    # a database guarantee rather than a validation that can be bypassed.
    #
    # NO FOREIGN KEY ON kpi_slug. The canonical set lives in monarch/kpis.py, so
    # there is nothing here to point at; monarch.kpis.check_slug is the guard, and
    # every write path calls it.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_work_item_kpis (
            project_id INTEGER NOT NULL REFERENCES monarch_projects(id) ON DELETE CASCADE,
            kpi_slug   TEXT NOT NULL,
            added_by   INTEGER,
            added_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (project_id, kpi_slug)
        )
    """)
    # The read that matters the other way round: every item carrying one KPI.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_work_item_kpis_slug
            ON monarch_work_item_kpis (kpi_slug)
    """)

    # ── 3. Hours lose their category ──────────────────────────────────────────
    # Attribution now comes from the work item, so the column is redundant. It is
    # part of the grid's unique index, which therefore has to be rebuilt without
    # it — dropping the column alone would take the index with it and leave the
    # grid coordinate unenforced.
    op.execute("DROP INDEX IF EXISTS uidx_monarch_hours_project_grid")
    op.execute("ALTER TABLE monarch_hours DROP COLUMN IF EXISTS category")
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_hours_project_grid
            ON monarch_hours (project_id, user_id, fiscal_year, month_number, week_number)
            WHERE project_id IS NOT NULL
    """)

    # ── 4. Records fold away ──────────────────────────────────────────────────
    # Hours and update notes pointed at EITHER a project or a record, enforced by
    # a CHECK. With records gone they point at a project, full stop — so the
    # CHECK, the record columns and their indexes go, and project_id becomes NOT
    # NULL again, which is what it was before 0002.
    op.execute("ALTER TABLE monarch_hours DROP CONSTRAINT IF EXISTS ck_monarch_hours_one_target")
    op.execute("ALTER TABLE monarch_updates DROP CONSTRAINT IF EXISTS ck_monarch_updates_one_target")
    op.execute("DROP INDEX IF EXISTS uidx_monarch_hours_record_grid")
    op.execute("DROP INDEX IF EXISTS idx_monarch_hours_record")
    op.execute("DROP INDEX IF EXISTS idx_monarch_updates_record_recent")
    op.execute("ALTER TABLE monarch_hours DROP COLUMN IF EXISTS record_id")
    op.execute("ALTER TABLE monarch_updates DROP COLUMN IF EXISTS record_id")
    op.execute("ALTER TABLE monarch_hours ALTER COLUMN project_id SET NOT NULL")
    op.execute("ALTER TABLE monarch_updates ALTER COLUMN project_id SET NOT NULL")
    op.execute("DROP TABLE IF EXISTS monarch_records CASCADE")


def downgrade() -> None:
    """Rebuild 0002's shape. The KPI tags are dropped; nothing recreates them.

    Records come back as an EMPTY table. This migration refuses to run over
    existing records in the first place, so there are none to restore — a
    downgrade that invented rows would be worse than one that does not.
    """
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_records (
            id           SERIAL PRIMARY KEY,
            pillar       TEXT NOT NULL CHECK (pillar IN
                           ('quality_management','growth_of_market','training_personal_growth')),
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
    op.execute("""CREATE INDEX IF NOT EXISTS idx_monarch_records_owner
                  ON monarch_records (user_id, pillar) WHERE deleted_at IS NULL""")
    op.execute("""CREATE INDEX IF NOT EXISTS idx_monarch_records_team
                  ON monarch_records (team_id, pillar) WHERE deleted_at IS NULL""")

    op.execute("ALTER TABLE monarch_hours ALTER COLUMN project_id DROP NOT NULL")
    op.execute("ALTER TABLE monarch_updates ALTER COLUMN project_id DROP NOT NULL")
    op.execute("""ALTER TABLE monarch_hours ADD COLUMN IF NOT EXISTS record_id INTEGER
                  REFERENCES monarch_records(id) ON DELETE CASCADE""")
    op.execute("""ALTER TABLE monarch_updates ADD COLUMN IF NOT EXISTS record_id INTEGER
                  REFERENCES monarch_records(id) ON DELETE CASCADE""")
    op.execute("""ALTER TABLE monarch_hours ADD CONSTRAINT ck_monarch_hours_one_target
                  CHECK ((project_id IS NULL) <> (record_id IS NULL))""")
    op.execute("""ALTER TABLE monarch_updates ADD CONSTRAINT ck_monarch_updates_one_target
                  CHECK ((project_id IS NULL) <> (record_id IS NULL))""")

    op.execute("""ALTER TABLE monarch_hours ADD COLUMN IF NOT EXISTS category TEXT
                  NOT NULL DEFAULT 'operational_excellence'""")
    op.execute("DROP INDEX IF EXISTS uidx_monarch_hours_project_grid")
    op.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_hours_project_grid
                  ON monarch_hours (project_id, user_id, category,
                                    fiscal_year, month_number, week_number)
                  WHERE project_id IS NOT NULL""")
    op.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_hours_record_grid
                  ON monarch_hours (record_id, user_id, fiscal_year, month_number, week_number)
                  WHERE record_id IS NOT NULL""")
    op.execute("""CREATE INDEX IF NOT EXISTS idx_monarch_hours_record
                  ON monarch_hours (record_id) WHERE record_id IS NOT NULL""")
    op.execute("""CREATE INDEX IF NOT EXISTS idx_monarch_updates_record_recent
                  ON monarch_updates (record_id, created_at DESC) WHERE record_id IS NOT NULL""")

    op.execute("DROP TABLE IF EXISTS monarch_work_item_kpis CASCADE")
    op.execute("DROP INDEX IF EXISTS idx_monarch_projects_origin")
    op.execute("ALTER TABLE monarch_projects DROP CONSTRAINT IF EXISTS ck_monarch_projects_origin")
    op.execute("ALTER TABLE monarch_projects DROP COLUMN IF EXISTS description")
    op.execute("ALTER TABLE monarch_projects DROP COLUMN IF EXISTS created_by")
    op.execute("ALTER TABLE monarch_projects DROP COLUMN IF EXISTS origin")
