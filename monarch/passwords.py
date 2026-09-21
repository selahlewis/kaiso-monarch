"""
monarch.passwords — password verification, matching Kaiso Metrics exactly.

MONARCH VERIFIES PASSWORDS. IT NEVER SETS THEM.

There is no hash_password here and no password-change route anywhere in Monarch.
Accounts, resets and first-login password changes belong to Metrics, which owns
the `users` table; Monarch reads it through a SELECT-only grant and could not
write a new hash even if it tried. A second place that can change a password is a
second place to get it wrong.

The scheme is bcrypt, identical to Metrics' auth.py, because both apps check the
same `users.password_hash` column. If Metrics ever changes algorithm, this
changes with it or sign-in diverges between the two apps.
"""

import bcrypt

# Accounts provisioned by the CRM sync carry this instead of a real hash: they are
# SSO-only and have no local password. bcrypt.checkpw raises on it (it is not a
# valid hash), verify() catches that and returns False, so every comparison fails
# CLOSED. The leading "!" follows the Unix convention for a locked account.
#
# Defined here so the login page can tell "wrong password" from "this account has
# no local password, use Microsoft sign-in" without leaking which usernames exist.
UNUSABLE_PASSWORD_HASH = "!sso-only-no-local-password"


def verify(password: str, hash_: str) -> bool:
    """True if the password matches. Never raises.

    Fails closed on a malformed, empty or unusable hash - which is what makes the
    SSO-only sentinel above safe to store in the same column.
    """
    if not password or not hash_:
        return False
    try:
        return bcrypt.checkpw(password.encode(), hash_.encode())
    except Exception:
        return False


def is_sso_only(hash_: str) -> bool:
    """Whether this account has no local password and must use Microsoft sign-in."""
    return (hash_ or "").strip() == UNUSABLE_PASSWORD_HASH
