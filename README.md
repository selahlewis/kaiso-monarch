# Kaiso Monarch

**Delivery tracking for iGovTT consulting teams.** Kaiso Metrics reports on work
coming *in* — leads, opportunities, proposals. Monarch covers what happens
*after* we win it: who is assigned, how many hours it takes, and what moved week
to week.

Built with FastAPI, server-rendered Jinja2 and HTMX — the same shape as Metrics,
and deliberately so. No SPA, no build step.

> **Status: both domains are in.** The shell, navigation, shared sign-in, the
> assignment queue, per-team configuration, migrations and the test suite are in
> place. **Work items** — CRM engagements picked up from the queue, and local
> items anyone on a team can raise — are built end to end, with assignments,
> hours, update notes and KPI tags.
>
> So is the **delivery** half: picking a proposal up out of the queue, assigning
> a primary and secondary resource, logging hours against a project and writing
> update notes. No section renders a placeholder any more.
>
> Still open: Entra sign-in, and getting a backup copy off this host — the dumps
> run nightly and restore cleanly, but they land on the same disk the database
> sits on. The `hod` → `management` rename is done; see below.

---

## How it fits with Kaiso Metrics

**Two databases on one server.**

| | `monarch` | `kaiso` |
|---|---|---|
| Owner | Monarch | Kaiso Metrics |
| Monarch's access | read/write | narrow role — see `scripts/grants.sql` |
| Holds | `monarch_*` only | users, teams, proposals, sessions |

PostgreSQL cannot join across databases, so there are **no foreign keys between
them**. Every cross-database reference is a plain integer or text column, and
integrity across that line is enforced in application code. All such reads go
through `monarch/queries/identity.py` and `monarch/queries/proposals.py` so there
is one place to look for them.

The upside is that Monarch's migrations are *structurally* incapable of touching
Metrics' tables rather than merely conventionally so — and a test enforces it.

### One account, either front door

Monarch has **its own login page**, and it is **not** a second account system.
It authenticates against the same `users` table, using the same bcrypt hashes,
and mints a row in the same `sessions` table — same cookie, same opaque token,
same 30-minute sliding window.

So you can start in either app. Sign in at Monarch and you are signed in to
Metrics; sign out of either and both end.

**Nothing synchronises between the apps, because nothing is duplicated.** There
is one `users` table and one `sessions` table, in the `kaiso` database, read
directly by both. No user copying, no session federation, no token exchange, no
drift. The only sync on the server is SuiteCRM → `kaiso`, which is Metrics'
worker; Monarch reads the result.

What Monarch deliberately does **not** do:

- **Set or change a password.** Metrics owns `users`, and Monarch's role is
  SELECT-only on it — it could not write a hash if it tried. There is no
  `hash_password` in the codebase and a test asserts its absence. Accounts,
  resets and first-login changes all go to Metrics; an account carrying
  `must_change_password` is sent there rather than signed in.
- **Run the Entra SSO flow.** SSO accounts hold an unusable password sentinel, so
  password sign-in fails closed for them and the login page points them at
  Metrics' Microsoft sign-in. See the decision below — this is deliberate for
  now, and expected to change.

### Decision: Entra sign-in reaches Monarch via Metrics, for now

**Intended end state:** everyone signs in with Entra. Local passwords are for
administrators only — and in practice that is already true, because the CRM sync
provisions accounts with an unusable password hash, so a synced user *cannot*
use Monarch's password form even if they try.

**Today (A).** Monarch runs no OIDC client. An Entra user's route in is: Monarch's
login page tells them to use Microsoft → they sign in at Metrics → Metrics mints
the shared session → for a `consulting` account, Metrics lands them on its
`/no-access` page, which names Monarch and links to it → the shared cookie signs
them straight in.

It works, and the cost is one interstitial page on the way in. That page is
therefore part of a normal sign-in journey, not an error state, and must read as
a signpost rather than a refusal.

**Eventually (C): Monarch gets its own Entra client.** Removes the Metrics hop
entirely, and removes the dependency below. `session.start()` already accepts
`method=METHOD_SSO`, so the session side needs nothing new; Authlib is already
the established pattern in Metrics.

**The long pole is not the code.** It needs a redirect URI registered by the AD
team, and that URI must be a real HTTPS URL — so the chain is:

```
DNS  ->  certificate  ->  AD registration request  ->  implement C
```

The registration cannot sensibly be requested before the hostname exists, and the
AD team's turnaround is outside this project's control. C is gated on the DNS
work, not on developer time. It also introduces a second client secret to store
and rotate; decide where that lives before there are two.

**The dependency this leaves in place meanwhile:** if Metrics is down, Entra users
cannot sign in to Monarch at all, because the local form is useless to accounts
with no password. Administrators still get in. That is the price of the single
OIDC client, and C is what removes it.

