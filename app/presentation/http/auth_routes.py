"""The sign-in surface.

Four routes and a page. They are thin, like the rest of this layer: the
mechanics live in the OIDC adapter and the policy in the ``SignIn`` use case,
so what is left here is turning a result into a redirect or a JSON body.

The callback never renders anything itself. It sets the session and redirects,
which keeps the authorization code out of the browser's address bar for longer
than the moment it needs to be there -- a URL with a code in it lands in history,
in bookmarks and in referrer headers.
"""

from __future__ import annotations

from typing import Any

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from ...domain.errors import AccessDenied, AuthenticationFailed
from .hardening import csrf_token
from .openapi import document
from .schemas import AuthProviderList, ErrorResponse, SessionResponse, SignInProviderModel
from .security import current_identity, services, sign_in_identity, sign_out

blueprint = Blueprint('auth', __name__)

TAG = 'authentication'

#: Only a path within this application is accepted as a landing spot. Taking an
#: arbitrary URL here would make the sign-in an open redirect: a link that goes
#: through a real login and comes out on somebody else's page.
SAFE_PREFIX = '/'

#: Characters that make a leading slash stop meaning "a path here".
#:
#: A backslash is the one that matters, and checking for `//` alone does not
#: catch it. The URL standard says a special scheme treats `\` exactly as `/`,
#: so Chrome and Firefox resolve `/\evil.com` into `http://evil.com` -- a path
#: by this function's old reading, another origin by the browser's. Control
#: characters are here for the same reason from the other direction: browsers
#: strip tab, CR and LF from a URL before parsing it, which turns `/<tab>/x`
#: back into `//x` after any check has already passed.
UNSAFE_IN_PATH = frozenset('\\') | {chr(code) for code in range(0x21)} | {chr(0x7f)}


def _safe_target(raw: str | None) -> str:
    candidate = (raw or '/').strip()

    if not candidate.startswith(SAFE_PREFIX) or candidate.startswith('//'):
        return '/'

    if UNSAFE_IN_PATH.intersection(candidate):
        return '/'

    return candidate


@blueprint.get('/auth/sign-in')
def sign_in_page() -> Any:
    """The screen with the provider buttons."""
    pieces = services()

    if not pieces.sign_in.is_enabled or current_identity() is not None:
        return redirect(_safe_target(request.args.get('next')))

    return render_template(
        'sign_in.html',
        csrf_token=csrf_token(),
        providers=[
            {'name': name, 'label': provider.label}
            for name, provider in sorted(pieces.sign_in.providers.items())
        ],
        next=_safe_target(request.args.get('next')),
        error=request.args.get('error'),
    )


@blueprint.get('/auth/login/<provider>')
def login(provider: str) -> Any:
    """Start the flow: remember the attempt, send the browser to the provider.

    Rate limited per IP: each call writes a row and, on the way back, makes this
    server talk to the provider. Without a ceiling, an open endpoint that does
    both is a free amplifier.
    """
    if not services().login_rate_limiter.allow(f'login:{request.remote_addr or "unknown"}'):
        return redirect(url_for('auth.sign_in_page', error='Too many sign-in attempts. Wait a few minutes.'))

    try:
        target = services().sign_in.start(provider, _safe_target(request.args.get('next')))
    except AuthenticationFailed as error:
        return redirect(url_for('auth.sign_in_page', error=str(error)))

    return redirect(target)


@blueprint.get('/auth/callback/<provider>')
def callback(provider: str) -> Any:
    """Finish the flow: verify, open the session, and get out of the URL bar."""
    if request.args.get('error'):
        # The person declined consent, or the provider refused. Either way this
        # is not a failure to report as broken.
        return redirect(url_for('auth.sign_in_page', error='The sign-in was cancelled.'))

    try:
        identity, target = services().sign_in.complete(
            provider,
            code=request.args.get('code', ''),
            state=request.args.get('state', ''),
        )
    except (AuthenticationFailed, AccessDenied) as error:
        return redirect(url_for('auth.sign_in_page', error=str(error)))

    sign_in_identity(identity.as_session())

    # First sign-in gets the welcome credits. Doing it here rather than at
    # sign-up because there is no sign-up: an account exists the first time
    # somebody arrives with an identity.
    services().billing.welcome(identity.owner_key)

    return redirect(_safe_target(target))


@blueprint.post('/auth/logout')
@document(
    summary='End the session',
    description='Clears the session cookie. Answers 200 whether or not anyone was signed in.',
    tags=[TAG],
    responses={200: SessionResponse},
)
def logout() -> Any:
    sign_out()

    return jsonify(SessionResponse(authenticated=False).model_dump())


@blueprint.get('/auth/session')
@document(
    summary='Who is signed in',
    description="""
    Reports the current session. `authenticated` is false both when nobody has
    signed in and when authentication is switched off entirely — `enabled` is
    what tells those two apart.
    """,
    tags=[TAG],
    responses={200: SessionResponse},
)
def session_state() -> Any:
    pieces = services()
    identity = current_identity()

    return jsonify(SessionResponse(
        enabled=pieces.sign_in.is_enabled,
        authenticated=identity is not None,
        email=identity['email'] if identity else None,
        name=identity['name'] if identity else None,
    ).model_dump())


@blueprint.get('/auth/providers')
@document(
    summary='Which sign-in options exist here',
    description="""
    Only configured providers are listed. A button that posts to an endpoint
    which cannot work is worse than no button, so the page draws this list rather
    than assuming Google is there.
    """,
    tags=[TAG],
    responses={200: AuthProviderList},
)
def providers() -> Any:
    pieces = services()

    return jsonify(AuthProviderList(
        enabled=pieces.sign_in.is_enabled,
        providers=[
            SignInProviderModel(name=name, label=provider.label, login_url=f'/auth/login/{name}')
            for name, provider in sorted(pieces.sign_in.providers.items())
        ],
    ).model_dump())


__all__ = ['blueprint', 'ErrorResponse']
