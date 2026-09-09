"""Who is calling, and whether they may.

The session used to be a signed Flask cookie holding four strings. It is now a
JWT, in an HttpOnly cookie, and the difference that matters is not the format:
it is that the token names an **account row**, so every request resolves to a
``User`` that exists, and the row is what says whether the token is still good.

Three things follow, and each of them is a decision:

**The token is read on every request, and the account with it.** A JWT alone
cannot be revoked; checking it against ``users.password_version`` is what lets a
password change end the sessions minted before it. One indexed primary-key
lookup per request buys back the only thing a stateless token gives up.

**Signing in is no longer optional.** Before, ``login_required`` was a no-op
when no OAuth client was configured, because there was no other way in and a
laptop should not need one. Password accounts are a way in that needs no
provider, so there is no longer a configuration in which "closed" is
unreachable -- and a route that costs money or shows somebody's resumes is
closed, full stop.

**A bearer header is accepted too.** Browsers use the cookie, which is what
keeps the token out of reach of JavaScript. Scripts and the MCP server have no
cookie jar, and giving them a header is better than giving them a reason to put
a token somewhere a page can read it.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from flask import current_app, g, jsonify, request, session

from ...application.container import Services
from ...domain.models import User
from ...infrastructure.auth.tokens import COOKIE
from .hardening import csrf_token

#: Where the resolved account is kept for the rest of the request. Resolving it
#: costs a query, and a route that reads the identity three times should not pay
#: for it three times.
CURRENT = '_current_user'


def services() -> Services:
    return current_app.extensions['resume_services']


def presented_token() -> str:
    """The token this request carries, cookie first.

    Cookie before header on purpose: a browser that has both is a browser whose
    cookie is the one the CSRF defence covers.
    """
    from_cookie = request.cookies.get(COOKIE, '')

    if from_cookie:
        return from_cookie

    header = request.headers.get('Authorization', '')

    return header[7:].strip() if header.lower().startswith('bearer ') else ''


def current_user() -> User | None:
    """The signed-in account, or ``None``. Resolved once per request."""
    if (cached := g.get(CURRENT, False)) is not False:
        return cached

    token = presented_token()
    user = services().accounts.resolve(token) if token else None
    setattr(g, CURRENT, user)

    return user


def current_identity() -> dict[str, str] | None:
    """The signed-in person as the client sees them, or ``None``.

    Kept in the shape the templates and the frontend already expect, so the
    change from a session cookie to a token did not ripple into either.
    """
    user = current_user()

    return user.as_session() if user else None


def current_owner() -> str | None:
    """The key resumes, credits and profile rows are filed under.

    The account id -- a uuid, or ``local`` for the account this instance was
    seeded with. ``None`` only for a request that is not signed in, and every
    route that owns data is closed to those.
    """
    user = current_user()

    return user.id if user else None


def require_user() -> User:
    """The account, or raise. For routes already behind ``login_required``.

    It exists so a route does not have to write ``if user is None`` after a
    decorator has already guaranteed it is not -- and so that if somebody
    forgets the decorator, the failure is a 500 in the log rather than a route
    quietly acting on ``None``.
    """
    user = current_user()

    if user is None:
        raise RuntimeError('This route is missing @login_required.')

    return user


def open_session(token: str) -> None:
    """Start a fresh browser session for a token that was just minted.

    The Flask session is cleared even though the identity no longer lives in it:
    it still carries the CSRF token, and letting the pre-sign-in one survive is
    the session-fixation shape -- an attacker who planted a token in a visitor's
    cookie would have a valid one for the authenticated session. A new one is
    minted immediately, because a session with no CSRF token can make no
    state-changing request until a page happens to render.

    The cookie itself is set by ``attach_session`` on the response.
    """
    session.clear()
    session.permanent = True
    csrf_token()
    g._issued_token = token
    setattr(g, CURRENT, False)


def issued_token() -> str:
    return str(g.get('_issued_token', '') or '')


def sign_out() -> None:
    """End the session on this browser.

    The cookie is cleared by ``attach_session``. The token itself stays
    cryptographically valid until it expires -- that is the price of a stateless
    session, and the honest way to say it is that logging out clears the browser,
    while changing the password is what invalidates a token somebody copied.
    """
    session.clear()
    g._clear_token = True
    setattr(g, CURRENT, None)


def clearing_token() -> bool:
    return bool(g.get('_clear_token', False))


def login_required(view: Callable) -> Callable:
    """Close a route behind the session, answering 401 with a readable body.

    It used to redirect anything outside `/api/` to the sign-in page, on the
    reading that a person in a browser is better served by a screen than by
    JSON. That was true of a page and there are none: every route wearing this
    decorator is a JSON endpoint, under `/api/` or under `/auth/`, and the
    sign-in page checks the session itself rather than being guarded.

    So the prefix test was a rule with no cases on one side and one wrong answer
    on the other — `GET /auth/password` answered 302 to a client that had asked
    for JSON, and a `fetch` following it got an HTML page where an object was
    expected. If a guarded page ever appears, it should say so itself rather
    than be inferred from its URL.
    """
    @wraps(view)
    def guarded(*args: Any, **kwargs: Any) -> Any:
        if current_user() is not None:
            return view(*args, **kwargs)

        return jsonify({'error': 'Entre para usar isto.'}), 401

    return guarded


def install_session(app: Any, settings: Any) -> None:
    """Put the token on the response, or take it off.

    One place, on the way out, rather than every route that opens or ends a
    session remembering to set a cookie. ``Secure`` and ``SameSite`` are the same
    decisions the Flask session cookie was already making, for the same reasons:
    Lax rather than Strict because the Google sign-in comes back through a
    cross-site redirect and Strict would drop the cookie at exactly that moment.
    """
    @app.after_request
    def attach_session(response: Any) -> Any:
        if token := issued_token():
            response.set_cookie(
                COOKIE,
                token,
                max_age=services().accounts.token_ttl,
                httponly=True,
                secure=settings.cookie_secure,
                samesite='Lax',
                path='/',
            )
        elif clearing_token():
            response.delete_cookie(COOKIE, path='/')

        return response
