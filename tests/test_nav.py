"""The navigation registry's invariants.

These matter more than they look: every failure mode here is SILENT in
production. A role with no strip renders an empty rail, a section with no handler
puts a 404 in the sidebar, and a section reachable by a role that should not have
it is an authorization leak with nothing in any log.
"""

import monarch.auth as auth
import monarch.nav as nav


def test_every_role_has_a_strip():
    assert set(nav.STRIPS) == set(auth.ROLES)


def test_every_section_has_a_handler():
    from monarch.main import HANDLERS

    missing = set(nav.registered_sections()) - set(HANDLERS)
    assert not missing, f"sections with no handler: {sorted(missing)}"


def test_no_orphan_handlers():
    """A handler for a section no strip names registers nothing; one left behind
    for a removed section silently re-opens the old route."""
    from monarch.main import HANDLERS

    orphans = set(HANDLERS) - set(nav.registered_sections())
    assert not orphans, f"handlers with no section: {sorted(orphans)}"


def test_unknown_role_falls_back_to_narrowest_strip():
    assert nav.strip_for({"role": "not-a-real-role"}) == nav.STRIPS["executive"]


def test_admin_section_is_system_admin_only():
    assert not nav.may_reach({"role": "member"}, "admin")
    assert not nav.may_reach({"role": "management"}, "admin")
    assert nav.may_reach({"role": "system_admin"}, "admin")


def test_members_cannot_reach_the_assignment_queue():
    """Assignment is a Team Lead action; the queue must not be in a member's rail."""
    assert not nav.may_reach({"role": "member"}, "queue")
    assert nav.may_reach({"role": "management"}, "queue")


def test_landing_view_per_role():
    """strip[0] is the landing view, so its order is load-bearing."""
    assert nav.landing_slug({"role": "management"}) == "queue"
    assert nav.landing_slug({"role": "member"}) == "workspace"


def test_labels_unique_within_each_strip():
    for role, strip in nav.STRIPS.items():
        labels = [s.label for s in strip]
        assert len(labels) == len(set(labels)), role


def test_no_emoji_in_any_icon():
    """Icons are SVG path data, never glyphs."""
    for slug, section in nav.registered_sections().items():
        assert all(ord(ch) < 0x2000 for ch in section.icon), slug


def test_consulting_sees_the_same_sections_as_a_member():
    """The role differs from `member` only on the Metrics side, where it reaches
    nothing. Inside Monarch it is an ordinary team member."""
    assert nav.STRIPS["consulting"] == nav.STRIPS["member"]
    assert nav.landing_slug({"role": "consulting"}) == "workspace"


def test_consulting_cannot_reach_lead_or_admin_sections():
    for slug in ("queue", "admin"):
        assert not nav.may_reach({"role": "consulting"}, slug), slug
