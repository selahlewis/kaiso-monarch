"""
monarch.sim — the simulated user base. TEMPORARY, and built to be deleted.

WHAT THIS IS FOR. Monarch's real accounts live in the Kaiso Metrics database,
which Monarch reads through a SELECT-only grant, and `sessions.user_id` is a
foreign key into that same `users` table. So there is no way to create a test
account for Monarch and no way to sign one in — which makes it impossible to
exercise anything role-shaped without either editing production identity data or
waiting for Entra. This module is the third option: a parallel user base in the
database Monarch actually owns, switched on by one environment variable.

HOW TO REMOVE IT, when Entra sign-in lands:

    1. unset MONARCH_SIM_USERS
    2. uv run python scripts/sim_users.py purge --yes   (accounts AND their rows)
    3. uv run alembic downgrade 0002_records
    4. delete this file, tests/test_sim.py and scripts/sim_users.py, and the
       two call sites named below

THE TWO CALL SITES, and there are deliberately only two:

    monarch.session.current_user   — restores a simulated session
    monarch.routers.auth.login_submit — falls through to the simulated store

Both are guarded by `enabled()`, so with the flag unset this module is inert and
neither path touches a simulated table. Everything else in Monarch — nav, the
permission predicates, the record queries — receives a simulated user as an
ordinary user dict and does not know the difference. That is the point: a test
that needed special-casing downstream would not be testing the real thing.

IT IS NOT GATED ON ENVIRONMENT. Monarch's staging box runs with
ENVIRONMENT=production because it is the same deployment as the real one, so
refusing to start there would make the flag useless exactly where it is needed.
The safeguard is visibility instead: `is_simulated` rides on the user dict and
base.html shows a standing banner, so a simulated session cannot be mistaken for
a real one.

PASSWORD HASHING LIVES HERE, NOT IN monarch.passwords. That module verifies and
never sets, because Metrics owns the real `users` table and a second place that
can change a real password is a second place to get it wrong — a test asserts it
has no `hash_password`. The hasher below writes to `monarch_sim_users`, a table
in Monarch's own database that holds no real account, and it is in this file so
that deleting this file removes the capability entirely.
"""

import os
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt

from monarch.db import monarch_conn

# Must match SIM_ID_BASE in migration 0003. A test asserts they agree.
#
# Simulated ids live above this line so they cannot collide with kaiso.users.id.
# monarch_projects.created_by, monarch_assignments.user_id and monarch_hours.user_id
# are plain integers with no foreign key — nothing in the database would catch
# the overlap, and the first symptom would be real hours disappearing when the
# fake accounts were cleaned up.
SIM_ID_BASE = 900_000_000

# A separate cookie from the shared `kaiso_session`, on purpose. A simulated
# token in the shared cookie would be sent to Metrics, which would look it up in
# a table it is not in — harmless, but it would also mean the two apps disagreed
# about who was signed in, which is the one property the shared session exists to
# guarantee. Signing in either way clears the other cookie, so only one is ever
# present.
COOKIE_NAME = "monarch_sim_session"


def enabled() -> bool:
    return os.environ.get("MONARCH_SIM_USERS", "").strip().lower() in ("1", "true", "yes", "on")


def is_sim_user_id(user_id) -> bool:
    """Whether this id belongs to the simulated band rather than to kaiso.users."""
    try:
        return int(user_id) >= SIM_ID_BASE
    except (TypeError, ValueError):
        return False


# ── Passwords ─────────────────────────────────────────────────────────────────


def hash_password(password: str) -> str:
    """bcrypt, the same scheme and cost as Metrics uses for real accounts.

    Identical on purpose: a simulated sign-in that took a cheaper path would not
    be exercising the code the real one runs.
    """
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def default_password() -> str:
    """The password every seeded simulated account gets.

    One shared value because these are throwaway accounts whose whole purpose is
    to be switched between quickly, and a per-account password would be a list
    somebody writes down. It is read from the environment so it is not a constant
    in the repository.
    """
    return os.environ.get("MONARCH_SIM_PASSWORD", "monarch-sim").strip() or "monarch-sim"


# ── Accounts ──────────────────────────────────────────────────────────────────


