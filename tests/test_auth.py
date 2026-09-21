"""Permission predicates and the role/team split."""

import monarch.auth as auth


def test_role_label_composes_team_for_display_only():
    assert auth.role_label({"role": "management", "team_abbr": "SAO"}) == "Management — SAO"
    assert auth.role_label({"role": "management"}) == "Management"


def test_team_is_not_encoded_in_the_role():
    """Roles stay a fixed set however many teams exist. Encoding the team here was
    tried in Metrics and removed; a new team must be a row, not a release."""
    assert not any(abbr in role.lower() for role in auth.ROLES for abbr in ("sao", "_bt", "prm"))


def test_hod_was_renamed_to_management():
    assert "hod" not in auth.ROLES
    assert "management" in auth.ROLES


def test_team_scoped_visibility():
    lead = {"id": 1, "role": "management", "team_id": 5}
    assert auth.can_view_project(lead, {"team_id": 5})
    assert not auth.can_view_project(lead, {"team_id": 6})


def test_admin_sees_across_teams():
    assert auth.can_view_project({"id": 9, "role": "system_admin", "team_id": 1}, {"team_id": 7})


def test_teamless_account_cannot_view_or_participate():
    """The CRM sync provisions accounts with team_id NULL. That is a real state to
    surface, not an error, but it must not read as access to everything."""
    teamless = {"id": 2, "role": "member", "team_id": None}
    assert not auth.has_team(teamless)
    assert not auth.can_view_project(teamless, {"team_id": 5})


def test_only_assignees_log_hours():
    """A Team Lead assigns work; they do not log hours on someone's behalf.
    Hours are an assertion by whoever did the work."""
    lead = {"id": 1, "role": "management", "team_id": 5}
    member = {"id": 2, "role": "member", "team_id": 5}
    assert auth.can_enter_hours(member, {"team_id": 5}, [2, 3])
    assert not auth.can_enter_hours(lead, {"team_id": 5}, [2, 3])


def test_assignment_is_a_team_lead_action():
    assert auth.can_assign_resources({"role": "management"})
    assert auth.can_assign_resources({"role": "system_admin"})
    assert not auth.can_assign_resources({"role": "member"})


# ── The Monarch-only role ────────────────────────────────────────────────────
# One account in the shared users table, one password, nothing duplicated - but
# no access to Kaiso Metrics.

def test_consulting_is_a_real_role():
    assert "consulting" in auth.ROLES
    assert auth.ROLE_LABELS["consulting"] == "Consulting"


def test_consulting_is_flagged_monarch_only():
    assert auth.is_monarch_only({"role": "consulting"})
    for other in ("member", "management", "executive", "system_admin"):
        assert not auth.is_monarch_only({"role": other}), other


def test_consulting_is_not_a_team_lead():
    """Consulting staff do the work; they do not assign it."""
    assert not auth.is_team_lead({"role": "consulting"})
    assert not auth.can_assign_resources({"role": "consulting"})
    assert not auth.can_admin({"role": "consulting"})


def test_consulting_is_team_scoped_like_any_member():
    user = {"id": 4, "role": "consulting", "team_id": 2}
    assert auth.can_view_project(user, {"team_id": 2})
    assert not auth.can_view_project(user, {"team_id": 3})


def test_consulting_can_log_hours_when_assigned():
    user = {"id": 4, "role": "consulting", "team_id": 2}
    assert auth.can_enter_hours(user, {"team_id": 2}, [4])
    assert not auth.can_enter_hours(user, {"team_id": 2}, [5])
