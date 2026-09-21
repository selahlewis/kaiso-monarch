#!/usr/bin/env python
"""
Manage Monarch's simulated user base. TEMPORARY — see monarch/sim.py.

    uv run python scripts/sim_users.py seed
    uv run python scripts/sim_users.py list
    uv run python scripts/sim_users.py purge --yes

WHY A SCRIPT RATHER THAN A MIGRATION. A migration that seeded accounts would
recreate them on every deploy of a fresh database, including the real one, and
would make "are the fake users gone" a question about migration state rather than
a question anyone can answer by looking. Seeding is an action somebody takes.

TEAMS ARE LOOKED UP BY ABBREVIATION, not hardcoded by id. The simulated accounts
point at REAL teams in the Kaiso database — that is the point, since the queue
they are meant to exercise is scoped by team — and team ids are not guaranteed to
be the same on two installations.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from monarch import sim  # noqa: E402
from monarch.queries import identity  # noqa: E402

# (username, full name, role, team abbreviation or None, note)
#
# Chosen to cover every branch that behaves differently rather than to look like
# a staff list: one account per role, two teams so cross-team refusal is
# testable, one with no team at all (the "an administrator must assign a team"
# path) and one switched off (the refusal at sign-in).
SEED = [
    ("sim.member.sao",  "Sim Member (SAO)",      "member",       "SAO", "ordinary team member"),
    ("sim.member.bt",   "Sim Member (BT)",       "member",       "BT",  "second team, for cross-team checks"),
    ("sim.consulting",  "Sim Consulting",        "consulting",   "SAO", "Monarch-only role; no Metrics access"),
    ("sim.lead.sao",    "Sim Team Lead (SAO)",   "management",   "SAO", "holds the assignment queue"),
    ("sim.lead.bt",     "Sim Team Lead (BT)",    "management",   "BT",  "other team's queue"),
    ("sim.exec",        "Sim Executive",         "executive",    "SAO", "read-only strip; creates no records"),
    ("sim.admin",       "Sim System Admin",      "system_admin", "SAO", "sees across teams; Admin Settings"),
    ("sim.noteam",      "Sim No Team",           "member",       None,  "exercises the no-team state"),
]

# Seeded separately because it is created switched off, and create_user takes
# is_active as a keyword rather than from the tuple above.
INACTIVE = ("sim.inactive", "Sim Deactivated", "member", "SAO", "refused at sign-in")


def _team_ids():
    try:
        return {t["abbreviation"]: t["id"] for t in identity.all_teams()}
    except Exception as exc:
        sys.exit(f"Could not read teams from the Kaiso database: {type(exc).__name__}: {exc}\n"
                 "Simulated accounts point at real teams, so this has to work first.")


def cmd_seed(args):
    if not sim.enabled():
        print("NOTE: MONARCH_SIM_USERS is not set, so these accounts cannot sign in "
              "until it is. Seeding anyway.\n")
    teams = _team_ids()
    password = sim.default_password()

    created = []
    for username, full_name, role, abbr, note in SEED:
        team_id = teams.get(abbr) if abbr else None
        if abbr and team_id is None:
            print(f"  skipped {username}: no team with abbreviation {abbr!r}")
            continue
        uid = sim.create_user(username, full_name, role, team_id=team_id, note=note,
                              email=f"{username}@example.invalid", password=password)
        created.append((uid, username, role, abbr or "—"))

    username, full_name, role, abbr, note = INACTIVE
    uid = sim.create_user(username, full_name, role, team_id=teams.get(abbr), note=note,
                          email=f"{username}@example.invalid", password=password,
                          is_active=False)
    created.append((uid, username, role, abbr))

    print(f"{len(created)} simulated accounts ready.\n")
    for uid, username, role, abbr in created:
        print(f"  {uid:>10}  {username:<18} {role:<14} {abbr}")
    print(f"\nPassword for all of them: {password}")
    print("Set MONARCH_SIM_PASSWORD to change it, then re-run seed.")


def cmd_list(args):
    rows = sim.all_users()
    if not rows:
        print("No simulated accounts.")
        return
    print(f"{len(rows)} simulated accounts:\n")
    for r in rows:
        state = "" if r["is_active"] else "  (inactive)"
        print(f"  {r['id']:>10}  {r['username']:<18} {r['role']:<14} "
              f"team={r['team_id'] or '—'}{state}")


def cmd_purge(args):
    """Accounts first, then the rows they authored. Both, or neither is a cleanup."""
    if not args.yes:
        sys.exit("Refusing to purge without --yes. This deletes every simulated "
                 "account AND every record, hour and update they authored.")
    accounts = sim.delete_all_users()
    counts = sim.purge_authored_rows()
    print(f"Deleted {accounts} simulated accounts.")
    for table, n in counts.items():
        print(f"  {table}: {n} rows")
    print("\nNow: uv run alembic downgrade 0002_records  (drops the simulated tables)")


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="create or refresh the simulated accounts").set_defaults(fn=cmd_seed)
    sub.add_parser("list", help="show the simulated accounts").set_defaults(fn=cmd_list)
    p = sub.add_parser("purge", help="delete the accounts and everything they authored")
    p.add_argument("--yes", action="store_true", help="required; this is not reversible")
    p.set_defaults(fn=cmd_purge)
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
