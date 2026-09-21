"""
monarch.queries.identity — every read of the Kaiso Metrics database.

ONE PLACE, on purpose. Monarch and Metrics are separate databases, so nothing in
the schema stops a stray query from reaching across the line; this module is the
line. If a query touching `users`, `teams`, `proposals` or `sessions` lives
anywhere else, that is the bug.

Nothing here writes to a business table. The only writes are against `sessions`,
which Monarch co-owns as a participant in the shared login.
"""

from monarch.db import kaiso_conn

# ── Session store (shared with Metrics) ──────────────────────────────────────
# The same table, the same opaque token, the same sliding window. A session
# minted by either app is honoured by both, which is what makes one sign-in
# cover both apps.


def create_session(token, user_id, created_at, expires_at):
    with kaiso_conn() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?,?,?,?)",
            (token, user_id, created_at, expires_at),
        )


def get_active_session(token, now_iso):
    """The session row if the token exists and has not expired, else None.

    expires_at is TEXT and this comparison is LEXICOGRAPHIC. That is not a
    latent bug to tidy up — it is the format Metrics writes, and a session must
    read as live or expired identically in both apps. Any change to the
    timestamp format here is a change to Metrics' session.py as well, and
    getting it wrong reads as "expired" for everyone or, worse, as "live" long
    after it should be.
    """
    with kaiso_conn() as conn:
        row = conn.execute(
            "SELECT * FROM sessions WHERE token=? AND expires_at > ?",
            (token, now_iso),
        ).fetchone()
        return dict(row) if row else None


def refresh_session(token, new_expires_at):
    with kaiso_conn() as conn:
        conn.execute(
            "UPDATE sessions SET expires_at=? WHERE token=?", (new_expires_at, token)
        )


def delete_session(token):
    with kaiso_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))


def delete_user_sessions(user_id):
    with kaiso_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


# ── Users and teams (read-only) ──────────────────────────────────────────────


def get_user(user_id):
    """One user, with their team joined on.

    team_abbr is what the sidebar badge composes "Management — SAO" from, so it
    is fetched with the user rather than looked up separately on every render.
    """
    with kaiso_conn() as conn:
        row = conn.execute(
            """SELECT u.id, u.username, u.full_name, u.email, u.role,
                      u.team_id, u.is_active,
                      t.name AS team_name, t.abbreviation AS team_abbr
               FROM users u LEFT JOIN teams t ON u.team_id = t.id
               WHERE u.id = ?""",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


def get_user_by_username(username):
    """One user by username, INCLUDING the password hash, for sign-in.

    DOES NOT FILTER is_active, and the caller must check it. Filtering here would
    make "no such username", "wrong password" and "account switched off"
    indistinguishable, so a deactivated user typing their correct password would
    be recorded as a bad credential - and telling those apart is one of the few
    things an audit log is read to answer.

    This is the only query in Monarch that reads password_hash. Monarch verifies
    passwords; it never writes them (see monarch.passwords).
    """
    with kaiso_conn() as conn:
        row = conn.execute(
            """SELECT u.id, u.username, u.full_name, u.email, u.role,
                      u.team_id, u.is_active, u.password_hash, u.must_change_password,
                      t.name AS team_name, t.abbreviation AS team_abbr
               FROM users u LEFT JOIN teams t ON u.team_id = t.id
               WHERE lower(u.username) = lower(?)""",
            (username,),
        ).fetchone()
        return dict(row) if row else None


def team_members(team_id):
    """Active accounts on one team — the candidate list for assignment.

    Team-scoped because one person belongs to exactly one team, so a Team Lead
    can only ever assign from their own. An account with team_id NULL (as the
    CRM sync provisions them) appears on nobody's list until an administrator
    sets a team.
    """
    with kaiso_conn() as conn:
        rows = conn.execute(
            """SELECT id, username, full_name, role
               FROM users
               WHERE team_id = ? AND is_active = 1
               ORDER BY full_name, username""",
            (team_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def users_by_ids(user_ids):
    """{id: user row} for a set of ids — resolving soft references in bulk.

    Assignment rows, hours rows and update notes all carry a user_id that is a
    plain integer pointing into this database with no foreign key, because none
    can exist across the two. Turning a page full of them into names is one query
    here rather than one per row, and an id with no row left (a deleted account)
    is simply absent from the result — the caller shows the id rather than
    failing, because the work those rows record still happened.
    """
    ids = [i for i in dict.fromkeys(user_ids) if i is not None]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with kaiso_conn() as conn:
        rows = conn.execute(
            f"""SELECT id, username, full_name, role, team_id
                FROM users WHERE id IN ({placeholders})""",
            ids,
        ).fetchall()
        return {r["id"]: dict(r) for r in rows}


def get_team(team_id):
    with kaiso_conn() as conn:
        row = conn.execute(
            "SELECT id, name, abbreviation, description FROM teams WHERE id = ?",
            (team_id,),
        ).fetchone()
        return dict(row) if row else None


def all_teams():
    with kaiso_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, abbreviation FROM teams ORDER BY name"
        ).fetchall()
        return [dict(r) for r in rows]