def create_user(username, full_name, role, team_id=None, email=None,
                password=None, note=None, is_active=True):
    """Create or replace a simulated account. Returns its id.

    Upserts on the lowercased username so re-running the seed is not an error and
    does not accumulate near-duplicates.
    """
    from monarch import auth

    if role not in auth.ROLES:
        raise ValueError(f"Unknown role {role!r} — not one of {auth.ROLES}")
    username = (username or "").strip()
    if not username:
        raise ValueError("A simulated account needs a username.")

    hashed = hash_password(password or default_password())
    with monarch_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM monarch_sim_users WHERE lower(username) = lower(?)",
            (username,),
        ).fetchone()
        if existing:
            conn.execute(
                """UPDATE monarch_sim_users
                   SET full_name=?, email=?, role=?, team_id=?, is_active=?,
                       password_hash=?, note=?
                   WHERE id=?""",
                (full_name, email, role, team_id, is_active, hashed, note, existing["id"]),
            )
            return existing["id"]
        row = conn.execute(
            """INSERT INTO monarch_sim_users
                   (username, full_name, email, role, team_id, is_active, password_hash, note)
               VALUES (?,?,?,?,?,?,?,?)
               RETURNING id""",
            (username, full_name, email, role, team_id, is_active, hashed, note),
        ).fetchone()
        return row["id"]


def get_user_by_username(username):
    """One simulated account by username, INCLUDING the hash, for sign-in.

    Does not filter is_active, for the same reason the real query does not: the
    login route has to be able to tell "no such account" from "switched off".
    """
    with monarch_conn() as conn:
        row = conn.execute(
            "SELECT * FROM monarch_sim_users WHERE lower(username) = lower(?)",
            (username,),
        ).fetchone()
        return dict(row) if row else None


def get_user(user_id):
    """One simulated account, shaped exactly like identity.get_user returns.

    The team is joined in PYTHON from the Kaiso database, because a simulated
    account points at a REAL team id — the whole point is to test against the
    real teams and their real queues. A team lookup that fails degrades to no
    team badge rather than to no user: Monarch staying usable when the Metrics
    database is unreachable is the one thing a simulated session is good for.
    """
    with monarch_conn() as conn:
        row = conn.execute(
            """SELECT id, username, full_name, email, role, team_id, is_active
               FROM monarch_sim_users WHERE id = ?""",
            (user_id,),
        ).fetchone()
    if not row:
        return None

    user = dict(row)
    user["is_simulated"] = True
    user["team_name"] = None
    user["team_abbr"] = None
    if user.get("team_id") is not None:
        try:
            from monarch.queries import identity

            team = identity.get_team(user["team_id"])
            if team:
                user["team_name"] = team.get("name")
                user["team_abbr"] = team.get("abbreviation")
        except Exception:
            pass
    return user


