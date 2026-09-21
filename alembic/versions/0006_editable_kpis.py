"""KPIs become editable rows: add, retire, delete. And `source` goes.

Revision ID: 0006_editable_kpis
Revises: 0005_kpi_tags
Create Date: 2026-09-16

MONARCH'S DATABASE ONLY. Nothing here touches the kaiso database.

WHY THIS REVERSES 0005's DECISION. That migration put the nine KPIs in
monarch/kpis.py as a module constant, deliberately: versioned with the code,
colour beside the label, validated before reaching SQL. All of that was true and
none of it survives the requirement that a Team Lead can add a KPI without a
deploy. A set somebody edits at runtime is data.

What is kept from the old arrangement:

  - COLOUR STILL LIVES IN CSS. Each KPI stores a TONE — a slot number — and the
    stylesheet holds one class per tone. A KPI created at runtime cannot have a
    stylesheet class of its own (there is no build step), and storing hex on the
    row would put colour back into markup, which is the thing nav.py and the chip
    classes were written to avoid. A palette of twelve slots is the compromise:
    arbitrary colour is lost, theme- and state-awareness is kept.

  - AN UNKNOWN SLUG STILL CANNOT REACH THE TABLE. It is now a FOREIGN KEY rather
    than a Python check, which is strictly stronger: 0005 could not have one
    because there was no table to point at.

RETIRING IS NOT DELETING. A retired KPI stops being offered for new tagging but
its existing attachments stay and still render — greyed. Attribution that was
true last year does not stop having been true because the vocabulary moved on.
Permanent deletion is a separate, narrower act; see monarch.queries.kpis.

`source` IS DROPPED. 'manual' / 'assisted' was a placeholder for AI-assisted
hours logging, which is nine to twelve months away. Nothing reads it, and after
0005 removed `category` it was the last unused classification on an hours row —
exactly the shape of the column that had just been removed for being redundant.
Re-adding it when the feature is real is one line.
"""

from alembic import op

revision = "0006_editable_kpis"
down_revision = "0005_kpi_tags"
branch_labels = None
depends_on = None

# The nine, seeded as rows. Tones 1-9 reproduce exactly the colours 0005 put in
# the stylesheet, so nothing on screen changes on the day this runs.
SEED = (
    ("technical_advisory", "Technical Advisory", 1),
    ("governance", "Governance", 2),
    ("architecture", "Architecture", 3),
    ("transformation", "Transformation", 4),
    ("operational_excellence", "Operational Excellence", 5),
    ("procurement_support", "Procurement Support", 6),
    ("innovation", "Innovation", 7),
    ("workforce_development", "Workforce Development", 8),
    ("collaboration", "Collaboration", 9),
)


def upgrade() -> None:
    # slug is the primary key rather than a serial: it is already unique, it is
    # what monarch_work_item_kpis carries, and a join on it needs no lookup.
    #
    # sort_order drives display. Seeded 1-9 in the order the nine were listed;
    # a new KPI lands after them and can be moved.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_kpis (
            slug        TEXT PRIMARY KEY,
            label       TEXT NOT NULL UNIQUE,
            tone        SMALLINT NOT NULL CHECK (tone BETWEEN 1 AND 12),
            sort_order  INTEGER NOT NULL DEFAULT 1000,
            created_by  INTEGER,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            retired_at  TIMESTAMPTZ,
            retired_by  INTEGER
        )
    """)
    # The picker's read: everything still in use, in display order.
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_kpis_active
            ON monarch_kpis (sort_order) WHERE retired_at IS NULL
    """)

    for order, (slug, label, tone) in enumerate(SEED, start=1):
        op.execute(
            "INSERT INTO monarch_kpis (slug, label, tone, sort_order) "
            f"VALUES ('{slug}', '{label}', {tone}, {order}) "
            "ON CONFLICT (slug) DO NOTHING"
        )

    # NOW the attachment table can reference it. 0005 could not: the canonical
    # list lived in code, so there was nothing to point at. ON DELETE CASCADE is
    # what makes a permitted permanent deletion strip the tags with it — and
    # monarch.queries.kpis decides when a deletion is permitted at all.
    op.execute("""
        DELETE FROM monarch_work_item_kpis
        WHERE kpi_slug NOT IN (SELECT slug FROM monarch_kpis)
    """)
    op.execute("""
        ALTER TABLE monarch_work_item_kpis
            DROP CONSTRAINT IF EXISTS monarch_work_item_kpis_kpi_slug_fkey
    """)
    op.execute("""
        ALTER TABLE monarch_work_item_kpis
            ADD CONSTRAINT monarch_work_item_kpis_kpi_slug_fkey
            FOREIGN KEY (kpi_slug) REFERENCES monarch_kpis(slug) ON DELETE CASCADE
    """)

    # ── The last unused classification on an hours row ────────────────────────
    op.execute("ALTER TABLE monarch_hours DROP COLUMN IF EXISTS source")


def downgrade() -> None:
    op.execute("""
        ALTER TABLE monarch_hours ADD COLUMN IF NOT EXISTS source TEXT
            NOT NULL DEFAULT 'manual'
    """)
    op.execute("""
        ALTER TABLE monarch_hours DROP CONSTRAINT IF EXISTS monarch_hours_source_check
    """)
    op.execute("""
        ALTER TABLE monarch_hours ADD CONSTRAINT monarch_hours_source_check
            CHECK (source IN ('manual','assisted'))
    """)
    op.execute("""
        ALTER TABLE monarch_work_item_kpis
            DROP CONSTRAINT IF EXISTS monarch_work_item_kpis_kpi_slug_fkey
    """)
    op.execute("DROP TABLE IF EXISTS monarch_kpis CASCADE")
