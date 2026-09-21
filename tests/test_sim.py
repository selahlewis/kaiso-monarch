"""The simulated user base. TEMPORARY — delete this file with monarch/sim.py.

The thing worth testing here is not that fake accounts can sign in. It is that
they cannot be mistaken for real ones, and that switching the flag off leaves no
trace of them in any code path.
"""

import pytest

from monarch import session, sim


# ── The flag ──────────────────────────────────────────────────────────────────


def test_the_flag_is_off_by_default(monkeypatch):
    monkeypatch.delenv("MONARCH_SIM_USERS", raising=False)
    assert not sim.enabled()


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_the_flag_accepts_the_usual_spellings(monkeypatch, value):
    monkeypatch.setenv("MONARCH_SIM_USERS", value)
    assert sim.enabled()


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "maybe"])
def test_anything_else_leaves_it_off(monkeypatch, value):
    monkeypatch.setenv("MONARCH_SIM_USERS", value)
    assert not sim.enabled()


def test_with_the_flag_off_current_user_never_touches_the_simulated_store(monkeypatch):
    """The guarantee that makes this safe to leave in the tree.

    Not "it returns None" — that it is never CALLED. A simulated table read on a
    box where the flag is off is a code path nobody is testing.
    """
    monkeypatch.delenv("MONARCH_SIM_USERS", raising=False)

    def explode(*a, **k):
        raise AssertionError("the simulated store was consulted with the flag off")

    monkeypatch.setattr(sim, "get_active_session", explode)
    monkeypatch.setattr(sim, "get_user", explode)

    class Req:
        cookies = {sim.COOKIE_NAME: "whatever", session.COOKIE_NAME: ""}

    assert session.current_user(Req()) is None


# ── The id band ───────────────────────────────────────────────────────────────


