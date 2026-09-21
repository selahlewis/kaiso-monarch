"""
monarch.queries.kpis — the KPI vocabulary, which is now editable at runtime.

A KPI IS A TAG ON A WORK ITEM, and the set of tags is data rather than code: a
Team Lead adds one without a deploy. monarch.kpis keeps what is not data — the
colour palette and the slug rules.

THREE STATES, NOT TWO. Active, retired, gone.

  ACTIVE    offered in every picker, renders in colour.
  RETIRED   soft-deleted. Not offered for new tagging; existing attachments stay
            and still render, greyed. Reversible.
  GONE      the row is deleted and, by cascade, every attachment with it. This is
            the only irreversible one, and the only one that changes what a work
            item was tagged as.

RETIRING IS NOT DELETING, and the difference is the point of having both.
Attribution that was true last year does not stop having been true because the
vocabulary moved on — so retiring never touches an attachment. Deleting does, and
`deletion_blockers` is what stands in front of it.
"""

from monarch import fiscal, kpis as palette
from monarch.db import monarch_conn


def all_kpis(include_retired=True):
    """Every KPI in display order, retired ones last.

    Retired last rather than interleaved: a picker never shows them and an admin
    list reads better with the live vocabulary at the top.
    """
    clause = "" if include_retired else "WHERE retired_at IS NULL"
    with monarch_conn() as conn:
        rows = conn.execute(
            f"""SELECT * FROM monarch_kpis {clause}
                ORDER BY (retired_at IS NOT NULL), sort_order, label"""
        ).fetchall()
        return [dict(r) for r in rows]


def active():
    """What a picker may offer. Retired KPIs are deliberately absent."""
    return all_kpis(include_retired=False)


def by_slug():
    """{slug: row} for rendering chips, INCLUDING retired ones.

    Chips are looked up here rather than through active(): a work item tagged
    with a retired KPI must still render it, greyed, or the page would silently
    misreport what the item was tagged as.
    """
    return {row["slug"]: row for row in all_kpis()}


def get(slug):
    with monarch_conn() as conn:
        row = conn.execute("SELECT * FROM monarch_kpis WHERE slug = ?", (slug,)).fetchone()
        return dict(row) if row else None


def active_slugs() -> set:
    return {row["slug"] for row in active()}


def check_slugs(slugs, allow=(), team_id=None):
    """Validate a selection for ATTACHMENT, de-duplicated and in display order.

    `allow` is the set of slugs already on the item. A retired KPI — or one this
    team has switched off — cannot be NEWLY attached, but an item that already
    carries one must survive an edit to its other tags. Otherwise saving any
    change would silently strip the historical tag that both the greying and the
    opt-out's "existing tags are untouched" rule exist to preserve.

    `team_id` narrows to what that team uses. Omitted, it checks the org-wide
    active set only, which is what a READ path wants: a work item may
    legitimately carry a tag its team has since switched off.
    """
    permitted = (team_slugs(team_id) if team_id is not None else active_slugs())
    permitted = permitted | set(allow or ())
    chosen = set()
    for slug in slugs or ():
        if not slug:
            continue
        if slug not in permitted:
            raise ValueError(f"Unknown or retired KPI {slug!r}")
        chosen.add(slug)
    order = [row["slug"] for row in all_kpis()]
    return [s for s in order if s in chosen]


# ── Per-team availability ─────────────────────────────────────────────────────
# A NARROWER LAYER, not a second list. A team decides which of the existing KPIs
# it uses; it cannot add one or retire one for anybody else. Stored as OPT-OUTS,
# so a team with no rows sees everything and a newly added KPI reaches every team
# without anyone switching it on once per team. See migration 0007.


def disabled_for_team(team_id) -> set:
    """Slugs this team has switched off. Empty for a team that never touched it."""
    if team_id is None:
        return set()
    with monarch_conn() as conn:
        rows = conn.execute(
            "SELECT kpi_slug FROM monarch_team_kpi_optouts WHERE team_id = ?",
            (team_id,),
        ).fetchall()
        return {r["kpi_slug"] for r in rows}


