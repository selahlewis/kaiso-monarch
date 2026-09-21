"""
monarch.nav — the navigation registry: who sees which sections, in what order.

One table, two consumers that must not disagree: monarch.main registers every
route FROM it, with a guard derived from the same entry. A section you cannot see
is not thereby a section you cannot reach — both the rail and the guard come from
here, which is why authorization does not leak.

`handler` is a STRING key into monarch.main.HANDLERS, not a function reference,
so this module imports nothing from the web layer.

NO EMOJI. `icon` is SVG path data for a 24x24 viewBox, stroked and never filled —
just the `d` attribute, so the <svg> wrapper, its size and its stroke belong to
the stylesheet and an icon cannot bring its own colour and break the rail's
active state. Emoji were removed deliberately: they render differently per OS and
per browser, carry no accessible name, and are not something a government
deployment should be leaning on for meaning.

TEAM IS NOT ROLE. Strips are keyed on role alone. Which team's data a section
shows comes from users.team_id at query time. See monarch.auth.
"""

from dataclasses import dataclass

import monarch.auth as auth


@dataclass(frozen=True)
class Section:
    slug: str
    label: str
    subtitle: str
    handler: str
    group: str = ""
    icon: str = ""


# The sidebar's headings, in the order drawn. "" is the top block, which carries
# no heading. A tuple rather than derived from the sections, so heading ORDER is
# stated in one place.
GROUP_ORDER = ("", "Delivery", "Admin")

# ── Sections ──────────────────────────────────────────────────────────────────
# Defined once, composed into strips below, so a section in two strips is the
# same object and its label cannot drift by role.

WORKSPACE = Section(
    "workspace", "My Work", "Projects assigned to you, hours and updates",
    "workspace", "",
    "M3 7h18v13H3zM8 7V4h8v3M3 12h18",
)

QUEUE = Section(
    "queue", "To Be Assigned", "Incoming projects awaiting a resource",
    "queue", "Delivery",
    "M4 6h16M4 12h10M4 18h7M17 15l3 3 3-3M20 18V9",
)

PROJECTS = Section(
    "projects", "Projects", "Your team's delivery projects",
    "projects", "Delivery",
    "M4 5h6v6H4zM14 5h6v6h-6zM4 13h6v6H4zM14 13h6v6h-6z",
)

UPDATES = Section(
    "updates", "Updates", "Weekly notes across your team, newest first",
    "updates", "Delivery",
    "M6 3h9l3 3v15H6zM9 11h7M9 15h5M9 7h4",
)

# NOT UNDER "Delivery". Vacation is absence — the opposite of billable work — and
# filing it beside the delivery sections would say the wrong thing about what it
# is. It sits in the top block with My Work, which is where a person's own
# business lives.
VACATION = Section(
    "vacation", "Vacation", "Leave by week, and who is away next",
    "vacation", "",
    "M4 7h16v13H4zM8 3v4M16 3v4M4 12h16M9 16h2M14 16h2",
)

# Which of the org-wide KPIs this team works to. NOT the same thing as Admin
# Settings, which owns the vocabulary itself — a lead narrows, an administrator
# defines. It sits in the Admin group because it is configuration rather than
# delivery, and leads reach it without reaching anything else there.
TEAM_KPIS = Section(
    "team-kpis", "Team KPIs", "Which KPIs this team works to",
    "team_kpis", "Admin",
    "M4 7h6v6H4zM14 7h6v6h-6zM4 17h6M14 17h6M7 15v4M17 15v4",
)

ADMIN = Section(
    "admin", "Admin Settings", "Teams, service flags and the change log",
    "admin", "Admin",
    "M12 9a3 3 0 100 6 3 3 0 000-6M12 3v2M12 19v2M5 12H3M21 12h-2"
    "M6.3 6.3L4.9 4.9M19.1 19.1l-1.4-1.4M17.7 6.3l1.4-1.4M4.9 19.1l1.4-1.4",
)

# ── Strips ────────────────────────────────────────────────────────────────────
# ORDER IS LOAD-BEARING: strip[0] is the landing view. A Team Lead lands on the
# assignment queue because that is the thing only they can clear; a member lands
# on their own work.

_LEAD_STRIP = (QUEUE, PROJECTS, UPDATES, WORKSPACE, VACATION, TEAM_KPIS)
_MEMBER_STRIP = (WORKSPACE, PROJECTS, VACATION)

STRIPS = {
    "system_admin": _LEAD_STRIP + (ADMIN,),
    "management": _LEAD_STRIP,
    "member": _MEMBER_STRIP,
    # The Monarch-only role. Identical to `member` HERE - the difference is
    # entirely on the Metrics side, where this role has an empty strip and reaches
    # nothing. Consulting staff see exactly what any other team member sees; they
    # simply have no CRM access.
    #
    # Deliberately the same tuple rather than a copy, so the two cannot drift: a
    # section added for members is a section consulting staff get too, which is
    # the intent.
    "consulting": _MEMBER_STRIP,
    # Executives do not deliver work and do not appear in Monarch's assignment
    # flow at all. They get the read-only project list and nothing else, rather
    # than a blank rail, so a stray link from Metrics lands somewhere sensible.
    # Executives get Vacation like everyone else: they are outside the delivery
    # flow, but they take leave, and provisioning covers every active member of
    # an enabled team regardless of role. A row nobody can open would be worse
    # than a section they rarely use.
    "executive": (PROJECTS, UPDATES, VACATION),
}


def strip_for(user: dict) -> tuple:
    """The ordered sections this user may reach.

    An unrecognised role falls back to the EXECUTIVE strip, not to the default
    role's strip: 'member' is the schema default for a new account, while
    executive is the narrowest, so it is what an impossible value should get.
    """
    return STRIPS.get(user.get("role"), STRIPS["executive"])


def landing_slug(user: dict) -> str:
    return strip_for(user)[0].slug


def may_reach(user: dict, slug: str) -> bool:
    return any(s.slug == slug for s in strip_for(user))


def groups_for(user: dict) -> list:
    """This user's strip as [(heading, [sections])] for the rail.

    Collected by heading rather than split on consecutive runs, so a strip whose
    sections are not in group order (system_admin is the lead strip plus Admin)
    still yields one heading per group. Empty groups are dropped.
    """
    strip = strip_for(user)
    by_group = {}
    for section in strip:
        by_group.setdefault(section.group, []).append(section)
    return [(g, by_group[g]) for g in GROUP_ORDER if by_group.get(g)]


def registered_sections() -> dict:
    """Every section any strip names, deduplicated — what main.py registers."""
    return {s.slug: s for strip in STRIPS.values() for s in strip}


# ── Import-time invariants ────────────────────────────────────────────────────
# Checked here because every one of these fails SILENTLY in production: a role
# with no strip renders an empty rail, a section with no group vanishes from it,
# and a duplicate label makes one of two entries unreachable.

assert set(STRIPS) == set(auth.ROLES), (
    f"STRIPS {sorted(STRIPS)} does not match auth.ROLES {sorted(auth.ROLES)}"
)

for _role, _strip in STRIPS.items():
    _labels = [s.label for s in _strip]
    assert len(_labels) == len(set(_labels)), f"duplicate labels in {_role} strip: {_labels}"

for _slug, _section in registered_sections().items():
    assert _section.group in GROUP_ORDER, (
        f"section {_slug!r} names group {_section.group!r}, which GROUP_ORDER does not place"
    )
    assert _section.icon, f"section {_slug!r} has no icon"
