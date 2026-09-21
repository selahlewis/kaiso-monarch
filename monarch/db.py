"""
monarch.db — PostgreSQL connection layer.

TWO DATABASES, ONE SERVER. Monarch owns its own database and reads identity and
proposal data from the Kaiso Metrics database. They are separate databases, so
PostgreSQL cannot join across them: there are no foreign keys between a
monarch_* table and `users`, and integrity across that line is enforced in
application code, not by the database. Every cross-database read goes through
monarch.queries.* so there is one place to look for it.

    MONARCH_DATABASE_URL   read/write   owns every monarch_* object
    KAISO_DATABASE_URL     narrow       users, teams, proposals, sessions

The Kaiso role is deliberately not a full read-only role. Monarch has its own
login page, so it mints sessions (INSERT), slides the shared idle window (UPDATE)
and revokes on sign-out (DELETE) - a SELECT-only grant could not sign anyone in,
and would log people out mid-task. The grant that is both correct and minimal is
SELECT on the business tables plus SELECT/INSERT/UPDATE/DELETE on `sessions`
alone (see scripts/grants.sql). Monarch cannot write a proposal, a user or a
team, and that is a database guarantee rather than a code review promise.

The _PgConnection / _PgCursor wrappers expose a sqlite3-style API
(?-placeholders, row mapping) so SQL reads the same as it does in Metrics'
db_compat, which this file descends from. Keeping the dialect identical is the
point: a query moved between the two apps should not need rewriting.
"""
import os
import re
import threading
import urllib.parse
from contextlib import contextmanager

import psycopg2
import psycopg2.extras

# ── URL resolution ────────────────────────────────────────────────────────────
# Same precedence and the same reasoning as Metrics: an explicit URL wins,
# otherwise the URL is built from parts IN CODE. Building it here rather than in
# docker-compose keeps the password out of Compose variable interpolation, where
# a literal `$` in it would be read as a `${var}` reference and silently blanked.


def _url_from_parts(prefix: str, default_db: str, default_user: str):
    host = os.environ.get(f"{prefix}_HOST")
    password = os.environ.get(f"{prefix}_PASSWORD")
    if not host or password is None:
        return None
    user = os.environ.get(f"{prefix}_USER", default_user)
    db = os.environ.get(f"{prefix}_DB", default_db)
    port = os.environ.get(f"{prefix}_PORT", "5432")
    return (
        f"postgresql://{urllib.parse.quote(user, safe='')}:"
        f"{urllib.parse.quote(password, safe='')}@{host}:{port}/{db}"
    )


def resolve_monarch_url():
    return os.environ.get("MONARCH_DATABASE_URL") or _url_from_parts(
        "MONARCH_POSTGRES", "monarch", "monarch"
    )


def resolve_kaiso_url():
    """The Metrics database, read through Monarch's narrow role.

    Falls back to None rather than to the Monarch URL. A misconfigured identity
    connection must fail loudly at startup, not quietly resolve to Monarch's own
    database and then report that `users` does not exist.
    """
    return os.environ.get("KAISO_DATABASE_URL") or _url_from_parts(
        "KAISO_POSTGRES", "kaiso", "monarch_reader"
    )


# ── SQL adaptation (?-placeholder dialect -> psycopg2 %s) ─────────────────────
# Lifted from Metrics' db_compat so both apps speak one dialect. A literal %
# inside the SQL has to be doubled for psycopg2, and ? inside a string literal
# must NOT be substituted — hence the tokenising pass rather than a plain
# str.replace.

_LITERAL_RE = re.compile(r"'(?:[^']|'')*'")


def _adapt_sql(sql: str) -> str:
    out, last = [], 0
    for m in _LITERAL_RE.finditer(sql):
        out.append(sql[last:m.start()].replace("%", "%%").replace("?", "%s"))
        out.append(m.group(0).replace("%", "%%"))
        last = m.end()
    out.append(sql[last:].replace("%", "%%").replace("?", "%s"))
    return "".join(out)


class _PgCursor:
    """Thin sqlite3-style wrapper. Rows are dict-like (RealDictRow)."""

    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def rowcount(self):
        return self._cur.rowcount

    def __iter__(self):
        return iter(self._cur)


class _PgConnection:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(_adapt_sql(sql), tuple(params))
        return _PgCursor(cur)

    def executemany(self, sql, seq):
        cur = self._conn.cursor()
        cur.executemany(_adapt_sql(sql), [tuple(p) for p in seq])
        return _PgCursor(cur)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()


_local = threading.local()


@contextmanager
def _connect(url: str, name: str, readonly: bool):
    if not url:
        raise RuntimeError(
            f"{name} is not configured. Set {name} or the matching _HOST/_PASSWORD "
            f"parts — see .env.example."
        )
    raw = psycopg2.connect(url)
    try:
        if readonly:
            # Belt to the grant's braces. If the role is ever over-granted by
            # accident, the session itself still refuses writes.
            raw.set_session(readonly=True)
        conn = _PgConnection(raw)
        yield conn
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()


@contextmanager
def monarch_conn():
    """Read/write connection to Monarch's own database."""
    with _connect(resolve_monarch_url(), "MONARCH_DATABASE_URL", readonly=False) as c:
        yield c


@contextmanager
def kaiso_conn():
    """Read connection to the Metrics database, for identity and proposals.

    Not marked readonly at session level because the shared session table needs
    UPDATE (idle-window slide) and DELETE (revocation). Writes are constrained by
    the role's grants instead — see the module docstring.
    """
    with _connect(resolve_kaiso_url(), "KAISO_DATABASE_URL", readonly=False) as c:
        yield c


def health() -> dict:
    """Both connections, reported separately.

    A Monarch process that is up but cannot reach one of its two databases is
    not healthy, and reporting it healthy is how a broken deploy stays broken
    quietly. /health surfaces each side so the failing one is named.
    """
    out = {}
    for label, opener in (("monarch", monarch_conn), ("kaiso", kaiso_conn)):
        try:
            with opener() as conn:
                conn.execute("SELECT 1")
            out[label] = "ok"
        except Exception as exc:
            out[label] = f"error: {type(exc).__name__}"
    return out
