"""
monarch.routers.auth — sign in and sign out.

MONARCH HAS ITS OWN LOGIN PAGE, and it is not a second account system. It
authenticates against the SAME `users` table in the Kaiso database, using the
same bcrypt hashes, and mints a row in the SAME `sessions` table. A session
started here is honoured by Metrics and vice versa: sign in to either app and you
are signed in to both.

So there is nothing to synchronise between the apps. Users are not copied,
sessions are not federated and no token is exchanged. There is one users table
and one sessions table, read directly by both.

WHAT MONARCH DELIBERATELY DOES NOT DO:

  * set or change a password. Metrics owns the users table; Monarch's database
    role is SELECT-only on it. First-login changes and resets go to Metrics.
  * run the Entra SSO flow. SSO accounts have no local password, so they are sent
    to Metrics to sign in and return with a cookie both apps honour. Adding a
    second OIDC client here would mean a second redirect URI to register and a
    second client secret to rotate, for no gain.
"""

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import RedirectResponse

from monarch import config, nav, passwords, session, sim
from monarch.queries import identity
from monarch.rendering import render

router = APIRouter()

GENERIC_REFUSAL = "Incorrect username or password."


def _login_page(request, error=None, username="", sso_hint=False, status_code=200):
    response = render(
        request, "pages/login.html", user=None,
        error=error, username=username, sso_hint=sso_hint,
    )
    response.status_code = status_code
    return response


@router.get("/login", include_in_schema=False)
async def login_form(request: Request):
    if session.current_user(request):
        return RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    return _login_page(request)


@router.post("/login", include_in_schema=False)
async def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
):
    """Authenticate against the Kaiso users table and mint a shared session.

    NO CSRF TOKEN ON THIS FORM, deliberately. Monarch's CSRF token is derived
    from the session cookie, which by definition does not exist yet here, so every
    anonymous visitor would receive an identical token - assurance in appearance
    only. The real control against login CSRF is the SameSite=Lax cookie the
    session is minted with. Every authenticated write path IS token-guarded; see
    monarch.csrf.
    """
    username = (username or "").strip()

    # TEMPORARY (simulated users). Tried FIRST, and only when the flag is set.
    # First rather than as a fallback because the interesting failure is a
    # simulated username that happens to match a real one: falling back would
    # silently sign the tester in as the real person, which is the opposite of
    # what a simulated environment is for. With the flag unset this returns None
    # and nothing below changes. See monarch/sim.py for the removal steps.
    if sim.enabled():
        simulated = _simulated_login(request, username, password)
        if simulated is not None:
            return simulated

    try:
        user = identity.get_user_by_username(username)
    except Exception:
        return _login_page(
            request, error="Sign-in is unavailable — cannot reach the accounts database.",
            username=username, status_code=503,
        )

    # An unknown username and a wrong password get the SAME message, so the form
    # cannot be used to discover which accounts exist.
    if not user or not passwords.verify(password, user.get("password_hash") or ""):
        # One exception, and it is not an oracle: an account whose stored hash is
        # the SSO sentinel can never match any password, so telling the holder to
        # use Microsoft sign-in reveals nothing a wrong password would not.
        if user and passwords.is_sso_only(user.get("password_hash") or ""):
            return _login_page(
                request,
                error="This account signs in with Microsoft, not a password.",
                username=username, sso_hint=True, status_code=401,
            )
        return _login_page(request, error=GENERIC_REFUSAL, username=username, status_code=401)

    # Checked HERE rather than in the query, so a deactivated user typing their
    # correct password is told what is actually wrong. Reachable only by someone
    # who already supplied that password, so it is not an account oracle either.
    if not user.get("is_active"):
        return _login_page(
            request,
            error="This account is not active. An administrator must enable it.",
            username=username, status_code=403,
        )

    # Monarch cannot change a password - Metrics owns that. Send them there to
    # clear the gate; they return with a session both apps accept.
    if user.get("must_change_password"):
        if config.METRICS_URL:
            return RedirectResponse(url=f"{config.METRICS_URL}/login",
                                    status_code=status.HTTP_303_SEE_OTHER)
        return _login_page(
            request,
            error="This account must set a new password in Kaiso Metrics before signing in.",
            username=username, status_code=403,
        )

    response = RedirectResponse(url=f"/{nav.landing_slug(user)}",
                                status_code=status.HTTP_303_SEE_OTHER)
    session.start(request, response, user, method=session.METHOD_PASSWORD)
    return response


@router.post("/logout", include_in_schema=False)
async def logout(request: Request):
    """Ends the shared session, so this signs the user out of Metrics as well.

    That is the correct behaviour for one session, not a side effect to fix: the
    cookie is revoked server-side, and a sign-out that left the other app open
    would be a sign-out that did not work.
    """
    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    session.end(request, response)
    return response


# ── Simulated sign-in — TEMPORARY, removed with monarch/sim.py ───────────────


def _simulated_login(request, username, password):
    """A response if this is a simulated account, or None to carry on.

    Returns None for an unknown simulated username so the real users table is
    still consulted — that is what lets a real administrator sign in on a box
    with the flag switched on. A simulated account that EXISTS but fails its
    password is refused here rather than falling through, or the refusal message
    would depend on whether a real account shared the name.
    """
    try:
        user = sim.get_user_by_username(username)
    except Exception:
        # The simulated tables may not exist yet. Not this path's problem.
        return None
    if not user:
        return None

    if not passwords.verify(password, user.get("password_hash") or ""):
        return _login_page(request, error=GENERIC_REFUSAL, username=username, status_code=401)
    if not user.get("is_active"):
        return _login_page(
            request,
            error="This simulated account is switched off.",
            username=username, status_code=403,
        )

    full = sim.get_user(user["id"])
    response = RedirectResponse(url=f"/{nav.landing_slug(full)}",
                                status_code=status.HTTP_303_SEE_OTHER)
    session.start_simulated(request, response, full)
    return response
