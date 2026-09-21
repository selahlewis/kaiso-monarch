"""
monarch.session — persistent login, shared with Kaiso Metrics.

THE SAME SESSIONS. Monarch does not mint its own kind of session: it reads and
writes the same `sessions` table in the Metrics database, with the same cookie
name, the same opaque token and the same sliding window. A user who signed in to
Metrics is signed in to Monarch, and signing out of either ends both. That is the
whole of "one login covers both apps" — there is no federation, no token
exchange and nothing to keep in step.

Four parts, unchanged from Metrics:

    * an opaque secrets.token_urlsafe(32) — no identity in the cookie
    * the server-side `sessions` row as the sole authority
    * a 30-minute sliding idle window
    * an is_active re-check on every restore, which revokes a deactivated
      account's live cookie

COOKIE_NAME, the timestamp format and IDLE_TIMEOUT_MINUTES must match Metrics
exactly. They are duplicated here rather than imported because the two apps are
separate deployments, and a drift in any of the three presents as "logged out at
random" with nothing in either log pointing at the cause.

THE SIMULATED STORE IS TEMPORARY. When MONARCH_SIM_USERS is set, current_user
also restores sessions from monarch.sim, which keeps its own table and its own
cookie because a simulated account cannot have a row in the shared one - that
table's user_id is a foreign key into the real `users`. With the flag unset none
of that code runs. It is marked here, and at each of the three places below, so
that removing it is a search for "sim" rather than an archaeology exercise. See
monarch/sim.py for the removal steps.
"""

import os
import secrets
from datetime import datetime, timedelta, timezone

from monarch import sim
from monarch.queries import identity

COOKIE_NAME = "kaiso_session"
IDLE_TIMEOUT_MINUTES = 30
COOKIE_LIFETIME_SECONDS = 86400

METHOD_COOKIE = "kaiso_auth"
METHOD_SSO = "sso"
METHOD_PASSWORD = "password"

