"""The sign-in surface: two doors into the same account.

**A password**, which needs nothing configured and is what makes this
application closed by default rather than closed only when somebody remembers to
register an OAuth client.

**A provider**, which is Google here, and which resolves to the same ``users``
row when the verified address matches one that already exists. Somebody who
signed up with a password and later clicks "continue with Google" lands in their
own account, not in a second empty one.

Both end the same way: a JWT, in an HttpOnly cookie, set on the way out by
``install_session``. The routes never touch the cookie themselves -- they call
``open_session`` and let the boundary decide how a session is carried.

The callback still renders nothing. It sets the session and redirects, which
keeps the authorization code out of the address bar for longer than the moment
it has to be there: a URL with a code in it lands in history, in bookmarks and
in referrer headers.
"""

from __future__ import annotations

import logging
from typing import Any

from flask import (
    Blueprint,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from pydantic import ValidationError

from ...domain.errors import AccessDenied, AuthenticationFailed, MailNotSent
from ...domain.models import User
from .hardening import csrf_token
from .openapi import document
from .schemas import (
    Accepted,
    AuthProviderList,
    ErrorResponse,
    PasswordChangeRequest,
    PasswordForgotRequest,
    PasswordResetRequest,
    PasswordState,
    SessionResponse,
    SignInProviderModel,
    SignInRequest,
    SignUpRequest,
)
from .security import (
    current_owner,
    current_user,
    login_required,
    open_session,
    require_user,
    services,
    sign_out,
)

blueprint = Blueprint('auth', __name__)

log = logging.getLogger(__name__)

TAG = 'authentication'

#: Only a path within this application is accepted as a landing spot. Taking an
#: arbitrary URL here would make the sign-in an open redirect: a link that goes
#: through a real login and comes out on somebody else's page.
SAFE_PREFIX = '/'

#: Where a brand new account is sent. The application draws the opening
#: questions for this hash, and the section table does not know it -- so it is
#: reachable and never appears in the navigation.
#: Where a brand-new account is sent after signing in with a provider.
#:
#: A real path, like every other front-end route: they moved out of the fragment
#: when the server grew a catch-all that answers all of them with the same
#: document. `/#/onboarding` still works there, rewritten in place on arrival,
#: but nothing new should be written in that shape.
ONBOARDING_PATH = '/onboarding'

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


def _session_body(user: User | None) -> dict[str, Any]:
    """One shape for every answer about the session, signed in or not."""
    return SessionResponse(
        # Always true now. A password account needs nothing configured, so there
        # is no deployment where signing in is optional -- the field stays
        # because the client reads it and because saying so explicitly is
        # cheaper than a client guessing.
        enabled=True,
        authenticated=user is not None,
        email=user.email if user else None,
        name=user.name if user else None,
        has_password=user.has_password if user else False,
        needs_onboarding=user.needs_onboarding if user else False,
    ).model_dump()


def _validation_message(error: ValidationError) -> str:
    first = error.errors()[0]
    where = '.'.join(str(part) for part in first.get('loc', ())) or 'body'

    return f"{where}: {first.get('msg', 'valor inválido')}"


#: Where the browser keeps the referral code it arrived with.
#:
#: Written by the front end when somebody lands on `/?ref=CODE`, and read here
#: rather than only being posted in the sign-up body, because the Google flow
#: leaves this origin and comes back through a redirect: there is no JavaScript
#: on the way in to attach anything to that request. The cookie simply arrives
#: with it -- which is the entire reason it is a cookie and not `sessionStorage`.
#:
#: `SameSite=Lax` on the writing side is what makes it survive that trip, the
#: same call the session cookie makes for the same reason.
REFERRAL_COOKIE = 'ref'


def _forget_referral(response: Any) -> Any:
    """Spend the code: an account now exists, so it must not attribute a second.

    Called on both doors. The front end clears it too on the password path, and
    both are a delete on the same name and path, so whichever lands first wins
    and the other is a no-op.
    """
    response.delete_cookie(REFERRAL_COOKIE, path='/')

    return response


def _security_event(name: str, user_id: str | None = None, **fields: Any) -> None:
    """Write down something that happened to an account.

    These are the lines somebody reads after the fact -- "when did this address
    get a password", "where was this account signed into from", "was the reset
    used". They carry the account id and never the email: an id joins to every
    table, and an address is a person's name sitting in a log aggregator that
    more people can read than can read the database.
    """
    log.info(
        'auth: %s',
        name,
        extra={'event': name, 'owner': user_id, 'ip': request.remote_addr, **fields},
    )


# --- Password ----------------------------------------------------------------


@blueprint.post('/auth/register')
@document(
    summary='Create an account',
    description="""
    Registers an email and password, grants the welcome credits and opens a
    session. The address is refused if it already has an account here, or if this
    installation has an allow list and it is not on it.
    """,
    tags=[TAG],
    request=SignUpRequest,
    responses={201: SessionResponse, 422: ErrorResponse, 403: ErrorResponse, 429: ErrorResponse},
)
def register() -> Any:
    try:
        payload = SignUpRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return jsonify({'error': _validation_message(error)}), 422

    # The body first, the cookie as the fallback. They are the same code in the
    # normal case; the cookie is what is left when the page was reloaded between
    # landing and signing up, and the body is what is left when cookies are off.
    ref = payload.ref or request.cookies.get(REFERRAL_COOKIE, '')

    user, token = services().accounts.register(
        email=payload.email, name=payload.name, password=payload.password, ref=ref
    )
    open_session(token)
    _security_event('account_created', user.id, referred=bool(ref))

    return _forget_referral(make_response(jsonify(_session_body(user)), 201))


@blueprint.post('/auth/login')
@document(
    summary='Sign in with a password',
    description="""
    Answers 401 for a wrong password and for an address with no account alike.
    Told apart, this endpoint would be a way to find out who has signed up here.
    """,
    tags=[TAG],
    request=SignInRequest,
    responses={200: SessionResponse, 401: ErrorResponse, 422: ErrorResponse, 429: ErrorResponse},
)
def password_login() -> Any:
    try:
        payload = SignInRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return jsonify({'error': _validation_message(error)}), 422

    user, token = services().accounts.sign_in(email=payload.email, password=payload.password)
    open_session(token)
    _security_event('signed_in', user.id, method='password')

    return jsonify(_session_body(user))


# --- Forgetting and changing a password --------------------------------------


@blueprint.get('/auth/password')
@login_required
@document(
    summary='Whether this account has a password, and whether email works here',
    description="""
    What the account page needs to decide which form to draw: a change form for
    an account that has a password, or a "set one" form for an account that
    signed in through a provider and has none.

    `can_email` is about the deployment, not the account. With no email provider
    configured there is no recovery, so the page does not offer a link that
    would go nowhere.
    """,
    tags=[TAG],
    responses={200: PasswordState, 401: ErrorResponse},
)
def password_state() -> Any:
    user = require_user()

    return jsonify(PasswordState(
        has_password=user.has_password,
        can_email=services().passwords.can_email,
    ).model_dump())


@blueprint.post('/auth/password')
@login_required
@document(
    summary='Set or change the password of the signed-in account',
    description="""
    Two operations behind one route, told apart by the account rather than by
    the caller: an account that already has a password must send `current` and
    have it check out, and an account that has none — one that only ever signed
    in through a provider — sets its first without one, because there is no old
    password to prove and the session is the proof.

    Either way, every other session for the account stops working: the password
    version travels in the session token and a write moves it. That is the
    answer to "somebody else has my cookie", and the reason this is worth
    offering even where a provider holds the credential.
    """,
    tags=[TAG],
    request=PasswordChangeRequest,
    responses={
        200: SessionResponse,
        401: ErrorResponse,
        403: ErrorResponse,
        422: ErrorResponse,
        429: ErrorResponse,
    },
)
def set_password() -> Any:
    try:
        payload = PasswordChangeRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return jsonify({'error': _validation_message(error)}), 422

    pieces = services()
    user = require_user()

    if user.has_password:
        pieces.passwords.change(user, current=payload.current, replacement=payload.password)
        _security_event('password_changed', user.id)
    else:
        pieces.passwords.define(user, replacement=payload.password)
        _security_event('password_set', user.id)

    # A fresh token, or the person who just changed their password would be
    # signed out by their own change: the old cookie carries the old version.
    refreshed = pieces.accounts.resolve_user(user.id)

    if refreshed is not None:
        open_session(pieces.accounts.refresh(refreshed))

    return jsonify(_session_body(refreshed))


@blueprint.post('/auth/password/forgot')
@document(
    summary='Send a reset link',
    description="""
    Answers 202 for an address that has an account here and for one that does
    not, with the same body and the same timing as far as this route controls
    it. Told apart, this endpoint is a way to find out who has signed up.

    Two failures are real and both are said out loud. **503** is a deployment
    with no email provider configured, where no amount of waiting will produce a
    message. **502** is a provider that took the request and refused the
    message — an unverified sending domain is the usual cause — which is the
    failure this feature actually has in the field, and hiding it behind the 202
    means somebody watches an inbox that will never receive anything.
    """,
    tags=[TAG],
    request=PasswordForgotRequest,
    responses={
        202: Accepted,
        422: ErrorResponse,
        429: ErrorResponse,
        502: ErrorResponse,
        503: ErrorResponse,
    },
)
def forgot_password() -> Any:
    try:
        payload = PasswordForgotRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return jsonify({'error': _validation_message(error)}), 422

    try:
        services().passwords.forget(email=payload.email, language=payload.language)
    except AccessDenied as unconfigured:
        return jsonify({'error': str(unconfigured)}), 503
    except MailNotSent as refused:
        # The provider took the request and rejected the message. Reported
        # rather than hidden behind the 202 — see ``MailNotSent`` for the trade.
        return jsonify({'error': str(refused)}), 502

    return jsonify(Accepted(
        message='If an account exists for that address, the link is on its way.'
    ).model_dump()), 202


@blueprint.post('/auth/password/reset')
@document(
    summary='Set a new password with an emailed token',
    description="""
    Spends the token — one statement in the store, so a link cannot be used
    twice — writes the password and opens a session, which is what makes the
    reset land the person inside their account instead of back on a login form
    typing the password they have just chosen.
    """,
    tags=[TAG],
    request=PasswordResetRequest,
    responses={200: SessionResponse, 401: ErrorResponse, 422: ErrorResponse, 429: ErrorResponse},
)
def reset_password() -> Any:
    try:
        payload = PasswordResetRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return jsonify({'error': _validation_message(error)}), 422

    pieces = services()
    user = pieces.passwords.reset(token=payload.token, replacement=payload.password)
    open_session(pieces.accounts.refresh(user))
    _security_event('password_reset', user.id)

    return jsonify(_session_body(pieces.accounts.resolve_user(user.id)))


# --- Google ------------------------------------------------------------------


@blueprint.get('/auth/sign-in')
def sign_in_page() -> Any:
    """The server-rendered screen, for browsers that arrive without the SPA."""
    pieces = services()

    if current_user() is not None:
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
    try:
        target = services().sign_in.start(provider, _safe_target(request.args.get('next')))
    except AuthenticationFailed as error:
        return redirect(url_for('auth.sign_in_page', error=str(error)))

    return redirect(target)


@blueprint.get('/auth/callback/<provider>')
def callback(provider: str) -> Any:
    """Finish the flow: verify, find or create the account, open the session."""
    if request.args.get('error'):
        # The person declined consent, or the provider refused. Either way this
        # is not a failure to report as broken.
        return redirect(url_for('auth.sign_in_page', error='A entrada foi cancelada.'))

    try:
        identity, target = services().sign_in.complete(
            provider,
            code=request.args.get('code', ''),
            state=request.args.get('state', ''),
        )
        # ``adopt`` is what turns a verified identity into a row here: linking it
        # to an existing account when the address matches, creating one when it
        # does not, granting the welcome credits on the first arrival, and
        # attributing that arrival to whoever's link brought them.
        _, token, created = services().accounts.adopt(
            identity, request.cookies.get(REFERRAL_COOKIE, '')
        )
    except (AuthenticationFailed, AccessDenied) as error:
        return redirect(url_for('auth.sign_in_page', error=str(error)))

    open_session(token)

    # A first sign-in through a provider *is* a sign-up, and it is the only
    # moment the opening questions belong in front of somebody. Without this,
    # everybody who arrives by Google skips them for good -- there is no form on
    # this path to notice, the way the password sign-up does.
    #
    # It goes in the URL rather than in the session because the browser is being
    # redirected anyway, and the page reads the hash on the way in.
    if created:
        return _forget_referral(make_response(redirect(ONBOARDING_PATH)))

    return redirect(_safe_target(target))


# --- The session itself -------------------------------------------------------


@blueprint.post('/auth/logout')
@document(
    summary='End the session',
    description="""
    Clears the cookie. Answers 200 whether or not anyone was signed in.

    The token itself stays cryptographically valid until it expires — that is
    what a stateless session costs. Changing the password is what invalidates
    tokens that were copied elsewhere.
    """,
    tags=[TAG],
    responses={200: SessionResponse},
)
def logout() -> Any:
    _security_event('signed_out', current_owner())
    sign_out()

    return jsonify(_session_body(None))


@blueprint.get('/auth/session')
@document(
    summary='Who is signed in',
    description="""
    Reports the current session. `needs_onboarding` is what the client uses to
    decide whether to send a new account through the opening questions.
    """,
    tags=[TAG],
    responses={200: SessionResponse},
)
def session_state() -> Any:
    return jsonify(_session_body(current_user()))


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


# --- Onboarding state ---------------------------------------------------------


@blueprint.post('/auth/onboarding/complete')
@login_required
@document(
    summary='Mark the opening questions as answered',
    description="""
    Recorded even when every question was left blank: the person came through
    the flow, and asking again would be nagging. The answers themselves are saved
    by the profile routes as each step is filled in.
    """,
    tags=[TAG],
    responses={200: SessionResponse, 401: ErrorResponse},
)
def complete_onboarding() -> Any:
    pieces = services()
    user = require_user()
    pieces.accounts.finish_onboarding(user)

    return jsonify(_session_body(pieces.accounts.resolve_user(user.id)))


@blueprint.post('/auth/onboarding/skip')
@login_required
@document(
    summary='Skip the opening questions',
    description="""
    Kept apart from completing them, so the product can offer to pick the thread
    up later without pretending the questions were answered.
    """,
    tags=[TAG],
    responses={200: SessionResponse, 401: ErrorResponse},
)
def skip_onboarding() -> Any:
    pieces = services()
    user = require_user()
    pieces.accounts.skip_onboarding(user)

    return jsonify(_session_body(pieces.accounts.resolve_user(user.id)))


__all__ = ['blueprint', 'ErrorResponse']