def for_team(team_id):
    """What this team's pickers offer: active globally, minus its own opt-outs.

    A GLOBAL RETIREMENT STILL WINS — this only ever narrows. The two answer
    different questions: retired means withdrawn from use everywhere, disabled
    here means not how this team works.

    team_id None (an administrator with no team) gets the full active set rather
    than nothing: they are not a team, so there is no team to narrow to.
    """
    if team_id is None:
        return active()
    off = disabled_for_team(team_id)
    return [kpi for kpi in active() if kpi["slug"] not in off]


def team_slugs(team_id) -> set:
    return {kpi["slug"] for kpi in for_team(team_id)}


def set_team_enabled(team_id, slug, enabled, disabled_by=None):
    """Switch one KPI on or off for one team. True if anything changed.

    Enabling DELETES the opt-out rather than writing an "enabled" row, because
    absence is what enabled means here — see the migration.
    """
    if get(slug) is None:
        raise ValueError(f"Unknown KPI {slug!r}")
    with monarch_conn() as conn:
        if enabled:
            cur = conn.execute(
                "DELETE FROM monarch_team_kpi_optouts WHERE team_id = ? AND kpi_slug = ?",
                (team_id, slug),
            )
        else:
            cur = conn.execute(
                """INSERT INTO monarch_team_kpi_optouts (team_id, kpi_slug, disabled_by)
                   VALUES (?,?,?)
                   ON CONFLICT (team_id, kpi_slug) DO NOTHING""",
                (team_id, slug, disabled_by),
            )
        return cur.rowcount > 0


def set_team_selection(team_id, enabled_slugs, actor_id=None):
    """Make this team's enabled set exactly `enabled_slugs`. Returns (on, off).

    The toggle page submits the whole selection, so anything absent was switched
    off. Only ACTIVE KPIs are considered: a globally retired one is off for
    everybody and is not this page's to turn back on.
    """
    wanted = {s for s in (enabled_slugs or ()) if s}
    all_active = {kpi["slug"] for kpi in active()}
    unknown = wanted - all_active
    if unknown:
        raise ValueError(f"Unknown or retired KPI(s): {sorted(unknown)}")

    turned_on, turned_off = [], []
    currently_off = disabled_for_team(team_id)
    for slug in sorted(all_active):
        should_be_on = slug in wanted
        is_on = slug not in currently_off
        if should_be_on and not is_on:
            set_team_enabled(team_id, slug, True)
            turned_on.append(slug)
        elif not should_be_on and is_on:
            set_team_enabled(team_id, slug, False, disabled_by=actor_id)
            turned_off.append(slug)
    return turned_on, turned_off


# ── Editing the vocabulary ────────────────────────────────────────────────────


def create(label, tone, created_by=None):
    """Add a KPI. Returns its slug.

    The slug is DERIVED from the label rather than supplied, so the two cannot
    disagree — see monarch.kpis.slugify. A collision means the KPI already
    exists, including when it exists RETIRED, which is deliberate: the answer to
    "we want Innovation back" is to restore it, not to create a second row that
    the old attachments do not point at.
    """
    label = palette.check_label(label)
    tone = palette.check_tone(tone)
    slug = palette.slugify(label)

    existing = get(slug)
    if existing:
        raise ValueError(
            f"{label!r} already exists"
            + (" but is retired — restore it instead." if existing.get("retired_at") else ".")
        )

    with monarch_conn() as conn:
        row = conn.execute(
            """INSERT INTO monarch_kpis (slug, label, tone, sort_order, created_by)
               VALUES (?, ?, ?,
                       COALESCE((SELECT MAX(sort_order) FROM monarch_kpis), 0) + 1,
                       ?)
               RETURNING slug""",
            (slug, label, tone, created_by),
        ).fetchone()
        return row["slug"]


