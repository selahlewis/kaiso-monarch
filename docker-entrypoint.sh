#!/bin/sh
set -e

# Migrations run against MONARCH_DATABASE_URL only. They must never be pointed at
# the Kaiso Metrics database: Monarch does not own users, teams, sessions or
# proposals, and a migration run there would try to create its tables inside
# Metrics. alembic/env.py refuses to start without the variable rather than
# falling back to anything.
#
# --no-dev IS REQUIRED, not tidiness. A bare `uv run` re-resolves the environment
# and pulls the DEFAULT dependency groups back in - including `dev`, which the
# image deliberately excludes (uv sync --frozen --no-dev). So every container
# start went out to PyPI to fetch pytest and friends, and on a host with no
# outbound network it failed at startup with a DNS error rather than anything
# that named the cause. The container must start fully offline.
echo "Applying Monarch migrations..."
uv run --no-dev alembic upgrade head

# NO SEED STEP. The SAO tracker this repo descends from seeded an admin account
# with a hardcoded password on every boot. Monarch has no accounts of its own to
# seed - identity comes from Kaiso Metrics - so there is nothing to create and no
# default credential to leak.

exec "$@"
