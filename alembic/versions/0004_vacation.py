"""Vacation: absence, tracked on the fiscal grid but never counted as work.

Revision ID: 0004_vacation
Revises: 0003_sim_users
Create Date: 2026-09-16

MONARCH'S DATABASE ONLY, like every migration here. Nothing below creates, alters
or references `users`, `teams`, `sessions` or `proposals`.

WHY A TABLE OF ITS OWN, and not a category on monarch_hours. Vacation is the
OPPOSITE of billable work. Folding it into the hours table would put it one
forgotten WHERE clause away from every utilisation figure and KPI rollup this
system will grow, and the failure would be silent — a number quietly too high,
with nothing on screen to say why. A separate table makes the exclusion
structural rather than remembered: a query over monarch_hours cannot pick up a
vacation row, because it is not in there.

The system Monarch descends from knew this too: vacation shared the grid's SHAPE
and was explicitly excluded from utilisation. This keeps that separation and
makes it harder to lose.

IT IS ALSO NOT A WORK ITEM. It has no project, no assignment, no status and no
soft delete, because there is nothing to deliver and nobody to assign. Modelling
it as one would put absence into project lists, the assignment queue and team
dashboards, wrongly in each case.

NO NAME OR TEAM SNAPSHOT, unlike monarch_projects. A project keeps a snapshot so
it stays readable after the CRM purges its proposal; a vacation row is
meaningless once the person is gone, and the person is one live read away in the
kaiso database. Storing a copy would only create something to drift.

WEEK 5 EXISTS because a month can hold five weeks — see monarch.fiscal, where the
grid's columns are computed rather than assumed.

ON THE CHAIN AFTER 0003_sim_users. That matters: the simulated user base was
written to be removable with `alembic downgrade 0002_records`, and it no longer
is, because this migration now sits on top and that downgrade would take real
leave data with it. Removing sim is a FORWARD migration from here on. See the
README.
"""

from alembic import op

revision = "0004_vacation"
down_revision = "0003_sim_users"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # user_id and team_id are SOFT references to kaiso.users.id / kaiso.teams.id.
    # No FK: different database.
    #
    # The UNIQUE key is the WHOLE grid coordinate, so re-entering a week updates
    # that cell in place instead of accumulating duplicates — the same pattern
    # monarch_hours uses, and for the same reason.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_vacation (
            id           SERIAL PRIMARY KEY,
            user_id      INTEGER NOT NULL,
            team_id      INTEGER NOT NULL,
            fiscal_year  TEXT NOT NULL,
            month_number SMALLINT NOT NULL CHECK (month_number BETWEEN 1 AND 12),
            week_number  SMALLINT NOT NULL CHECK (week_number BETWEEN 1 AND 5),
            hours        NUMERIC(6,2) NOT NULL DEFAULT 0 CHECK (hours >= 0),
            created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (user_id, fiscal_year, month_number, week_number)
        )
    """)
    # The two reads this table gets: one person's year, and one team's year.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_vacation_user_year
            ON monarch_vacation (user_id, fiscal_year)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_vacation_team_year
            ON monarch_vacation (team_id, fiscal_year)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS monarch_vacation CASCADE")
