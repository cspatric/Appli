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

**Nothing here is encrypted a second time on the way out.** The transport is
TLS, the session token is in an `HttpOnly` cookie that no script on the page can
read, and every route decides for itself who may see a row. Encrypting a
response body in JavaScript on top of that would protect nothing: the key and
the code that uses it are both delivered to the same browser, and anybody
holding the DevTools console already holds both. What actually keeps a reader
out is that the server never sends them somebody else's data — see the owner
column on every table — not that the bytes look scrambled on the way.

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
from ...infrastructure.auth.tokens import COOKIE as SESSION_COOKIE

CSRF_SESSION_KEY = 'csrf'
CSRF_COOKIE = 'XSRF-TOKEN'
CSRF_HEADER = 'X-CSRF-Token'

#: The identity used to live in the Flask session under this key. It lives in a
#: JWT cookie now, and the name is kept only because a test still reads it while
#: the old sessions in circulation expire.
SESSION_KEY = 'identity'

UNSAFE_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})

#: The application's own pages need nothing but themselves.
#:
#: ``frame-src 'self'`` and ``frame-ancestors 'self'`` are here for one feature:
#: the page shows the generated PDF inline, in an iframe, so the resume can be
#: read without opening a second tab. Framing is still refused to everybody else,
#: which is the half of clickjacking protection that matters -- what it stops is a
#: hostile site framing this one, not this one framing its own file.
#:
#: ``worker-src 'self' blob:`` is for the PDF viewer. ``pdf.js`` runs its parser
#: in a worker, and depending on the browser it starts that worker either from
#: our own asset or from a blob it builds out of it. Without ``blob:`` the
#: second path is refused, and what a person sees is a résumé that will not
#: draw -- on their phone, silently, with the reason only in a console they do
#: not have open. A blob worker can only be built by a script that is already
#: running, and which scripts may run is what ``script-src 'self'`` decides, so
#: this widens the policy by nothing that matters.
APP_CSP = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "frame-src 'self'; "
    "worker-src 'self' blob:; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)

#: The two hosts a transparent card checkout needs, and nothing else.
#:
#: ``sdk.mercadopago.com`` serves the script that turns a card into a token,
#: and ``api.mercadopago.com`` is where that script posts the number. Both have
#: to be named or ``script-src 'self'`` blocks the whole thing -- silently, in
#: the console, at the moment somebody is trying to pay.
#:
#: ``www.mercadopago.com`` is the device-fingerprint script the SDK pulls in;
#: it is what sets ``MP_DEVICE_SESSION_ID``, which measurably raises the
#: approval rate. Nothing breaks without it, so it is listed rather than
#: relied on.
MERCADOPAGO_SCRIPT = ('https://sdk.mercadopago.com', 'https://www.mercadopago.com')
MERCADOPAGO_CONNECT = ('https://api.mercadopago.com',)


def app_csp(settings: Any) -> str:
    """The page policy, widened only for a provider this deployment actually uses.

    Built per deployment rather than written as one constant. An instance with
    no Mercado Pago keys names none of its hosts: a policy is a list of the
    places a page may fetch code from, and adding one "in case" is adding a
    place an injected script may fetch code from. There is nothing to gain by
    naming a payment provider on an instance that cannot take payments.
    """
    if not getattr(settings, 'mercadopago_public_key', ''):
        return APP_CSP

    return (
        APP_CSP
        .replace("script-src 'self'", "script-src 'self' " + ' '.join(MERCADOPAGO_SCRIPT))
        .replace("connect-src 'self'", "connect-src 'self' " + ' '.join(MERCADOPAGO_CONNECT))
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

#: Hardware and browser features this application never uses.
#:
#: An empty allowlist is a refusal, and the refusal is what matters: several of
#: these default to prompting, which means an injected script could put a
#: permission dialog in front of somebody carrying this application's name on
#: it. A resume builder has no reason to reach a camera.
PERMISSIONS = ', '.join(
    f'{feature}=()' for feature in (
        'camera', 'microphone', 'geolocation', 'payment', 'usb', 'serial',
        'midi', 'magnetometer', 'gyroscope', 'accelerometer', 'display-capture',
    )
)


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

    # Worked out once at start-up rather than per response: it is a string
    # derived from configuration that cannot change while the process runs,
    # and this header goes on every single reply.
    page_policy = app_csp(settings)

    @app.before_request
    def check_csrf() -> Any:
        if request.method not in UNSAFE_METHODS:
            return None

        # No session cookie means no ambient credential to ride on. The check
        # follows the credential: it used to look for an identity in the Flask
        # session, and when the identity moved into a JWT cookie a check keyed on
        # the old place would have quietly stopped protecting anything -- which
        # is the worst way for a defence to fail, because nothing breaks.
        if not request.cookies.get(SESSION_COOKIE):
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
            DOCS_CSP if request.endpoint in DOCS_ENDPOINTS else page_policy,
        )

        # Hardware this application has no business touching. Declared rather
        # than assumed off, because the default for most of these is "ask", and
        # an application that never asks should say so — it is also what stops
        # an injected script from being able to ask on its behalf.
        response.headers.setdefault('Permissions-Policy', PERMISSIONS)
        # A window this page opens — the provider's sign-in — gets no handle
        # back on this one. Without it, `window.opener` from a page that was
        # opened by a hostile document is a reference across origins.
        response.headers.setdefault('Cross-Origin-Opener-Policy', 'same-origin')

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
