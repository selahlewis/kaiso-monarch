"""Simulated user base — TEMPORARY, for testing before Entra sign-in lands.

Revision ID: 0003_sim_users
Revises: 0002_records
Create Date: 2026-09-14

THIS MIGRATION IS MEANT TO BE REMOVED. It is deliberately last in the chain and
deliberately self-contained, so `alembic downgrade 0002_records` takes the whole
simulated environment away and leaves nothing behind in the real schema. Nothing
in 0001 or 0002 references these tables. When Entra sign-in arrives, the cleanup
is that one command plus deleting monarch/sim.py — see the README.

WHY IT EXISTS AT ALL. Monarch's grant on the Kaiso database is SELECT-only on
`users`, and `sessions.user_id` carries a foreign key to `users(id)`. So there is
no way to invent a test account on the real side, and no way to mint a real
session for one if there were. A simulated user base therefore has to live here,
in the database Monarch actually owns, with its own session store.

THE ID BAND IS THE LOAD-BEARING PART. monarch_records.user_id,
monarch_assignments.user_id and monarch_hours.user_id are SOFT references to
kaiso.users.id — plain integers with no foreign key, because none can exist
across two databases. A simulated user issued id 6 would therefore share every
one of those rows with Martin Grey, silently, and the damage would only surface
once the fake accounts were deleted and real hours went with them. The sequence
below starts at 900,000,000 so the two id spaces cannot overlap; monarch.sim
exposes `is_sim_user_id()` so the band is checked rather than assumed.
"""

from alembic import op

revision = "0003_sim_users"
down_revision = "0002_records"
branch_labels = None
depends_on = None

# Must match monarch.sim.SIM_ID_BASE. A test asserts they agree.
SIM_ID_BASE = 900_000_000


def upgrade() -> None:
    # Mirrors the columns monarch.queries.identity.get_user selects out of the
    # real `users` table, so a simulated user and a real one are the same shape
    # by the time anything downstream sees them. `must_change_password` is absent:
    # it exists to send someone to Metrics to change a password, and a simulated
    # account has no business there.
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_sim_users (
            id            SERIAL PRIMARY KEY,
            username      TEXT NOT NULL,
            full_name     TEXT NOT NULL,
            email         TEXT,
            role          TEXT NOT NULL,
            team_id       INTEGER,
            is_active     BOOLEAN NOT NULL DEFAULT TRUE,
            password_hash TEXT NOT NULL,
            note          TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    # Case-insensitive, because the login form matches on lower(username) exactly
    # as the real one does. A UNIQUE on the raw column would let "Amber" and
    # "amber" both exist and make sign-in pick one arbitrarily.
    op.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uidx_monarch_sim_users_username
            ON monarch_sim_users (lower(username))
    """)
    op.execute(f"ALTER SEQUENCE monarch_sim_users_id_seq RESTART WITH {SIM_ID_BASE}")

    # A SEPARATE session store, not the shared `sessions` table — which Monarch
    # could not write to for these accounts anyway, since its user_id is a
    # foreign key into the real `users`.
    #
    # created_at/expires_at are TEXT in the same format the shared table uses.
    # Not because anything compares across the two, but so that the one piece of
    # code reading either — monarch.session — needs no second timestamp format,
    # which is the kind of divergence that reads as "logged out at random".
    op.execute("""
        CREATE TABLE IF NOT EXISTS monarch_sim_sessions (
            token      TEXT PRIMARY KEY,
            user_id    INTEGER NOT NULL
                       REFERENCES monarch_sim_users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_monarch_sim_sessions_user
            ON monarch_sim_sessions (user_id)
    """)


def downgrade() -> None:
    # Records, hours and updates authored by simulated accounts are NOT removed
    # here. Dropping them from a migration would mean a downgrade silently
    # deleting rows out of tables this migration never created — and the id band
    # makes them identifiable at any time. `scripts/sim_users.py purge` is the
    # deliberate, auditable way to clear them; see the README's cleanup note.
    op.execute("DROP TABLE IF EXISTS monarch_sim_sessions CASCADE")
    op.execute("DROP TABLE IF EXISTS monarch_sim_users CASCADE")
