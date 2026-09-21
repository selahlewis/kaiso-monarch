"""SQL dialect, service-flag validation, and CSRF derivation.

No database needed for any of these.
"""

import types

import pytest

from monarch import csrf, session
from monarch.db import _adapt_sql
from monarch.queries import proposals


# ── The ?-placeholder dialect shared with Metrics' db_compat ─────────────────
# A query moved between the two apps must not need rewriting, so adaptation has
# to behave identically - including the two cases that are easy to get wrong.

def test_placeholders_become_psycopg_style():
    assert _adapt_sql("SELECT * FROM t WHERE a=? AND b=?") == "SELECT * FROM t WHERE a=%s AND b=%s"


def test_literal_percent_is_doubled():
    assert _adapt_sql("SELECT * FROM t WHERE n LIKE 'a%'") == "SELECT * FROM t WHERE n LIKE 'a%%'"


def test_question_mark_inside_a_string_literal_is_left_alone():
    """The classic failure: a ? inside quotes is data, not a placeholder."""
    assert _adapt_sql("SELECT 'why?' AS q WHERE a=?") == "SELECT 'why?' AS q WHERE a=%s"


def test_escaped_quote_inside_literal():
    assert _adapt_sql("SELECT 'it''s ok?' WHERE a=?") == "SELECT 'it''s ok?' WHERE a=%s"


# ── Service flags ────────────────────────────────────────────────────────────
# The flag names a COLUMN, and a column name cannot be parameterised - so an
# unvalidated value would be interpolated straight into SQL.

def test_known_flags_pass():
    assert proposals._check_flag("svc_tech_advisory") == "svc_tech_advisory"
    assert proposals._check_flag("svc_business_advisory") == "svc_business_advisory"


def test_unknown_flag_is_rejected():
    with pytest.raises(ValueError):
        proposals._check_flag("svc_not_a_service")


def test_injection_attempt_is_rejected():
    with pytest.raises(ValueError):
        proposals._check_flag("1=1; DROP TABLE proposals--")


def test_every_flag_has_a_label():
    assert set(proposals.SERVICE_FLAGS) == set(proposals.SERVICE_FLAG_LABELS)


# ── CSRF ─────────────────────────────────────────────────────────────────────

def _request(token):
    cookies = {session.COOKIE_NAME: token} if token else {}
    return types.SimpleNamespace(cookies=cookies, headers={})


def test_token_is_stable_for_one_session():
    req = _request("abc")
    assert csrf.token_for(req) == csrf.token_for(req)


def test_token_differs_between_sessions():
    assert csrf.token_for(_request("abc")) != csrf.token_for(_request("xyz"))


def test_empty_submission_is_rejected():
    assert not csrf.valid(_request("abc"), "")


def test_wrong_token_is_rejected():
    assert not csrf.valid(_request("abc"), csrf.token_for(_request("xyz")))
