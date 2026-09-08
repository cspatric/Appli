"""Who is calling, and whether they may.

The session is a signed cookie holding four strings -- owner key, email, name,
issuer -- and no tokens. Nothing here needs to call the provider again on behalf
of the person, so keeping an access token would be storing a credential for no
reason; the ID token is verified once, at the callback, and discarded.

Flask's own session is enough for that, and it is HttpOnly by default. What the
application adds is ``SESSION_COOKIE_SECURE`` and ``SameSite=Lax``: Lax rather
than Strict because the sign-in returns from a cross-site redirect, and Strict
would drop the cookie exactly then.

``login_required`` is a no-op when no provider is configured. That is what lets
this run on a laptop with no OAuth client at all, and close up the moment one is
configured -- rather than being a switch somebody has to remember to flip.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from flask import current_app, jsonify, redirect, request, session, url_for

from ...application.billing import LOCAL_OWNER
from ...application.container import Services
from .hardening import SESSION_KEY, csrf_token


def services() -> Services:
    return current_app.extensions['resume_services']


def current_identity() -> dict[str, str] | None:
    """The signed-in person, or ``None``."""
    stored = session.get(SESSION_KEY)

    return stored if isinstance(stored, dict) else None


def current_owner() -> str | None:
    """The key resumes and credits are filed under, or ``None`` when neither is scoped.

    ``None`` is what tells the repository not to scope: with authentication
    disabled there is one user and nothing to separate.

    Metering is the exception. A balance has to belong to somebody, so an
    instance that counts credits without signing anybody in files everything
    under ``LOCAL_OWNER`` -- one owner for the resume rows and the ledger both,
    because a charge filed under a different key than the resume is a charge
    nothing can refund.
    """
    pieces = services()

    if not pieces.sign_in.is_enabled:
        return LOCAL_OWNER if pieces.billing.is_enabled else None

    identity = current_identity()

    return identity['owner'] if identity else None


def sign_in_identity(identity: dict[str, str]) -> None:
    """Open a session, on a clean slate.

    ``clear()`` before writing is what prevents session fixation: whatever was in
    the cookie before signing in -- including a CSRF token an attacker may have
    planted -- does not survive into the authenticated session. A fresh CSRF
    token is minted immediately afterwards, because the session that clear() wiped
    was carrying the old one, and a session with no token can make no state-changing
    request until a page happens to render.
    """
    session.clear()
    session[SESSION_KEY] = identity
    session.permanent = True
    csrf_token()


def sign_out() -> None:
    session.clear()


def login_required(view: Callable) -> Callable:
    """Close a route behind the session, when there is one to be behind.

    An API path answers 401 with a body a client can read; a page redirects to
    the sign-in screen, remembering where the person was going.
    """
    @wraps(view)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        if not services().sign_in.is_enabled or current_identity() is not None:
            return view(*args, **kwargs)

        if request.path.startswith('/api/'):
            return jsonify({'error': 'Sign in to use this.'}), 401

        return redirect(url_for('auth.sign_in_page', next=request.full_path))

    return guarded