This is also why Monarch's role on the Kaiso database is not purely read-only:
sliding the idle window is an `UPDATE` on `sessions`, so a `SELECT`-only grant
would log people out mid-task. The grant is SELECT on the business tables plus
SELECT/INSERT/UPDATE/DELETE on `sessions` alone.

### How a proposal reaches Monarch

Metrics' CRM sync already derives a per-service flag on every proposal —
`svc_x = 1` when `cost_x > 0` — from SuiteCRM. Every proposal is costed even when
the fee is waived, so the flag reliably indicates the service is attached.
Monarch reads it. **Nothing is ticked in SuiteCRM and nothing is written back.**

Which flag a team watches is configuration, in `monarch_team_config`: SAO watches
Technical Advisory, BT watches Business Advisory. A third team is a row, not a
release.

Projects are keyed on `crm_proposal_id` — SuiteCRM's stable id — **never** on
`proposals.id`, which is a `SERIAL` that changes if a record is purged and
re-synced. Monarch snapshots what it needs, so a purge *detaches* a project
rather than gutting it, and a returning proposal re-attaches on its own.

### A team's queue is empty until somebody configures it

This is worth stating plainly because it looks like a bug and is not. The queue
reads proposals carrying **that team's configured service flag**. With no row in
`monarch_team_config`, `views._viewable_teams` filters every team out and the
queue is empty for everyone — however many flagged proposals the CRM holds, and
including for a `system_admin`.

Set it under **Admin Settings**: pick the flag for each team and save. SAO
watches Technical Advisory, BT watches Business Advisory. A third team is a row,
not a release.

### Two kinds of work item, one table

A **work item** is the unit of work. There are two kinds, and the difference is
where it came from — not what it is:

| | CRM | Local |
|---|---|---|
| Comes from | the Metrics proposal queue | somebody creates it in Monarch |
| Who is on it | one primary, one secondary | **any number of people** |
| `origin` | `'crm'` | `'local'` |
| Who creates it | a Team Lead, picking it up | any team member except an executive |
| Keyed on | `crm_proposal_id` | nothing upstream |
| Snapshot | copied from the proposal | none — every snapshot column is NULL |
| Carries | assignments, hours, update notes, KPIs | the same |

Both live in `monarch_projects`. They used to be two tables — `monarch_records`
held the locally-created half — but a record and a local work item were the same
idea under two names, and having both meant two answers to "where does my work
go". Migration `0005` folded them together.

**`origin` is stored, never derived from `crm_proposal_id IS NULL`.** This is the
part worth being careful about. A purged CRM proposal leaves its work item
DETACHED: `crm_proposal_id` still set, nothing to resolve to. Detachment is
derived on read, and if origin were derived the same way a detached client
engagement would start reading as *local* — and an ordinary member would silently
gain the right to re-tag it. Origin is a fact about how the item was created and
never changes. There is a regression test for exactly this.

#### Two seats, or a whole team

A CRM work item carries **one primary and one secondary**. That is a model rather
than a limit: a client engagement has somebody accountable for it and somebody
backing them up.

A locally-raised item carries **as many people as are on it**. A workshop the
whole team attends has no primary and no secondary, and forcing it into two seats
meant raising the same work item several times under one name just to record who
was there — the schema making people lie to it.

Both live in `monarch_assignments`. The cap did not go, it **moved**: it used to
be a table-wide `UNIQUE (project_id, role)`, and is now a PARTIAL unique index
over the two named seats only. `contributor` sits outside it, uncapped. So a CRM
item still cannot have two primaries while a workshop can have eleven people.

`UNIQUE (project_id, user_id)` is unchanged and still matters — one person appears
on one work item once, whatever the role. Without it somebody could be primary and
contributor at the same time and be counted twice by anything totalling people.

Setting the list **preserves an existing seat**: every local item created before
this change has its creator as primary, and an unrelated save does not quietly
reshuffle that into a contributor. Removing somebody keeps the hours they logged —
an assignment is who may log going forward, not a claim about the past.

### KPIs are tags, and the set is editable

A KPI is a label on a work item, not a container for it. The hierarchy used to
run the other way — four fixed modules, with hours logged *under* one via
`monarch_hours.category` — so a piece of work counted toward exactly one thing.
Now it counts toward as many as it carries, and its attribution can change
without the work moving.

**The set lives in `monarch_kpis` and is edited at runtime.** It began as a module
constant, versioned with the code; that did not survive the requirement that a
Team Lead adds a KPI without a deploy. A set somebody edits is data.

Nine are seeded: Technical Advisory, Governance, Architecture, Transformation,
Operational Excellence, Procurement Support, Innovation, Workforce Development,
Collaboration.

**Three states, not two:**

| | Offered in a picker | Existing tags | Reversible |
|---|---|---|---|
| Active | yes | render in colour | — |
| **Retired** | no | **render, greyed** | yes |
| Deleted | no | gone, by cascade | **no** |

