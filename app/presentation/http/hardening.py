"""Hardening that belongs to the HTTP boundary, not to any one route.

Three things live here because each of them has to hold for every response, and
anything applied route by route is applied inconsistently the first time somebody
adds a route.

**CSRF**, as double submit. The session cookie is an ambient credential: the
browser attaches it to any request a third-party page can trigger. ``SameSite=Lax``
already refuses it on a cross-site POST, and that covers the common case, but it
is one flag on one browser away from being the only defence -- and it says nothing
about a hostile page on a sibling subdomain, which is same-site. So a token is
minted per session, published in a cookie JavaScript can read, and demanded back
in a header, which a cross-origin page cannot set.

The check applies **only when the session carries a signed-in identity**. That is
the precise condition: CSRF is the abuse of an ambient credential, and a session
cookie that authenticates nobody is not one. Keyed on the cookie merely existing,
a deployment with sign-in switched off would demand a token from every scripted
client while protecting nothing.

**Response headers.** ``Referrer-Policy`` is the one that matters most here and
is easiest to miss: the OIDC callback URL carries a one-time code, and without
this header a browser leaks that whole URL in the ``Referer`` of the next request.

**A stronger cookie signature.** Flask signs the session with HMAC-SHA1 by
default. SHA-1 collisions do not break HMAC, so this is precaution rather than a
fix -- but the algorithm choice is free.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any

from flask import Flask, jsonify, request, session

from ...config import Settings

CSRF_SESSION_KEY = 'csrf'
CSRF_COOKIE = 'XSRF-TOKEN'
CSRF_HEADER = 'X-CSRF-Token'

#: Where the signed-in identity lives in the session. It is defined here rather
#: than in ``security`` because the CSRF check has to read it, and ``security``
#: already imports this module -- putting it the other way round would be a cycle.
SESSION_KEY = 'identity'

UNSAFE_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})

#: The application's own pages need nothing but themselves.
#:
#: ``frame-src 'self'`` and ``frame-ancestors 'self'`` are here for one feature:
#: the page shows the generated PDF inline, in an iframe, so the resume can be
#: read without opening a second tab. Framing is still refused to everybody else,
#: which is the half of clickjacking protection that matters -- what it stops is a
#: hostile site framing this one, not this one framing its own file.
APP_CSP = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "frame-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)

#: Swagger UI and ReDoc are loaded from a CDN and both need inline script and
#: style to boot; ReDoc also builds its search index in a blob worker. A separate
#: policy for two documentation endpoints is better than loosening the policy
#: that protects every page that handles a session.
DOCS_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "font-src 'self' data: https://fonts.gstatic.com https://cdn.jsdelivr.net; "
    "connect-src 'self'; "
    "worker-src 'self' blob:; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'"
)

DOCS_ENDPOINTS = frozenset({'docs.swagger_ui', 'docs.redoc'})

#: A year, and only sent when the deployment says it is behind HTTPS. Sending it
#: from a plain-HTTP development server would pin localhost to https for a year
#: in that browser, which is a memorable afternoon.
HSTS = 'max-age=31536000; includeSubDomains'


def csrf_token() -> str:
    """The session's CSRF token, minted on first use."""
    token = session.get(CSRF_SESSION_KEY)

    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token

    return token


def install_hardening(app: Flask, settings: Settings) -> None:
    """Attach the CSRF check, the response headers and the cookie signature."""
    app.session_interface.digest_method = staticmethod(hashlib.sha256)  # type: ignore[attr-defined]

    @app.before_request
    def check_csrf() -> Any:
        if request.method not in UNSAFE_METHODS:
            return None

        # No identity in the session means no ambient credential to ride on.
        if not session.get(SESSION_KEY):
            return None

        expected = session.get(CSRF_SESSION_KEY)
        presented = request.headers.get(CSRF_HEADER, '')

        if not isinstance(expected, str) or not expected:
            return jsonify({'error': 'This session has no CSRF token. Reload the page.'}), 403

        if not secrets.compare_digest(expected, presented):
            return jsonify({'error': 'Missing or invalid CSRF token.'}), 403

        return None

    @app.after_request
    def add_headers(response: Any) -> Any:
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        # SAMEORIGIN, not DENY: DENY refuses every frame, including this
        # application showing its own PDF. Cross-origin framing stays refused,
        # which is what the header is for.
        response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        # The callback URL carries a one-time authorization code. This is what
        # keeps it out of the next request's Referer header.
        response.headers.setdefault('Referrer-Policy', 'no-referrer')
        response.headers.setdefault(
            'Content-Security-Policy',
            DOCS_CSP if request.endpoint in DOCS_ENDPOINTS else APP_CSP,
        )

        if settings.cookie_secure:
            response.headers.setdefault('Strict-Transport-Security', HSTS)

        # Published for the page's JavaScript to read and send back. Not
        # HttpOnly, deliberately: a token the page cannot read is a token it
        # cannot submit. Its secrecy is not what protects anything -- being
        # unreadable across origins is.
        if session.get(CSRF_SESSION_KEY):
            response.set_cookie(
                CSRF_COOKIE,
                session[CSRF_SESSION_KEY],
                secure=settings.cookie_secure,
                httponly=False,
                samesite='Lax',
                path='/',
            )

        return response
