"""
monarch.csrf — the token guarding every write path.

Monarch is a write application: assignment, hours and update notes are all
POSTs, which is a larger exposed surface than Metrics has. The session cookie is
SameSite=Lax, which already blocks cross-site POST in current browsers — this is
the second lock, not the only one.

The token is derived from the session token rather than stored, so there is no
per-form server state to expire and nothing extra to clean up. It changes when
the session does, which is exactly the lifetime it should have.
"""

import hashlib
import hmac
import os

from monarch import session

FIELD_NAME = "csrf_token"
_HEADER = "x-csrf-token"


def _secret() -> bytes:
    """A process secret. Falls back to a random value when unset.

    An unset secret in production means every token is invalidated on restart —
    users see one rejected form and the next attempt works. That is a visible
    annoyance, which is the right failure direction: the alternative default is a
    hardcoded constant, and a hardcoded CSRF secret is no CSRF protection at all.
    """
    value = os.environ.get("MONARCH_SECRET_KEY", "")
    if not value:
        value = _secret.__dict__.setdefault("_ephemeral", os.urandom(32).hex())
    return value.encode("utf-8")


def token_for(request) -> str:
    """Derived from the CURRENT session, whichever store holds it.

    Via session.current_token rather than by reading a cookie name directly.
    Reading session.COOKIE_NAME here was a real hole: a simulated session does
    not set that cookie, so every simulated user — and every anonymous visitor —
    received HMAC(secret, "") — one constant token shared by all of them, which
    validated perfectly and protected nothing.
    """
    session_token = session.current_token(request)
    return hmac.new(_secret(), session_token.encode("utf-8"), hashlib.sha256).hexdigest()


def valid(request, submitted: str) -> bool:
    if not submitted:
        return False
    return hmac.compare_digest(token_for(request), submitted)


async def validate_request(request) -> bool:
    """Check the token on a form POST or an HTMX request.

    Reads the form only for form-encoded bodies; an HTMX request may carry the
    token in a header instead, which is how a hx-post with no <form> passes.
    """
    header = request.headers.get(_HEADER)
    if header and valid(request, header):
        return True
    content_type = request.headers.get("content-type", "")
    if "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
        form = await request.form()
        return valid(request, form.get(FIELD_NAME, ""))
    return False
