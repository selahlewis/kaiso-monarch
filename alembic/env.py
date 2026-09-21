"""Alembic environment for Monarch.

Points at MONARCH_DATABASE_URL and nothing else. There is no autogenerate and no
target_metadata: Monarch has no ORM models, migrations are hand-written raw SQL,
and autogenerate against a database that also contains tables Monarch does not
own would propose dropping them.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from monarch.db import resolve_monarch_url

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = None


def _url() -> str:
    url = resolve_monarch_url()
    if not url:
        raise RuntimeError(
            "MONARCH_DATABASE_URL is not set. Alembic must never fall back to the "
            "Kaiso database — a migration run against it would try to create "
            "Monarch's tables inside Metrics."
        )
    return url


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=None, literal_binds=True,
                      dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