**Retiring is not deleting**, and that is why both exist. Attribution that was
true last year does not stop having been true because the vocabulary moved on, so
retiring never touches an attachment — the chip greys rather than disappearing.
Hiding it would silently rewrite what a work item was tagged as.

A retired KPI takes no *new* attachments, but an item already carrying one keeps
it through an edit to its other tags. Otherwise saving an unrelated change would
strip the historical tag that greying exists to preserve.

**Colour comes from a palette of twelve tone slots**, not from a colour per KPI.
A KPI created today cannot have a stylesheet class of its own — there is no build
step — and storing hex on the row would put `style=` back into markup, which
`nav.py` and the chip classes exist to avoid. So each KPI stores a `tone`, the
stylesheet holds `.kpi-tone-1` … `.kpi-tone-12`, and the cost is that colour is
chosen from twelve rather than from anything. Tones 1-9 are the original nine in
their original colours, so nothing on screen changed when the set became editable.

Slugs are **derived from the label, never typed**. A KPI can be renamed; it cannot
be re-slugged, because the slug is the primary key and the foreign key every
attachment carries.

#### One save button per page

A work item page used to carry **seven forms and seven buttons** — details,
status, KPIs, assign, unassign, hours, notes — so changing three things meant
three round trips and three chances to forget one. Everything editable is now a
single form with one **Save changes** button, sticky at the foot of the form so it
is reachable while you are still editing.

`POST /projects/{id}/save` applies the lot, and three properties make that safe:

- **Five permissions, checked separately.** The page renders a block only when the
  viewer may use it, but a form is not an authorization — each part is re-checked
  server-side against the freshly read item. A part the viewer may not change is
  **ignored, not refused**: a member logging hours should not be told "no" because
  a forged `delivery_status` rode along in the request body.
- **Validated in full before anything is applied.** A bad week number must not
  leave the name saved and the hours not. A page that is half-written after a
  failure is worse than either outcome.
- **Hours and notes are optional additions, not fields with a current value.**
  Both are skipped when blank, because they are events appended to a history —
  "no change" is the empty box, and saving twice does not append twice.

Deleting stays its own button, deliberately. It is not a change to save: it is
destructive, irreversible through the application, and must never ride along with
a rename.

A checkbox group submits nothing when everything is unticked, which is
indistinguishable from "that block was not on the page" — so the KPI and
assignment blocks each post a hidden marker saying they rendered. Only then is an
empty selection read as "clear them all".

#### A team narrows the list for itself

A Team Lead cannot add a KPI or retire one — that is the org-wide vocabulary, and
they cannot reach Admin Settings. What they can do, under **Team KPIs**, is choose
which of the existing KPIs their own team works to.

**Opt-out, not opt-in.** `monarch_team_kpi_optouts` stores deactivations only, so
a team that has never touched it sees everything, and a KPI added org-wide reaches
every team at once. The alternative — a row per enabled KPI — would mean adding
one silently did nothing until somebody switched it on once per team.

This layer only ever **narrows**. A globally retired KPI is unavailable everywhere
whatever a team says; the two answer different questions, and "withdrawn from use"
beats "not how this team works".

**Switching one off does not untag anything.** Work items already carrying it keep
it, still show it, and survive an edit to their other tags — the same rule
retirement follows, and for the same reason: anything else silently rewrites what
an item was tagged as.

| | Add / retire a KPI | A team's selection |
|---|---|---|
| Team Lead | no | **their own team** |
| Executive | **yes** | no |
| System admin | **yes** | any team |

Executives shape the vocabulary because they are accountable for what the numbers
mean; which KPIs a particular team works to is that lead's business.

#### Selecting them

KPIs are chosen with **toggle buttons**, not a `<select multiple>` — click one and
it lights up. Each toggle is a real checkbox inside its label, moved out of sight
rather than hidden, so it stays focusable, stays in the accessibility tree, and
responds to space. The lit state is CSS (`input:checked + .kpi-chip`), so it works
before htmx loads and with script disabled.

Unselected toggles keep the KPI's own colour, drained, rather than going a uniform
grey — nine identical grey buttons would be nine identical buttons. Selected adds
a ring in the chip's own ink, so the state does not rest on opacity alone.

**A work item may carry as many KPIs as apply.** That was always true — the
composite primary key allows it and `set_kpis` always took a list — but a
multi-select box hid it behind a convention most people never discover.

#### Permanently deleting one

The only irreversible action, and the only one that changes what a work item was
tagged as. Three things must be true, and each refuses differently so the
operator can tell which one stopped them:

1. **Administrators only.** Retiring is for leads and executives; this is not.
2. **It must already be retired.** There is no reason to reach for the
   irreversible step before the reversible one.
3. **Nothing carrying it has hours in the CURRENT fiscal year.** This year's
   attribution must not change underneath whoever is reporting on it. A closed
   year may go — deliberately, with the affected items and years named on screen
   and a confirmation ticked.

