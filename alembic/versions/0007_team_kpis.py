"""A team may switch a KPI off for itself.

Revision ID: 0007_team_kpis
Revises: 0006_editable_kpis
Create Date: 2026-09-17

MONARCH'S DATABASE ONLY. Nothing here touches the kaiso database.

TWO LAYERS, NOT TWO LISTS. 0006 made the KPI vocabulary org-wide and editable:
who may add one, retire one, delete one. This adds a narrower layer on top — a
team saying "we do not do Procurement Support" without removing it for anyone
else. A Team Lead cannot add or retire a KPI; they can only decide which of the
existing ones their own team uses.

OPT-OUT, NOT OPT-IN, and this is the load-bearing choice. The table stores
DEACTIVATIONS only: a team with no rows here sees every active KPI. The
alternative — a row per enabled KPI — would mean a newly added KPI is invisible
to every team until somebody remembers to switch it on for each of them, so the
act of adding one org-wide would silently do nothing. Absence means enabled.

A GLOBAL RETIREMENT STILL WINS. This layer can only narrow. A KPI retired in
0006's sense is unavailable everywhere regardless of what any team says, because
the two answer different questions: retired means "withdrawn from use", disabled
here means "not how this team works".

EXISTING TAGS ARE NOT TOUCHED, exactly as with retirement. Switching a KPI off
stops it being offered for new work on that team; a work item already carrying it
keeps it and still shows it. Anything else would silently rewrite what the item
was tagged as, which is the failure the greying in 0006 exists to prevent.
"""

from alembic import op

revision = "0007_team_kpis"
down_revision = "0006_editable_kpis"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # team_id is a SOFT reference to kaiso.teams.id — different database, no FK
    # possible. kpi_slug CAN have one, and does: monarch_kpis is ours.
    #
    # ON DELETE CASCADE so that permanently deleting a KPI takes every team's
    # opt-out with it. A row naming a KPI that no longer exists would keep a
    # team's list looking shorter than it is, for a reason nobody could see.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_team_kpi_optouts (
            team_id     INTEGER NOT NULL,
            kpi_slug    TEXT NOT NULL REFERENCES monarch_kpis(slug) ON DELETE CASCADE,
            disabled_by INTEGER,
            disabled_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (team_id, kpi_slug)
        )
    """)
    # The read this table gets: one team's opt-outs, on every page that renders a
    # picker.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_team_kpi_optouts_team
            ON monarch_team_kpi_optouts (team_id)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS monarch_team_kpi_optouts CASCADE")
