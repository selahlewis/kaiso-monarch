"""A locally-raised work item can carry a whole team, not two people.

Revision ID: 0008_many_assignees
Revises: 0007_team_kpis
Create Date: 2026-09-18

MONARCH'S DATABASE ONLY. Nothing here touches the kaiso database.

WHY THE CAP EXISTED, AND WHY IT SHOULD NOT APPLY EVERYWHERE. A CRM work item is a
client engagement: somebody is accountable for it and somebody backs them up, so
`UNIQUE (project_id, role)` over two seats is the model, not a limitation. A
locally-raised item is often neither of those things — a workshop the whole team
attends has no primary and no secondary, and forcing it into two seats meant
raising the same work item several times under the same name just to record who
was there. That is the schema making people lie to it.

SO SEATS STAY, AND A THIRD ROLE JOINS THEM. `contributor` is uncapped: any number
of people, no ordering, no accountability implied. The two named seats keep their
cap through a PARTIAL unique index rather than a table-wide one, so a CRM item
still cannot have two primaries while a workshop can have nine contributors.

UNIQUE (project_id, user_id) IS UNCHANGED and still matters: one person appears on
one work item once, whatever the role. Without it somebody could be primary and
contributor at the same time and be counted twice by anything that totals people.
"""

from alembic import op

revision = "0008_many_assignees"
down_revision = "0007_team_kpis"
branch_labels = None
depends_on = None

SEATS = "('primary','secondary')"


def upgrade() -> None:
    # The table-wide cap goes; the seat cap replaces it as a partial index.
    op.execute("""
        ALTER TABLE monarch_assignments
            DROP CONSTRAINT IF EXISTS monarch_assignments_project_id_role_key
    """)
    op.execute(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_assignments_seat
            ON monarch_assignments (project_id, role)
            WHERE role IN {SEATS}
    """)
    # `contributor` joins the vocabulary. Rebuilt rather than altered because a
    # CHECK cannot be widened in place.
    op.execute("""
        ALTER TABLE monarch_assignments
            DROP CONSTRAINT IF EXISTS monarch_assignments_role_check
    """)
    op.execute("""
        ALTER TABLE monarch_assignments
            ADD CONSTRAINT monarch_assignments_role_check
            CHECK (role IN ('primary','secondary','contributor'))
    """)
    # Reading "who is on this item" is now the common query, and it was never
    # indexed — the old UNIQUE (project_id, role) happened to serve it.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_assignments_project
            ON monarch_assignments (project_id)
    """)


def downgrade() -> None:
    """Restores the two-seat cap. REFUSES if anything would be lost.

    Dropping back to one row per role per project would silently discard every
    contributor beyond the first. A downgrade that quietly deletes assignments is
    worse than one that stops and says why.
    """
    op.execute("""
        DO $$
        DECLARE n bigint;
        BEGIN
            SELECT count(*) INTO n FROM monarch_assignments WHERE role = 'contributor';
            IF n <> 0 THEN
                RAISE EXCEPTION
                  '% contributor assignment(s) exist. Reverting to two seats would '
                  'discard them. Remove or re-seat them first.', n;
            END IF;
        END $$;
    """)
    op.execute("DROP INDEX IF EXISTS idx_monarch_assignments_project")
    op.execute("DROP INDEX IF EXISTS uidx_monarch_assignments_seat")
    op.execute("""
        ALTER TABLE monarch_assignments
            DROP CONSTRAINT IF EXISTS monarch_assignments_role_check
    """)
    op.execute("""
        ALTER TABLE monarch_assignments
            ADD CONSTRAINT monarch_assignments_role_check
            CHECK (role IN ('primary','secondary'))
    """)
    op.execute("""
        ALTER TABLE monarch_assignments
            ADD CONSTRAINT monarch_assignments_project_id_role_key
            UNIQUE (project_id, role)
    """)