A work item has no fiscal year of its own, so **the hours logged against it are
what date it**. An item with no hours belongs to no year and blocks nothing.

Both retiring and deleting are written to the change log with who did it; the
deletion row records that the warning was shown and confirmed, how many items
lost the tag, and from which years. Deleting a KPI untags work — it never deletes
the work or its hours.

**Who may do what:**

| | View | Log hours | Re-tag a LOCAL item | Re-tag a CRM item | Add/retire a KPI | Delete a KPI |
|---|---|---|---|---|---|---|
| Its creator | yes | **yes** (auto-assigned primary) | **yes** | n/a | no | no |
| Assignee | yes | yes | no | **no** | no | no |
| Peer on the same team | yes | no | no | no | no | no |
| Their Team Lead | yes | **no** | yes | **yes** | **yes** | no |
| System admin | across teams | **no** | yes | yes | **yes** | **yes** |
| Executive | yes | no | creates none | no | **yes** | no |

**The CRM rule is the substance of this.** A Metrics-derived project represents a
real client engagement, and which KPIs it counts toward is a reporting judgement —
it belongs to whoever is accountable for the team's numbers, not to whoever
happens to be assigned to the work. Being assigned means you log hours against it;
it does not mean you decide what it counts as.

Chips render for **everyone** who can open an item, including people who cannot
change them. Being unable to re-tag a client engagement is not a reason to be
unable to see what it counts toward.

Hours remain the narrowest gate of all: assignees only, never the lead. Hours are
an assertion about work someone personally did.

---

## Prerequisites

