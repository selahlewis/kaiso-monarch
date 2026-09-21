"""Which teams' queues a user can open.

The seeded Kaiso admins carry team_id = NULL, so scoping every account to "their"
team would leave the only two accounts that exist on day one unable to see any
queue. These tests pin that down, and pin down that a non-admin never sees
another team's queue.

No database: the identity and config layers are stubbed.
"""

import pytest

from monarch.queries import identity, team_config
from monarch.routers import views

TEAMS = [
    {"id": 1, "name": "Solutions Architect Office", "abbreviation": "SAO"},
    {"id": 2, "name": "Business Transformation", "abbreviation": "BT"},
    {"id": 3, "name": "Business Development", "abbreviation": "BD"},
]


@pytest.fixture
def stub(monkeypatch):
    """SAO and BT are switched on for Monarch; BD is not."""
    monkeypatch.setattr(identity, "all_teams", lambda: TEAMS)
    monkeypatch.setattr(identity, "get_team",
                        lambda tid: next((t for t in TEAMS if t["id"] == tid), None))
    monkeypatch.setattr(team_config, "all_config", lambda: {
        1: {"team_id": 1, "service_flag": "svc_tech_advisory", "enabled": True},
        2: {"team_id": 2, "service_flag": "svc_business_advisory", "enabled": True},
        3: {"team_id": 3, "service_flag": "svc_pm", "enabled": False},
    })


def test_admin_with_no_team_still_sees_every_enabled_queue(stub):
    """The exact situation of the seeded `amber` and `michael` accounts."""
    admin = {"id": 1, "role": "system_admin", "team_id": None}
    teams = views._viewable_teams(admin)
    assert [t["abbreviation"] for t in teams] == ["SAO", "BT"]


def test_disabled_team_is_never_offered(stub):
    """BD has a flag configured but enabled=False, so it has no queue."""
    admin = {"id": 1, "role": "system_admin", "team_id": None}
    assert all(t["abbreviation"] != "BD" for t in views._viewable_teams(admin))


def test_team_lead_sees_only_their_own_team(stub):
    lead = {"id": 2, "role": "management", "team_id": 1}
    teams = views._viewable_teams(lead)
    assert [t["abbreviation"] for t in teams] == ["SAO"]


def test_team_lead_cannot_reach_another_teams_queue(stub):
    """A shared engagement means two teams hold separate delivery records against
    one proposal; the wrong team's must never open."""
    bt_lead = {"id": 3, "role": "management", "team_id": 2}
    assert [t["abbreviation"] for t in views._viewable_teams(bt_lead)] == ["BT"]


def test_teamless_non_admin_gets_nothing(stub):
    """Accounts provisioned by the CRM sync arrive with team_id NULL. That is a
    real state to surface, not access to everything."""
    assert views._viewable_teams({"id": 9, "role": "member", "team_id": None}) == []


def test_each_team_carries_its_own_service_flag(stub):
    admin = {"id": 1, "role": "system_admin", "team_id": None}
    flags = {t["abbreviation"]: t["flag"] for t in views._viewable_teams(admin)}
    assert flags == {"SAO": "svc_tech_advisory", "BT": "svc_business_advisory"}


def test_no_teams_configured_at_all(monkeypatch):
    monkeypatch.setattr(identity, "all_teams", lambda: TEAMS)
    monkeypatch.setattr(team_config, "all_config", lambda: {})
    assert views._viewable_teams({"id": 1, "role": "system_admin", "team_id": None}) == []