def retire(slug, retired_by=None):
    """Soft-delete. Attachments are untouched and keep rendering, greyed."""
    with monarch_conn() as conn:
        cur = conn.execute(
            """UPDATE monarch_kpis SET retired_at = NOW(), retired_by = ?
               WHERE slug = ? AND retired_at IS NULL""",
            (retired_by, slug),
        )
        return cur.rowcount > 0


def restore(slug):
    with monarch_conn() as conn:
        cur = conn.execute(
            """UPDATE monarch_kpis SET retired_at = NULL, retired_by = NULL
               WHERE slug = ? AND retired_at IS NOT NULL""",
            (slug,),
        )
        return cur.rowcount > 0


def usage(slug):
    """What still carries this KPI: {items, fiscal_years, current_year_items}.

    `fiscal_years` comes from the HOURS logged against the tagged items, because
    a work item has no fiscal year of its own — KPIs attribute effort, so effort
    is what dates them. An item with no hours belongs to no year.
    """
    current = fiscal.current_period()["fiscal_year"]
    with monarch_conn() as conn:
        items = conn.execute(
            """SELECT count(*) AS n FROM monarch_work_item_kpis k
               JOIN monarch_projects p ON p.id = k.project_id
               WHERE k.kpi_slug = ? AND p.deleted_at IS NULL""",
            (slug,),
        ).fetchone()["n"]
        years = conn.execute(
            """SELECT DISTINCT h.fiscal_year AS fy
               FROM monarch_work_item_kpis k
               JOIN monarch_hours h ON h.project_id = k.project_id
               JOIN monarch_projects p ON p.id = k.project_id
               WHERE k.kpi_slug = ? AND p.deleted_at IS NULL
               ORDER BY h.fiscal_year DESC""",
            (slug,),
        ).fetchall()
        current_items = conn.execute(
            """SELECT count(DISTINCT k.project_id) AS n
               FROM monarch_work_item_kpis k
               JOIN monarch_hours h ON h.project_id = k.project_id
               JOIN monarch_projects p ON p.id = k.project_id
               WHERE k.kpi_slug = ? AND p.deleted_at IS NULL AND h.fiscal_year = ?""",
            (slug, current),
        ).fetchone()["n"]
    return {
        "items": items,
        "fiscal_years": [r["fy"] for r in years],
        "current_year_items": current_items,
        "current_fiscal_year": current,
    }


def deletion_blockers(slug):
    """Why this KPI may not be permanently deleted, or [] if it may.

    THE RULE: refuse while any tagged work item has hours in the CURRENT fiscal
    year. Older years are allowed to go, with the operator confirming — the
    reasoning being that this year's numbers are still being reported on and
    must not change under anyone, while a closed year's attribution is a
    judgement call somebody is entitled to make deliberately.

    A KPI that must be RETIRED FIRST is also blocked: deleting outright would
    skip the reversible step, and there is no reason to reach for the
    irreversible one first.
    """
    row = get(slug)
    if not row:
        return ["No such KPI."]
    blockers = []
    if not row.get("retired_at"):
        blockers.append("Retire it first. Permanent deletion is only for a KPI "
                        "already withdrawn from use.")
    stats = usage(slug)
    if stats["current_year_items"]:
        blockers.append(
            f"{stats['current_year_items']} work item(s) carry it with hours logged "
            f"in {stats['current_fiscal_year']}, the current fiscal year. This "
            f"year's attribution must not change underneath whoever is reporting "
            f"on it."
        )
    return blockers


def delete(slug):
    """Permanently remove a KPI, and every attachment with it by cascade.

    DOES NOT CHECK deletion_blockers ITSELF. The caller checks, because the
    caller is also the thing that has to obtain confirmation and write the audit
    row — and a function that silently refused would be indistinguishable from
    one that silently succeeded. See monarch.routers.admin.
    """
    with monarch_conn() as conn:
        cur = conn.execute("DELETE FROM monarch_kpis WHERE slug = ?", (slug,))
        return cur.rowcount > 0