def test_the_id_band_matches_the_migration():
    """Two statements of one number. If they drift, simulated rows land in the
    real id space and `purge` stops finding them."""
    import importlib.util
    import pathlib

    path = pathlib.Path(__file__).parent.parent / "alembic" / "versions" / "0003_sim_users.py"
    spec = importlib.util.spec_from_file_location("mig0003", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert mig.SIM_ID_BASE == sim.SIM_ID_BASE


def test_the_band_sits_far_above_any_real_user_id():
    """kaiso.users is a SERIAL in the hundreds. Nine figures is not a near miss."""
    assert sim.SIM_ID_BASE >= 100_000_000


def test_a_real_user_id_is_not_mistaken_for_a_simulated_one():
    """monarch_projects.created_by and friends are soft references with no foreign
    key, so an overlap would silently share rows between a fake account and a
    real person — and only surface when the fake ones were purged."""
    for real in (1, 6, 42, 284, 999_999):
        assert not sim.is_sim_user_id(real), real


def test_a_simulated_id_is_recognised():
    assert sim.is_sim_user_id(sim.SIM_ID_BASE)
    assert sim.is_sim_user_id(sim.SIM_ID_BASE + 17)


def test_a_missing_or_junk_id_is_not_simulated():
    for junk in (None, "", "abc", object()):
        assert not sim.is_sim_user_id(junk)


# ── Cookies ───────────────────────────────────────────────────────────────────


def test_the_simulated_cookie_is_not_the_shared_one():
    """A simulated token in the shared cookie would be sent to Metrics, and the
    two apps would disagree about who is signed in — the one property the shared
    session exists to guarantee."""
    assert sim.COOKIE_NAME != session.COOKIE_NAME


# ── Passwords ─────────────────────────────────────────────────────────────────


def test_hashing_lives_here_and_not_in_the_real_password_module():
    """monarch.passwords VERIFIES and never sets, because Metrics owns the real
    users table. This module writes to Monarch's own throwaway table, so
    deleting this file removes the capability entirely."""
    from monarch import passwords

    assert not hasattr(passwords, "hash_password")
    assert hasattr(sim, "hash_password")


def test_a_simulated_hash_verifies_through_the_real_verifier():
    """Same bcrypt scheme as a real account, so a simulated sign-in exercises the
    code the real one runs rather than a cheaper path."""
    from monarch import passwords

    hashed = sim.hash_password("correct horse")
    assert passwords.verify("correct horse", hashed)
    assert not passwords.verify("wrong horse", hashed)


def test_the_seed_password_is_not_a_constant_in_the_repository(monkeypatch):
    monkeypatch.setenv("MONARCH_SIM_PASSWORD", "from-the-environment")
    assert sim.default_password() == "from-the-environment"


def test_a_blank_seed_password_falls_back_rather_than_being_empty(monkeypatch):
    """An empty password would hash fine and then fail every verify(), because
    passwords.verify fails closed on a falsy password."""
    monkeypatch.setenv("MONARCH_SIM_PASSWORD", "   ")
    assert sim.default_password()


# ── Accounts ──────────────────────────────────────────────────────────────────


@pytest.mark.postgres
class TestStore:

    def test_a_simulated_account_gets_an_id_in_the_band(self, migrated_db):
        uid = sim.create_user("sim.test.one", "Sim Test One", "member", team_id=1)
        assert sim.is_sim_user_id(uid)

    def test_an_unknown_role_is_refused(self, migrated_db):
        """`delivery` on purpose: it is the name `consulting` replaced.

        A simulated account is the easiest place for the retired spelling to
        creep back in, and a role Monarch does not know renders an empty rail
        rather than an error.
        """
        with pytest.raises(ValueError, match="Unknown role"):
            sim.create_user("sim.test.bad", "Sim Bad", "delivery", team_id=1)

    def test_seeding_twice_updates_rather_than_duplicating(self, migrated_db):
        first = sim.create_user("sim.test.two", "Sim Two", "member", team_id=1)
        second = sim.create_user("sim.test.two", "Sim Two Renamed", "management", team_id=2)
        assert first == second
        assert sim.get_user(first)["role"] == "management"

    def test_usernames_are_case_insensitive(self, migrated_db):
        """The login form matches on lower(username), exactly as the real one
        does. A unique index on the raw column would let two spellings coexist
        and sign-in pick one arbitrarily."""
        uid = sim.create_user("sim.test.three", "Sim Three", "member", team_id=1)
        assert sim.get_user_by_username("SIM.TEST.THREE")["id"] == uid

    def test_a_simulated_user_is_marked_as_one(self, migrated_db):
        """base.html keys its banner off this. The flag is not gated on
        ENVIRONMENT, so the banner is the safeguard."""
        uid = sim.create_user("sim.test.four", "Sim Four", "member", team_id=1)
        assert sim.get_user(uid)["is_simulated"] is True

    def test_the_purge_takes_simulated_rows_and_leaves_real_ones(self, migrated_db, conn):
        """Identified by the BAND, not by a join — the accounts may already be
        gone, and nothing has a foreign key to them. That is the whole reason
        the band exists.

        Counted rather than listed: this table is shared with the other
        integration tests in this session, so the assertion has to be about the
        rows this test put there, not about the table being empty.
        """
        marker = "purge-test-real"
        conn.execute(
            """INSERT INTO monarch_projects (origin, created_by, team_id, name)
               VALUES (?,?,?,?)""",
            ("local", sim.SIM_ID_BASE + 5, 1, "Simulated work"),
        )
        conn.execute(
            """INSERT INTO monarch_projects (origin, created_by, team_id, name)
               VALUES (?,?,?,?)""",
            ("local", 6, 1, marker),
        )
        conn.commit()

        sim.purge_authored_rows()

        simulated = conn.execute(
            "SELECT count(*) AS n FROM monarch_projects WHERE created_by >= ?",
            (sim.SIM_ID_BASE,),
        ).fetchone()["n"]
        survived = conn.execute(
            "SELECT count(*) AS n FROM monarch_projects WHERE name = ?", (marker,)
        ).fetchone()["n"]
        assert simulated == 0, "simulated rows survived the purge"
        assert survived == 1, "the purge took a real row with it"


# ── CSRF under a simulated session ────────────────────────────────────────────
# The sharpest bug this module had, and the least visible: monarch.csrf derived
# its token from the SHARED cookie by name, which a simulated session does not
# set. Every simulated user and every anonymous visitor therefore received
# HMAC(secret, "") — one constant, which validated perfectly and protected
# nothing, on exactly the deployment where the flag is on.


def _req(cookies):
    import types

    return types.SimpleNamespace(cookies=cookies, headers={})


def test_two_simulated_sessions_do_not_share_a_csrf_token(monkeypatch):
    from monarch import csrf

    monkeypatch.setenv("MONARCH_SIM_USERS", "1")
    one = csrf.token_for(_req({sim.COOKIE_NAME: "token-for-user-a"}))
    two = csrf.token_for(_req({sim.COOKIE_NAME: "token-for-user-b"}))
    assert one != two


def test_a_simulated_session_does_not_get_the_anonymous_token(monkeypatch):
    from monarch import csrf

    monkeypatch.setenv("MONARCH_SIM_USERS", "1")
    anonymous = csrf.token_for(_req({}))
    simulated = csrf.token_for(_req({sim.COOKIE_NAME: "a-real-token"}))
    assert simulated != anonymous


def test_the_csrf_token_follows_the_same_session_current_user_would_pick(monkeypatch):
    """If the two disagreed, the token would be minted for one session while the
    request was authenticated as another."""
    from monarch import csrf

    monkeypatch.setenv("MONARCH_SIM_USERS", "1")
    both = _req({sim.COOKIE_NAME: "simulated", session.COOKIE_NAME: "real"})
    assert session.current_token(both) == "simulated"
    assert csrf.token_for(both) == csrf.token_for(_req({sim.COOKIE_NAME: "simulated"}))


def test_with_the_flag_off_the_token_comes_from_the_shared_cookie(monkeypatch):
    from monarch import csrf

    monkeypatch.delenv("MONARCH_SIM_USERS", raising=False)
    both = _req({sim.COOKIE_NAME: "simulated", session.COOKIE_NAME: "real"})
    assert session.current_token(both) == "real"
    assert csrf.token_for(both) == csrf.token_for(_req({session.COOKIE_NAME: "real"}))


# ── The shared cookie is Metrics' too ─────────────────────────────────────────


def test_signing_in_as_a_simulated_user_leaves_the_metrics_session_alone(monkeypatch):
    """start_simulated deleted the shared cookie at first, which on the README's
    two-subdomain hosting would have signed the tester out of Kaiso Metrics in
    the same browser — and orphaned the live session row behind it."""
    monkeypatch.setenv("MONARCH_SIM_USERS", "1")
    monkeypatch.setattr(sim, "create_session", lambda uid, mins: "a-simulated-token")

    deleted, set_cookies = [], []

    class Response:
        def delete_cookie(self, name, **kw):
            deleted.append(name)

        def set_cookie(self, name, value, **kw):
            set_cookies.append(name)

    class Request:
        cookies = {session.COOKIE_NAME: "a-real-token"}
        url = type("U", (), {"scheme": "http"})()

    session.start_simulated(Request(), Response(), {"id": sim.SIM_ID_BASE})
    assert session.COOKIE_NAME not in deleted, "the shared Metrics cookie was deleted"
    assert sim.COOKIE_NAME in set_cookies