| | |
|---|---|
| Python | 3.12+ |
| [uv](https://docs.astral.sh/uv/) | latest |
| PostgreSQL | 16 (two databases) |

**PostgreSQL is the only supported backend. There is no SQLite fallback**, in the
app or in the tests — running tests on an engine the application never uses is
how a migration passes in CI and fails on deploy.

## Local setup

```
uv sync
cp .env.example .env      # then fill in the two database sections
docker compose --profile dev up -d postgres
uv run alembic upgrade head
uv run uvicorn monarch.main:app --port 8509 --reload
```

`--profile dev` is required: the bundled PostgreSQL is deliberately gated so it
cannot start on the server, where one is already running.

Then `http://localhost:8509`, which presents Monarch's own sign-in page. Use a
username and password from the `users` table in the Kaiso database — Monarch has
no accounts of its own to seed.

### If uv fails to fetch Python on a managed Windows machine

`uv sync` may stop with *"Missing expected target directory for Python minor
version link"*. That is uv trying to install its own Python 3.12 into
`AppData\Roaming\uv\python`, which corporate policy commonly blocks by refusing
symlinks. It is an environment restriction, not a problem with this project —
Docker and CI are unaffected, because both run Linux on `python:3.12-slim`.

Either install Python 3.12 yourself and let uv find it, or work in a plain venv:

```
python -m venv .venv && .venv\Scripts\pip install -e . && .venv\Scripts\pytest
```

Relocking without the download (needed only if you change dependencies):

```
UV_PYTHON_DOWNLOADS=never uv lock --python-preference only-system
```

## The simulated user base — TEMPORARY

**Monarch has no accounts of its own.** It authenticates against the `users`
table in the Kaiso database through a SELECT-only grant, and `sessions.user_id`
is a foreign key into that same table. So there is no way to invent a test
account, and no way to mint a session for one if there were — which makes it
impossible to exercise anything role-shaped without editing production identity
data or waiting for Entra.

`MONARCH_SIM_USERS=1` switches on a parallel user base in **Monarch's own**
database, with its own session table and its own cookie.

```
MONARCH_SIM_USERS=1  in .env, then:
uv run alembic upgrade head
uv run python scripts/sim_users.py seed     # 9 accounts, one per role
uv run python scripts/sim_users.py list
```

Nine accounts covering every branch that behaves differently: one per role, two
teams so cross-team refusal is testable, one with no team (the "an administrator
must assign a team" state) and one switched off (the refusal at sign-in). They
all share `MONARCH_SIM_PASSWORD`, default `monarch-sim`.

**The id band is the load-bearing part.** `monarch_projects.created_by`,
`monarch_assignments.user_id` and `monarch_hours.user_id` are soft references to
`kaiso.users.id` — plain integers with no foreign key, because none can exist
across two databases. A simulated account issued id 6 would silently share every
one of those rows with a real person, and the damage would only surface once the
fake accounts were deleted and real hours went with them. Simulated ids therefore
start at **900,000,000**, and `sim.is_sim_user_id()` checks the band rather than
assuming it. That is also what lets `purge` find their rows when the accounts
themselves are already gone.

**It is not gated on `ENVIRONMENT`.** The staging box runs with
`ENVIRONMENT=production` because it is the same deployment as the real one, so
refusing to start there would disable the flag exactly where it is wanted. The
safeguard is visibility instead: every page of a simulated session carries a
standing banner. Leave the flag unset on any deployment holding real hours — with
it unset the simulated tables are never read and a simulated username cannot sign
in.

**Removing it**, once Monarch has its own Entra client:

```
unset MONARCH_SIM_USERS
uv run python scripts/sim_users.py purge --yes   # accounts AND their rows
```

then delete `monarch/sim.py`, `scripts/sim_users.py`, `tests/test_sim.py` and the
three call sites they name — two in `monarch/session.py`, one in
`monarch/routers/auth.py`, each marked `TEMPORARY`.

**Dropping the tables is now a FORWARD migration, not a downgrade.** `0003_sim_users`
was written to be undone with `alembic downgrade 0002_records` while it was last in
the chain. It no longer is: `0004_vacation` sits on top, and alembic unwinds in
order — that downgrade would drop `monarch_vacation`, and real leave data with it,
on the way past. Write a new migration whose `upgrade()` drops
`monarch_sim_sessions` and `monarch_sim_users`, and leave the chain moving
forwards.

This is the ordinary cost of building on top of something temporary, not a mistake
in `0003`. It is written down here because the instruction that used to be correct
is now actively dangerous.

## Tests

```
uv run pytest                                              # unit tests only
MONARCH_TEST_DATABASE_URL=postgresql://... uv run pytest   # everything
```

Two tiers. Unit tests touch no database and always run: navigation invariants,
permission predicates, SQL dialect, CSRF. Integration tests carry the `postgres`
marker and run the real migration against a real database.

In CI, set `MONARCH_TEST_REQUIRE_DB=1` — it turns a skipped integration suite
into a failure, because a silently skipped suite is indistinguishable from a
passing one.

## Layout

```
monarch/
  main.py          app factory; every section route registered FROM nav.py
  nav.py           role -> sections registry. Drives BOTH the rail and the guards
  auth.py          roles and permission predicates
  session.py       the shared Kaiso session (same table, same cookie)
  passwords.py     bcrypt VERIFY only - Monarch never sets a password
  db.py            two-connection PostgreSQL layer, ?-placeholder dialect
  csrf.py          token guarding the write paths
  config.py        environment-read settings
  rendering.py     Jinja environment and the context every page gets
  fiscal.py        the Oct-Sep fiscal calendar hours are filed against
  sim.py           TEMPORARY simulated user base. Delete with Entra
  kpis.py          THE nine KPIs: slugs, labels, chip colours, validation
  queries/
    identity.py    EVERY read of the Kaiso database. One place, on purpose
    proposals.py   the service-flag queue read
    projects.py    the delivery domain: pick-up, assignment, hours, updates
    team_config.py per-team Monarch settings, in Monarch's own database
    vacation.py    leave, on the fiscal grid and counted as no KPI's work
    audit.py       the change log. Records, never gates
  routers/auth.py     sign in and sign out
  routers/views.py    section handlers
  routers/projects.py delivery write paths. THREE gates, not one:
                      manage (lead) > note (assignees + lead) > hours (assignees)
  routers/vacation.py leave write path
  routers/admin.py    the team-config write path
templates/         base shell, sidebar, pages
static/            monarch.css, vendored htmx
alembic/           migrations - raw SQL, no ORM, no autogenerate
scripts/grants.sql the Kaiso-side role, and the hod -> management rename
scripts/sim_users.py  seed / list / purge the simulated accounts
tests/
```

## Conventions

**Navigation and authorization come from one table.** `nav.py` maps role to
sections; `main.py` registers each route *from* that entry and derives its guard
from it. A section a role cannot see is a route that role cannot reach, by
construction. Import-time assertions catch a role with no strip, a section with
no group and a duplicate label — all of which otherwise fail silently.

**Role is not team.** Five roles (`member`, `consulting`, `management`,
`executive`, `system_admin`), any number of teams. Which team's data you see
comes from `users.team_id`. "Management — SAO" is composed for display; it is not
an identity. Encoding the team in the role was tried in Metrics and removed.

**`consulting` is the Monarch-only role.** One account in the shared `users` table,
one password, nothing duplicated and nothing to sync — but no access to Kaiso
Metrics. Inside Monarch it behaves exactly like `member`; the entire difference
lives on the Metrics side.

It only works if Metrics agrees, and in a specific way:

- Metrics' `nav.strip_for` **fails open** — an unrecognised role falls back to
  the *Executive* strip. Adding the role here alone would hand these accounts the
  board view of Metrics rather than nothing. Metrics must carry `consulting` with
  an **empty** strip.
- Refusing them at Metrics' login is **not sufficient**. The session is shared,
  so someone who signs in at Monarch holds a cookie Metrics honours. The refusal
  has to be in Metrics' route guards, which an empty strip already produces.

Assign it in Metrics' Admin Settings — its role picker renders from `auth.ROLES`,
so the option appears once the role is added there.

**Write paths are not sections.** `nav.py` drives the GET routes and their
guards, but a POST has no rail entry and no strip names it, so there is nothing
to derive a guard from. Each write route therefore states its own — and every one
re-reads its subject from the database and re-checks permission against the row
it actually found. A rendered form is not an authorization.

**A refusal must not be an oracle.** "No such record" and "not yours to open"
redirect identically; distinguishable responses would let anyone enumerate which
record ids exist and who owns them.

**Validate the whole coordinate, not the parts with constraints behind them.**
`monarch_hours.fiscal_year` is `TEXT` with no `CHECK`, and it is part of the grid
key — so a blank one writes a row that upserts against nothing, reports under no
fiscal year, and inflates that record's total permanently. Two related traps in
the same guard: NaN compares false against every bound, so `hours < 0` waves it
through, and PostgreSQL orders numeric `NaN` *above* all values, so
`CHECK (hours >= 0)` accepts it too — one such row makes `SUM(hours)` NaN for
that record from then on.

**The CSRF token follows `session.current_token`**, never a cookie name read
directly. There are two session stores while the simulated user base exists, and
a token derived from the wrong one is minted for a different session than the
request is authenticated as. Reading `session.COOKIE_NAME` here was a real hole:
a simulated session does not set that cookie, so every simulated user received
`HMAC(secret, "")` — one constant shared by all of them, which validated
perfectly and protected nothing.

**Hours are filed against a fiscal coordinate**, `(fiscal_year, month_number,
week_number)`, and re-entering a week replaces that cell rather than adding to
it. `monarch/fiscal.py` is the single implementation of that calendar — and its
October-to-September convention **has not been confirmed against Metrics' own
reporting**. If it differs, that file and `tests/test_fiscal.py` are the only
things to change.

**Monarch is teal; Metrics is blue.** The palette in `static/css/monarch.css`
comes from Monarch's own logo — `#016F88` for the wordmark teal, `#00F1FD` for
the crown — rather than from Metrics' `theme.py`, which is where it started. The
two apps are siblings, not twins. Every colour below the `:root` block is a
token: there are no bare hex values, so a palette change is one edit and cannot
leave a stale button behind. State colour is deliberately *not* brand — `--ok` is
green, because a teal "Saved." next to a teal primary reads as decoration.

**No emoji.** Icons are SVG path data on the `Section`, stroked and coloured by
the stylesheet, so an icon inherits the rail's active state instead of carrying
its own colour. Emoji render differently per OS and per browser and carry no
accessible name.

**Alembic is a migration runner, not an ORM.** Migrations are hand-written raw
SQL via `op.execute`. Data access is `monarch/db.py`, which shares Metrics'
`?`-placeholder dialect so a query moves between the two apps unchanged.

**Logged hours are not deleted by accident.** Deletion is a soft delete, and no
Monarch table is reachable by Metrics' CRM purge. A project with hours against it
is never removed by a sync — only deliberately, by a Team Lead or administrator,
with the hours total recorded in the audit row.

That covers deletion *through the application*. It is not the same as the data
being safe: see Backups below, which now runs nightly and has been restore-tested,
but writes to the same disk the database sits on.

## Deployment

Monarch runs on the Kaiso server as **its own stack**, alongside the Metrics
stack rather than inside it — so a Monarch deploy never bounces the CRM sync
worker. It attaches to the Metrics stack's Docker network to reach PostgreSQL by
service name, without publishing the database port to the host.

| | Now | Once DNS + TLS are in place |
|---|---|---|
| Monarch | `http://<kaiso-host>:8509` | `https://monarch.igovtt.tt` |
| Metrics | `http://<kaiso-host>:8505` | `https://kaisometrics.igovtt.tt` |
| Proxy | none — direct to the published port | Nginx Proxy Manager, TLS terminated there |
| `KAISO_COOKIE_DOMAIN` | **empty** | `.igovtt.tt` on **both** apps |

Deploy either way is `git pull` on the server, then
`docker compose up -d --build`.

`docker compose up` starts **only** the app. The bundled PostgreSQL sits behind
the `dev` profile and cannot start by accident on the server, where a second
instance would leave Monarch writing to an empty database while Metrics carried
on using the real one.

### Rolling back

**A rollback is an image tag AND a migration state, not just an image tag.** The
entrypoint runs `alembic upgrade head` on every start, so an image that predates a
migration the database has already applied cannot start at all:

```
ERROR [alembic.util.messaging] Can't locate revision identified by '0003_sim_users'
FAILED: Can't locate revision identified by '0003_sim_users'
```

Verified, not assumed — `monarch-monarch:rollback-20260914-1525` carries only
`0001_monarch_baseline`, and starting it against a database at `0003` produces
exactly the above and the container exits. It fails loudly and changes nothing,
which is the right direction, but it is not a rollback.

**Before rolling back, check what the target image knows:**

```
docker run --rm --entrypoint sh monarch-monarch:<tag> \
    -c 'ls /app/alembic/versions/*.py' | xargs -n1 basename
docker exec kaiso-metrics-postgres-1 psql -U kaiso -d monarch \
    -tAc 'SELECT version_num FROM alembic_version'
```

If the target carries the database's current revision, the rollback is just a
retag and a restart:

```
/opt/monarch/scripts/backup.sh                       # always, first
docker tag monarch-monarch:<tag> monarch-monarch:latest
docker compose up -d                                 # NOT --build; that rebuilds from source
curl -s localhost:8509/healthz
```

If the database is **ahead** of the target, the only way back is
`alembic downgrade`, and that is a data decision rather than a deployment one.
Going back past `0005_kpi_tags` drops every KPI attachment and restores an empty
`monarch_records`; past `0004_vacation`, every recorded week of leave. Read the
migration's `downgrade()` before running it, take a backup, and expect to lose
whatever the newer schema was holding. Rolling *forward* with a fix is usually the
cheaper answer.

**Tag with the commit, not only the date.** `rollback-20260914-1525` says when it
was built and nothing about what is in it; finding out meant starting the image
and listing a directory. Tag both:

```
docker tag monarch-monarch:latest monarch-monarch:$(git rev-parse --short HEAD)
```

### The cookie domain is the deployment's sharpest edge

Both apps share one session cookie. A cookie with no `Domain` is host-only — but
**cookie scope ignores the port**, which is what makes the current setup work and
what will break when DNS lands.

**Today, no DNS and no certificate.** Both apps are reached by IP on the same
host, differing only by port, so the browser already sends Metrics' cookie to
Monarch. Shared sign-in works with `KAISO_COOKIE_DOMAIN` **empty**. Setting it to
`.igovtt.tt` now would make things worse, not better: a response may only set a
cookie for a domain it is actually served from, so the browser would reject it
outright and sign-in would appear to do nothing.

`KAISO_COOKIE_SECURE` must also stay unset. The app follows the request scheme
and correctly omits `Secure` over plain HTTP. Forcing it on would have the
browser silently discard the cookie — the failure that broke Metrics' first pilot
sign-in.

**Once DNS and TLS are in place**, `kaisometrics.igovtt.tt` and
`monarch.igovtt.tt` are different hosts, the cookie stops being shared, and the
two apps redirect-loop between each other with nothing in either log to explain
it. At that point, and not before, set on the server `.env` of *both* apps:

```
KAISO_COOKIE_DOMAIN=.igovtt.tt
```

Metrics must also pass `domain=` to its `set_cookie` and `delete_cookie` calls;
the variable alone does nothing there. The value must be identical in both apps
and identical between set and delete, or sign-out silently leaves the cookie in
place.

Because the two hostnames share only the apex, that cookie will then be sent to
**every** host under `igovtt.tt`. It is `HttpOnly` and (over HTTPS) `Secure`, so
no page can read it with script and it does not travel in clear — but any server
on the domain sees it in request headers. If that is not acceptable, the
alternative is to put both apps under a deeper shared parent
(`*.kaiso.igovtt.tt`) and scope the cookie there. **DNS has not been created yet,
so this is the cheapest possible moment to make that call.**

### Cutover checklist, for when DNS and the certificate arrive

1. Create the NPM proxy hosts. Metrics already proxies to its published port —
   copy that pattern rather than inventing one.
2. Confirm NPM forwards `X-Forwarded-Proto`; uvicorn already runs with
   `--proxy-headers --forwarded-allow-ips "*"`, which is what makes the `Secure`
   flag correct on the public site.
3. Set `KAISO_COOKIE_DOMAIN=.igovtt.tt` in **both** apps' `.env`, and deploy the
   matching Metrics code change at the same time.
4. Update `KAISO_METRICS_URL` in Monarch's `.env` to the HTTPS hostname.
5. Sign in to Metrics, then open Monarch. Landing on a page rather than bouncing
   back is what proves the cookie domain is right.
6. Sign out and confirm the cookie is actually gone from the browser, not just
   that the page redirected — a domain mismatch on delete fails silently.

### Backups

**Nightly, 02:30, via cron.** `scripts/backup.sh` dumps both databases and the
role definitions to `/opt/monarch-backups/backups/<timestamp>/`, keeps 14 days,
and is scheduled from `dev_amber`'s crontab.

This matters more for Monarch than for Metrics. Metrics is a *reporting* app: its
PostgreSQL is a mirror of SuiteCRM, rebuilt by the sync worker, so losing it means
a resync rather than lost information. Monarch is the opposite — hours and update
notes are **original records that exist nowhere else**, nobody can reconstruct how
many hours they worked three months ago, and there is no upstream system to
re-import from.

What each run produces:

```
2026-09-15_023000/
  globals.sql        roles and their passwords — see below
  monarch.dump       custom format, compressed
  kaiso.dump         custom format, compressed
  MANIFEST.sha256    checksums
```

**`globals.sql` is not optional.** The per-database dumps carry no role
definitions, so restoring them onto a fresh server would bring the data back and
leave `monarch` and `monarch_reader` nonexistent — the app would come up unable
to connect as either. That file is the difference between a restore and a pile of
tables.

**Every dump is verified before it is kept.** `pg_dump` exiting 0 means it wrote a
file, not that the file can be read back, so each dump is written inside the
database container, checked with `pg_restore --list`, and only then copied out. A
run that fails part way deletes its own directory rather than leaving something
that looks like a good backup.

Restoring into a scratch copy, which is how to check one without going near the
live database:

```
D=/opt/monarch-backups/backups/<timestamp>
docker cp $D/monarch.dump kaiso-metrics-postgres-1:/tmp/r.dump
docker exec kaiso-metrics-postgres-1 psql -U kaiso -d postgres \
    -c 'CREATE DATABASE monarch_restore_check OWNER monarch'
docker exec kaiso-metrics-postgres-1 \
    pg_restore -U kaiso -d monarch_restore_check --no-owner /tmp/r.dump
```

Restoring *over* a live database additionally needs `--clean --if-exists`, and
should be done with the app stopped.

**This has been done, not merely written down.** Both dumps were restored into
scratch databases and compared against the originals: identical table counts, row
counts, 25 indexes including the partial uniques that stop duplicate hours, and a
matching content hash on `monarch_audit`.

#### What this does NOT cover

`/opt` and `/var/lib/docker` are **the same filesystem** on this host. These dumps
survive `docker compose down -v`, a dropped table and a bad migration — the
realistic failures — but **not the loss of the disk or the VM**. Getting a copy
off this box is still open, and is the remaining gap.

### Proxy headers

The container runs uvicorn with `--proxy-headers --forwarded-allow-ips "*"`.
These are **not** cosmetic: without them the request scheme always reads `http`,
the session cookie is never marked `Secure` on the public site, and sign-in
appears to do nothing with no error anywhere. NPM must forward
`X-Forwarded-Proto`.

### First-run checklist on the server

1. Create the database and role, and apply `scripts/grants.sql` against the
   **`kaiso`** database (see the file — it is not part of Monarch's migrations,
   and cannot be).
2. Copy `.env.example` to `.env` and fill it in. `.env` stays on the server and
   is git-ignored, so it survives `git pull`. Never commit a real password — and
   rotate anything that has ever been committed, since git history keeps it.
3. The Metrics network is `kaiso-metrics_default` (already the compose default).
   `MONARCH_POSTGRES_HOST` and `KAISO_POSTGRES_HOST` should both be `postgres` —
   the Metrics stack's service name, which resolves on that network.
4. `docker compose up -d --build`.
5. Leave `KAISO_COOKIE_DOMAIN` and `KAISO_COOKIE_SECURE` **empty** — there is no
   DNS or certificate yet, and setting either one now breaks sign-in silently.
   Point `KAISO_METRICS_URL` at `http://<kaiso-host>:8505`.
6. Check `http://<kaiso-host>:8509/healthz` — it touches **both** databases and
   names the failing one. A process that is up but cannot reach one of them
   reports `degraded` with a 503.
7. Sign in at Monarch directly, then open Metrics in the same browser — you
   should already be signed in there. Then do it the other way round. That pair
   of checks is what proves the shared session store is working.
8. **Configure each team's service flag under Admin Settings.** Until this is
   done `monarch_team_config` is empty, and the queue is empty for everyone
   regardless of what the CRM holds — see "A team's queue is empty until somebody
   configures it" above. SAO watches Technical Advisory, BT watches Business
   Advisory.

## The `hod` -> `management` rename — DONE

**Applied.** `users.role` carries no `hod` rows, `users_role_backup_pre_management`
holds the rollback snapshot, and both apps are deployed with code that knows the
new value. Verified on 2026-09-15:

| | |
|---|---|
| `kaiso.users` | 4 `management`, 3 `executive`, 38 `member`, 2 `system_admin`, **0 `hod`** |
| Rollback snapshot | `users_role_backup_pre_management` present |
| Metrics `auth.ROLES` | carries `management`, asserted against `nav.STRIPS` at import |
| Monarch `auth.ROLES` | carries `management` |

It was a two-repo change because both apps read the same column, and an app that
does not know the value falls back for it. Running the `UPDATE` ahead of either
deploy would have degraded those accounts silently, with nothing in any log.

The `UPDATE` stays commented out in `scripts/grants.sql` as the record of what was
run. Re-running it is harmless — no `hod` rows remain and the snapshot table is
`CREATE TABLE IF NOT EXISTS` — but there is nothing left for it to do.

Everything above it in that file — the `monarch_reader` role and its grants — is
what Monarch needed to start, and is also applied.