def all_users():
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT id, username, full_name, email, role, team_id, is_active, note
               FROM monarch_sim_users ORDER BY role, username"""
        ).fetchall()
        return [dict(r) for r in rows]


def merge_team_members(real, team_id):
    """Real team members plus the simulated ones on the same team.

    WHY THIS EXISTS. Assignment candidates come from identity.team_members, which
    reads kaiso.users — and a simulated account is not in kaiso.users, because
    Monarch's grant there is SELECT-only and could not create one. So without
    this the sim harness can seed "sim.lead.sao — holds the assignment queue" and
    then offer that lead nobody to assign, which is the single flow the harness
    exists to exercise.

    A NO-OP UNLESS sim.enabled(). Callers hand it whatever identity returned and
    get it back untouched in production, so the merge cannot leak simulated
    accounts into a real assignment picker.
    """
    if not enabled():
        return real
    with monarch_conn() as conn:
        rows = conn.execute(
            """SELECT id, username, full_name, role, team_id
               FROM monarch_sim_users
               WHERE team_id = ? AND is_active = TRUE
               ORDER BY full_name, username""",
            (team_id,),
        ).fetchall()
    return list(real) + [dict(r) for r in rows]


def merge_users_by_ids(real_map, user_ids):
    """identity.users_by_ids, extended with any simulated ids in the list.

    Same contract as merge_team_members: untouched unless sim.enabled(), and only
    ids in the simulated band are even looked up — see is_sim_user_id.
    """
    if not enabled():
        return real_map
    ids = [i for i in dict.fromkeys(user_ids) if is_sim_user_id(i)]
    if not ids:
        return real_map
    placeholders = ",".join("?" for _ in ids)
    with monarch_conn() as conn:
        rows = conn.execute(
            f"""SELECT id, username, full_name, role, team_id
                FROM monarch_sim_users WHERE id IN ({placeholders})""",
            ids,
        ).fetchall()
    return {**real_map, **{r["id"]: dict(r) for r in rows}}


def delete_all_users():
    """Remove every simulated ACCOUNT. Their authored rows are a separate step.

    Sessions go with them by cascade. See purge_authored_rows for the other half
    and why it is not folded in here.
    """
    with monarch_conn() as conn:
        cur = conn.execute("DELETE FROM monarch_sim_users")
        return cur.rowcount


def purge_authored_rows():
    """Delete every row any simulated account authored, across Monarch's tables.

    Identified by the ID BAND rather than by a join, which is what makes this
    possible at all: the accounts may already be gone, and there is no foreign
    key from these tables to anything. Returns a per-table count.

    Deliberately separate from delete_all_users so that removing the accounts and
    removing the data they produced are two decisions. Clearing accounts while
    keeping their records is a reasonable thing to want mid-test; the reverse is
    not, which is why the script runs them in this order.
    """
    counts = {}
    with monarch_conn() as conn:
        # Hours and updates first: they are also removed by cascade when a record
        # goes, but a simulated user may have logged them against a REAL project,
        # and those rows have nothing to cascade from.
        for table in ("monarch_hours", "monarch_updates", "monarch_assignments"):
            cur = conn.execute(f"DELETE FROM {table} WHERE user_id >= ?", (SIM_ID_BASE,))
            counts[table] = cur.rowcount
        # Locally-raised work items, which is what a simulated account can create.
        # A CRM item is picked up rather than created and carries created_by NULL,
        # so this cannot take a real client engagement with it. Its hours,
        # assignments and KPI tags go by cascade.
        cur = conn.execute(
            "DELETE FROM monarch_projects WHERE origin = 'local' AND created_by >= ?",
            (SIM_ID_BASE,))
        counts["monarch_projects"] = cur.rowcount
        cur = conn.execute("DELETE FROM monarch_vacation WHERE user_id >= ?", (SIM_ID_BASE,))
        counts["monarch_vacation"] = cur.rowcount
        cur = conn.execute("DELETE FROM monarch_audit WHERE actor_id >= ?", (SIM_ID_BASE,))
        counts["monarch_audit"] = cur.rowcount
    return counts


# ── Sessions ──────────────────────────────────────────────────────────────────
# The same opaque token, the same sliding window and the same timestamp format as
# the shared store, in a table of Monarch's own. Duplicated rather than imported
# from monarch.session so that deleting this file cannot break the real path.


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")


def create_session(user_id, idle_minutes):
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with monarch_conn() as conn:
        conn.execute(
            """INSERT INTO monarch_sim_sessions (token, user_id, created_at, expires_at)
               VALUES (?,?,?,?)""",
            (token, user_id, _iso(now), _iso(now + timedelta(minutes=idle_minutes))),
        )
    return token


def get_active_session(token, now_iso):
    with monarch_conn() as conn:
        row = conn.execute(
            "SELECT * FROM monarch_sim_sessions WHERE token=? AND expires_at > ?",
            (token, now_iso),
        ).fetchone()
        return dict(row) if row else None


def refresh_session(token, new_expires_at):
    with monarch_conn() as conn:
        conn.execute(
            "UPDATE monarch_sim_sessions SET expires_at=? WHERE token=?",
            (new_expires_at, token),
        )


def delete_session(token):
    with monarch_conn() as conn:
        conn.execute("DELETE FROM monarch_sim_sessions WHERE token=?", (token,))


def delete_user_sessions(user_id):
    with monarch_conn() as conn:
        conn.execute("DELETE FROM monarch_sim_sessions WHERE user_id=?", (user_id,))
