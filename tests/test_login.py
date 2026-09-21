"""Sign-in behaviour.

Monarch has its own login page authenticating against the SAME users table and
minting a row in the SAME sessions table as Kaiso Metrics. These tests fake the
identity queries, so they need no database.

The behaviours worth locking down are the ones that are easy to regress into an
information leak or a lockout.
"""

import bcrypt
import pytest
from fastapi.testclient import TestClient

from monarch import passwords
from monarch.main import app
from monarch.queries import identity


def _hash(pw):
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


@pytest.fixture
def client():
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def fake_user(monkeypatch):
    """Install one account, and stub session writes so no database is touched."""
    def install(**overrides):
        user = {
            "id": 7, "username": "aramkissoon", "full_name": "Anika Ramkissoon",
            "email": "a@igovtt.tt", "role": "member", "team_id": 3,
            "is_active": True, "password_hash": _hash("correct-horse"),
            "must_change_password": False,
            "team_name": "Solutions Architect Office", "team_abbr": "SAO",
        }
        user.update(overrides)
        monkeypatch.setattr(identity, "get_user_by_username",
                            lambda username: user if username.lower() == user["username"] else None)
        monkeypatch.setattr(identity, "create_session", lambda *a, **k: None)
        return user
    return install


def test_login_page_renders(client):
    r = client.get("/login")
    assert r.status_code == 200
    assert "Username" in r.text and "Password" in r.text


def test_correct_credentials_start_a_session_and_land_on_the_role_view(client, fake_user):
    fake_user()
    r = client.post("/login", data={"username": "aramkissoon", "password": "correct-horse"})
    assert r.status_code == 303
    # A member lands on their own work, not the Team Lead queue.
    assert r.headers["location"] == "/workspace"
    assert "kaiso_session" in r.headers.get("set-cookie", "")


def test_username_is_case_insensitive(client, fake_user):
    fake_user()
    r = client.post("/login", data={"username": "ARamkissoon", "password": "correct-horse"})
    assert r.status_code == 303


def test_wrong_password_is_refused(client, fake_user):
    fake_user()
    r = client.post("/login", data={"username": "aramkissoon", "password": "nope"})
    assert r.status_code == 401
    assert "kaiso_session" not in r.headers.get("set-cookie", "")


def test_unknown_user_and_wrong_password_give_the_same_message(client, fake_user):
    """The form must not be usable to discover which accounts exist."""
    fake_user()
    wrong = client.post("/login", data={"username": "aramkissoon", "password": "nope"})
    unknown = client.post("/login", data={"username": "nobody", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert "Incorrect username or password" in wrong.text
    assert "Incorrect username or password" in unknown.text


def test_deactivated_account_is_told_why(client, fake_user):
    """Reachable only by someone who already supplied the correct password, so it
    is not an account oracle - and an audit log has to be able to tell a disabled
    account from a bad credential."""
    fake_user(is_active=False)
    r = client.post("/login", data={"username": "aramkissoon", "password": "correct-horse"})
    assert r.status_code == 403
    assert "not active" in r.text


def test_sso_only_account_is_pointed_at_microsoft(client, fake_user):
    fake_user(password_hash=passwords.UNUSABLE_PASSWORD_HASH)
    r = client.post("/login", data={"username": "aramkissoon", "password": "anything"})
    assert r.status_code == 401
    assert "Microsoft" in r.text


def test_must_change_password_does_not_sign_in_here(client, fake_user):
    """Monarch cannot change a password - Metrics owns the users table."""
    fake_user(must_change_password=True)
    r = client.post("/login", data={"username": "aramkissoon", "password": "correct-horse"})
    assert r.status_code in (303, 403)
    assert "kaiso_session" not in r.headers.get("set-cookie", "")


def test_database_failure_reports_unavailable_not_bad_credentials(client, monkeypatch):
    """A dead accounts database must not present as "wrong password" - that sends
    everyone to reset a password that was never the problem."""
    def boom(username):
        raise RuntimeError("connection refused")
    monkeypatch.setattr(identity, "get_user_by_username", boom)
    r = client.post("/login", data={"username": "x", "password": "y"})
    assert r.status_code == 503
    assert "unavailable" in r.text.lower()


def test_empty_submission_is_refused(client, fake_user):
    fake_user()
    r = client.post("/login", data={"username": "", "password": ""})
    assert r.status_code == 401


# ── Password verification ────────────────────────────────────────────────────

def test_verify_matches_metrics_bcrypt_scheme():
    assert passwords.verify("correct-horse", _hash("correct-horse"))
    assert not passwords.verify("wrong", _hash("correct-horse"))


def test_verify_fails_closed_on_the_sso_sentinel():
    """It is not a valid bcrypt hash, so checkpw raises - and must return False
    rather than propagate."""
    assert not passwords.verify("anything", passwords.UNUSABLE_PASSWORD_HASH)
    assert passwords.is_sso_only(passwords.UNUSABLE_PASSWORD_HASH)


def test_verify_fails_closed_on_junk():
    for junk in ("", None, "not-a-hash", "$2b$xx$broken"):
        assert not passwords.verify("anything", junk)


def test_monarch_cannot_set_passwords():
    """There must be no hash_password in Monarch. Metrics owns the users table and
    Monarch's role is SELECT-only on it; a second place that can change a password
    is a second place to get it wrong."""
    assert not hasattr(passwords, "hash_password")
