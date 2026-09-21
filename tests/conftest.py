"""Test fixtures.

TWO TIERS, on purpose. Unit tests touch no database and always run — nav
invariants, permission predicates, CSRF, SQL adaptation. Integration tests need a
real PostgreSQL and carry the `postgres` marker.

THERE IS NO SQLITE. Monarch dropped it entirely: running tests on an engine the
application never uses is how a migration passes in CI and fails on deploy. The
SAO tracker this repo descends from did exactly that, and three of its migrations
carried SQLite-specific workarounds as a result.

An integration test SKIPS locally when no database is configured, but in CI
MONARCH_TEST_REQUIRE_DB=1 turns that skip into a failure — a silently skipped
suite is indistinguishable from a passing one, and that is the failure mode this
guard exists to prevent.
"""

import os

import pytest

TEST_DB_URL = os.environ.get("MONARCH_TEST_DATABASE_URL", "")
REQUIRE_DB = os.environ.get("MONARCH_TEST_REQUIRE_DB", "").strip().lower() in ("1", "true", "yes")


def pytest_configure(config):
    config.addinivalue_line("markers", "postgres: needs a live PostgreSQL database")


@pytest.fixture(scope="session")
def db_url():
    if not TEST_DB_URL:
        if REQUIRE_DB:
            pytest.fail(
                "MONARCH_TEST_DATABASE_URL is unset while MONARCH_TEST_REQUIRE_DB=1. "
                "CI must run the integration tests, not skip them."
            )
        pytest.skip("MONARCH_TEST_DATABASE_URL not set - integration tests skipped")
    return TEST_DB_URL


@pytest.fixture(scope="session")
def migrated_db(db_url):
    """A database with Monarch's migrations applied, torn down afterwards."""
    from alembic import command
    from alembic.config import Config

    os.environ["MONARCH_DATABASE_URL"] = db_url
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    yield db_url
    command.downgrade(cfg, "base")


@pytest.fixture
def conn(migrated_db):
    from monarch.db import monarch_conn

    with monarch_conn() as c:
        yield c