# Only slide the expiry when it is worth a write — the last third of the window
# slides just as reliably for at most one UPDATE per 5 minutes per session.
REFRESH_WHEN_REMAINING_UNDER_MINUTES = 25


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    """ISO-8601 with microseconds. The SHAPE MATTERS: get_active_session compares
    expires_at lexicographically, so a different format reads as expired — or,
    worse, as live long after it should be."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")


def _new_expiry():
    return _iso(_now() + timedelta(minutes=IDLE_TIMEOUT_MINUTES))


def _cookie_domain():
    """The Domain attribute for the shared session cookie, or None for host-only.

    THIS DECIDES WHETHER ONE SIGN-IN ACTUALLY COVERS BOTH APPS.

    A cookie set with no Domain is HOST-ONLY. So if Metrics is served at
    metrics.example.tt and Monarch at monarch.example.tt, the browser will not
    send Metrics' session cookie to Monarch, and a user who signed in to Metrics
    arrives at Monarch unauthenticated - which is a redirect loop between the
    two, not a visible error.

    Two hostings avoid it:

      * one hostname, two paths - the cookie is shared with no setting at all,
        but both apps must then be aware of a base path
      * two subdomains + KAISO_COOKIE_DOMAIN=.example.tt on BOTH apps

    Metrics does not read this variable yet; setting it here alone is not
    enough. See the deployment notes in the README.
    """
    domain = os.environ.get("KAISO_COOKIE_DOMAIN", "").strip()
    return domain or None


def start(request, response, user: dict, method: str = METHOD_PASSWORD) -> str:
    token = secrets.token_urlsafe(32)
    identity.create_session(token, user["id"], _iso(_now()), _new_expiry())
    # TEMPORARY (simulated users): signing in for real ends any simulated
    # session. Not symmetric with start_simulated, which leaves the shared cookie
    # alone — see there. Real sign-in is the authoritative one, so it wins.
    _clear_simulated(request, response)
    secure = _secure_cookies(request)
    domain = _cookie_domain()
    for name, value in ((COOKIE_NAME, token), (METHOD_COOKIE, method)):
        response.set_cookie(
            name, value,
            max_age=COOKIE_LIFETIME_SECONDS,
            httponly=True,
            samesite="lax",
            secure=secure,
            path="/",
            domain=domain,
        )
    return token


def current_token(request) -> str:
    """The token identifying this request's session, whichever store holds it.

    SAME PRECEDENCE AS current_user, and that is load-bearing rather than tidy:
    monarch.csrf derives its token from this one, so if the two disagreed the
    CSRF token would be minted for a different session than the request was
    authenticated as. Returns "" when there is no session.
    """
    # TEMPORARY (simulated users), and it must stay in step with current_user.
    if sim.enabled():
        simulated = request.cookies.get(sim.COOKIE_NAME, "")
        if simulated:
            return simulated
    return request.cookies.get(COOKIE_NAME, "")


def login_method(request) -> str:
    return (METHOD_SSO if request.cookies.get(METHOD_COOKIE) == METHOD_SSO
            else METHOD_PASSWORD)


def end(request, response) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            identity.delete_session(token)
        except Exception:
            pass
    # TEMPORARY (simulated users). Unconditional, not gated on sim.enabled():
    # turning the flag off with a simulated cookie still in a browser must not
    # leave a sign-out that silently does nothing.
    _clear_simulated(request, response)
    # The domain must match how the cookie was SET, or the browser keeps it and
    # sign-out silently does nothing.
    domain = _cookie_domain()
    response.delete_cookie(COOKIE_NAME, path="/", domain=domain)
    response.delete_cookie(METHOD_COOKIE, path="/", domain=domain)


def current_user(request):
    """The signed-in user, or None. Slides the idle window when it runs down."""
    # TEMPORARY (simulated users). Checked first so that signing in as a
    # simulated account takes effect even if a stale real cookie is still around;
    # start() clears the other one either way, so in practice only one exists.
    if sim.enabled():
        simulated = _simulated_user(request)
        if simulated:
            return simulated

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None

    now = _now()
    row = identity.get_active_session(token, _iso(now))
    if not row:
        # Expired or revoked. The cookie is left alone: it cannot grant access
        # without a live server-side row, and clearing it here would mean a
        # Set-Cookie on every anonymous request.
        return None

    user = identity.get_user(row["user_id"])
    if not user:
        return None
    if not user.get("is_active"):
        identity.delete_user_sessions(user["id"])
        return None

    _maybe_refresh(token, row, now)
    return user


def _maybe_refresh(token, row, now, refresh=None) -> None:
    """Slide the idle window if it has run down far enough.

    `refresh` is a parameter only so the simulated store can reuse this one
    implementation of the window rather than growing a second one that drifts.
    It defaults to the real session table.
    """
    refresh = refresh or identity.refresh_session
    try:
        expires = datetime.strptime(row["expires_at"], "%Y-%m-%dT%H:%M:%S.%f")
        expires = expires.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, KeyError):
        # Unparseable expiry: refresh rather than leave a session that can never
        # slide and drops the user mid-task.
        refresh(token, _new_expiry())
        return
    if (expires - now).total_seconds() / 60 < REFRESH_WHEN_REMAINING_UNDER_MINUTES:
        refresh(token, _new_expiry())


# ── Simulated sessions — TEMPORARY, removed with monarch/sim.py ──────────────
# Same token shape, same sliding window, same is_active re-check as the real
# path above. Different table and different cookie, because a simulated account
# cannot have a row in the shared `sessions` table: its user_id is a foreign key
# into kaiso.users, where these accounts do not exist.


def start_simulated(request, response, user: dict) -> str:
    """Mint a simulated session, leaving any real one alone.

    DELIBERATELY DOES NOT TOUCH THE SHARED COOKIE. Deleting it was the first
    approach and it was wrong twice over: the shared cookie is Metrics' as much
    as Monarch's, so on the two-subdomain hosting the README describes
    (KAISO_COOKIE_DOMAIN=.igovtt.tt) signing in as a simulated account would have
    silently signed the tester out of Kaiso Metrics in the same browser — and it
    deleted the cookie without revoking the row behind it, orphaning a live
    session until idle expiry.

    So both cookies may be present, and precedence decides: current_user and
    current_token both check the simulated store FIRST. A tester is a simulated
    user in Monarch while remaining themselves in Metrics, which is what testing
    wants. Signing in for real still ends the simulation — see start().
    """
    token = sim.create_session(user["id"], IDLE_TIMEOUT_MINUTES)
    response.set_cookie(
        sim.COOKIE_NAME, token,
        max_age=COOKIE_LIFETIME_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_secure_cookies(request),
        path="/",
        domain=_cookie_domain(),
    )
    return token


def _clear_simulated(request, response) -> None:
    token = request.cookies.get(sim.COOKIE_NAME)
    if token:
        try:
            sim.delete_session(token)
        except Exception:
            pass
    response.delete_cookie(sim.COOKIE_NAME, path="/", domain=_cookie_domain())


def _simulated_user(request):
    token = request.cookies.get(sim.COOKIE_NAME)
    if not token:
        return None
    now = _now()
    try:
        row = sim.get_active_session(token, _iso(now))
        if not row:
            return None
        user = sim.get_user(row["user_id"])
    except Exception:
        # The simulated tables may not exist - the flag can be set before the
        # migration has run. Fall through to the real session rather than
        # 500ing every page.
        return None
    if not user:
        return None
    if not user.get("is_active"):
        sim.delete_user_sessions(user["id"])
        return None
    _maybe_refresh(token, row, now, refresh=sim.refresh_session)
    return user


def _secure_cookies(request) -> bool:
    """Follow the scheme of the request setting the cookie.

    A Secure cookie sent over plain http:// is silently DISCARDED by the browser
    — no console error, nothing in the log. It presents as "login does nothing".
    Monarch is reached over plain HTTP by IP on the LAN today and over HTTPS
    through Nginx Proxy Manager later, and it is the same deployment, so no
    single default is right.

    Behind the proxy this reads X-Forwarded-Proto, which is why uvicorn runs with
    --proxy-headers --forwarded-allow-ips "*" — those flags are part of this
    control, not cosmetic.
    """
    override = os.environ.get("KAISO_COOKIE_SECURE", "").strip().lower()
    if override in ("1", "true", "yes", "on"):
        return True
    if override in ("0", "false", "no", "off"):
        return False
    return request.url.scheme == "https"
