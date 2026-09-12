"""What each route costs a caller, and who is counted.

Rate limiting used to be three lines in three route functions -- import a
posting, read one, generate a resume -- plus one on sign-in. Everything else was
open. That is the wrong shape for this, and not because those three were the
wrong routes: because a limit applied route by route is a limit somebody forgets
on the next route, and because the routes nobody thought to protect are the ones
worth scanning. ``POST /auth/password/forgot`` sends an email per call.
``GET /api/templates/<code>/example.svg`` compiles a document. Neither had a
ceiling.

So the policy is a table, read by one ``before_request``, and a route with no
entry still gets the default. Adding a route can no longer mean forgetting.

**Two things are counted, and they answer different attacks.**

*By address* is the flood: one machine, one script, as fast as it can. It is
also the only thing available before somebody signs in, which is exactly when
sign-up and sign-in are being abused.

*By account* is the expensive one: a signed-in caller spending model calls. An
address is cheap to change and a proxy pool is cheaper -- what is not cheap is
another verified account, so anything that costs real money is counted against
the account as well, and the two ceilings apply together.

**The address has to be the real one.** ``ProxyFix`` is installed in the app
factory for exactly this: behind Caddy, ``remote_addr`` without it is the
proxy's address, and every visitor in the world shares one bucket -- which is
either no limit at all or an outage for everybody, depending on the number.

**Refusals are visible.** A 429 carries ``Retry-After`` so a well-behaved client
waits the right amount, ``X-RateLimit-*`` on every answer so it can slow down
before it is stopped, a counter so the dashboard shows it, and a log line with
the endpoint and the reason so a burst can be read after the fact.

**This is not the whole defence.** It is a ceiling on what one caller can spend,
which stops the two things that actually happen -- a scripted loop against an
expensive route, and a credential stuffer against sign-in. A distributed flood
from thousands of addresses is a job for whatever terminates TLS, and no amount
of Python in this file substitutes for it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from flask import Flask, current_app, g, jsonify, redirect, request, url_for

from ...domain.ports import RateLimiter, RateLimitVerdict
from ...infrastructure.telemetry.metrics import rate_limited_total
from .errors import wants_json
from .security import current_owner

log = logging.getLogger(__name__)

MINUTE = 60
HOUR = 3600

#: Where a throttled browser is sent. Never itself, which would be a loop.
SIGN_IN_PAGE = 'auth.sign_in_page'


@dataclass(frozen=True, slots=True)
class Policy:
    """One ceiling, and who it is counted against.

    ``per_account`` is separate from ``per_ip`` rather than a mode, because the
    expensive routes want both at once: an address ceiling that stops a loop,
    and an account ceiling that stops the same person looping from somewhere
    else. Zero means "not counted this way".
    """

    per_ip: int
    window: int = MINUTE
    per_account: int = 0
    #: Counted against the address even when the caller is signed in. The
    #: default is to stop counting an authenticated caller by address, because
    #: an office behind one NAT is one address and dozens of people.
    ip_always: bool = False


#: What a route costs, by Flask endpoint name.
#:
#: The numbers are deliberately generous against real use and tight against a
#: script. Nobody generates twelve resumes an hour by hand; a loop does it in a
#: minute.
POLICIES: dict[str, Policy] = {
    # --- Money. A model call, a compilation, or an email. ---
    'resumes.generate': Policy(per_ip=20, window=HOUR, per_account=12, ip_always=True),
    'resumes.import_posting': Policy(per_ip=30, window=HOUR, per_account=20, ip_always=True),
    'resumes.read_posting': Policy(per_ip=60, window=HOUR, per_account=40, ip_always=True),
    # Tighter than the reading and looser than the generation: it is one model
    # call per résumé somebody is about to pay for, and nothing else triggers it.
    'resumes.profile_questions': Policy(per_ip=30, window=HOUR, per_account=20, ip_always=True),
    'resumes.template_example': Policy(per_ip=60, window=HOUR, per_account=60),
    'resumes.replace_profile_photo': Policy(per_ip=30, window=HOUR, per_account=30),

    # --- The door. Every one of these is worth a list and a script. ---
    #
    # `ip_always` on all of them: these are the routes where the caller is
    # trying to *become* somebody, so counting by the account they claim would
    # be counting by a field they chose.
    # The numbers are set against the two ends of the same trade. Tight enough
    # that a stuffing run dies in its first minute -- a list is thousands long,
    # and none of these lets through more than a hundred an hour. Loose enough
    # that an office behind one NAT is not locked out of its own application,
    # which is the failure nobody notices in testing and everybody notices at
    # nine in the morning.
    'auth.register': Policy(per_ip=20, window=HOUR, ip_always=True),
    'auth.password_login': Policy(per_ip=60, window=HOUR, ip_always=True),
    'auth.forgot_password': Policy(per_ip=20, window=HOUR, ip_always=True),
    'auth.reset_password': Policy(per_ip=30, window=HOUR, ip_always=True),
    'auth.set_password': Policy(per_ip=30, window=HOUR, per_account=10, ip_always=True),
    'auth.login': Policy(per_ip=120, window=HOUR, ip_always=True),
    'auth.callback': Policy(per_ip=120, window=HOUR, ip_always=True),
    # A page, not an action. It costs a template render.
    'auth.sign_in_page': Policy(per_ip=300, window=HOUR, ip_always=True),

    # --- Money, the other kind. An order at a payment provider. ---
    'resumes.open_checkout': Policy(per_ip=20, window=HOUR, per_account=20, ip_always=True),
    'resumes.purchase': Policy(per_ip=20, window=HOUR, per_account=20, ip_always=True),

    # The webhook is Appmax, not a browser, and it arrives from their addresses
    # rather than a customer's. Counted anyway and counted generously: an
    # endpoint that writes credits is worth a ceiling even when the caller is
    # supposed to be trustworthy, and a retry storm from a provider is a real
    # thing that happens.
    'appmax.webhook': Policy(per_ip=600, window=HOUR, ip_always=True),

    # --- Irreversible. ---
    'resumes.close_account': Policy(per_ip=5, window=HOUR, per_account=5, ip_always=True),

    # --- Writes. Cheap each, and not worth an unbounded loop. ---
    'resumes.replace_profile_section': Policy(per_ip=240, window=HOUR, per_account=240),
    'auth.complete_onboarding': Policy(per_ip=60, window=HOUR, per_account=60),
    'auth.skip_onboarding': Policy(per_ip=60, window=HOUR, per_account=60),
    'auth.logout': Policy(per_ip=120, window=HOUR, per_account=120),
}

#: Everything with no entry above: a flood ceiling and nothing more.
#:
#: High enough that the application's own page never approaches it -- opening a
#: résumé fires a handful of requests and then polls every two and a half
#: seconds -- and low enough that a loop hits it in seconds.
DEFAULT = Policy(per_ip=300, window=MINUTE, per_account=600)

#: Routes that are never counted.
#:
#: The scrape must not be, or a Prometheus that falls behind starts being
#: refused by the thing it is measuring. The health check must not be, or a load
#: balancer takes the instance out at exactly the moment it is busiest. Static
#: assets must not be, because one page load is dozens of them.
EXEMPT = frozenset({
    'metrics',
    'resumes.liveness',
    'spa.application',
    'spa.assets',
    'spa.favicon',
    'spa.icons',
    'spa.index',
    'spa.manifest',
    'spa.service_worker',
    'static',
})


def _caller() -> str:
    """The address this request came from, as one bucket key."""
    return request.remote_addr or 'unknown'


def _account() -> str:
    """Who is signed in, or an empty string.

    ``current_owner`` is the same answer every route that owns data asks for --
    the account id behind the session cookie. Never anything from the request
    body: the point of an account bucket is that it names somebody this server
    verified, and a bucket keyed on a field the caller filled in is not a limit,
    it is a suggestion.
    """
    return str(current_owner() or '')


def _refuse(endpoint: str, scope: str, verdict: RateLimitVerdict) -> Any:
    rate_limited_total.labels(endpoint, scope).inc()
    log.warning(
        'Rate limited %s %s: %s went over %d, retry in %ds',
        request.method,
        request.path,
        scope,
        verdict.limit,
        verdict.retry_after,
        extra={
            'event': 'rate_limited',
            'endpoint': endpoint,
            'scope': scope,
            'limit': verdict.limit,
            'retry_after': verdict.retry_after,
        },
    )

    message = 'Too many requests. Wait a moment and try again.'

    # A browser gets a page, not a JSON body. Two of the throttled routes are
    # navigations -- the OIDC start and its callback -- and answering those with
    # `{"error": ...}` leaves somebody looking at raw JSON in the address bar
    # with no way back. They are sent to the sign-in page carrying the message,
    # which is where the old per-route check used to send them.
    if not wants_json() and endpoint != SIGN_IN_PAGE:
        answer = redirect(url_for(SIGN_IN_PAGE, error=message))
        answer.status_code = 429
        answer.headers['Retry-After'] = str(verdict.retry_after)

        return answer

    answer = jsonify({'error': message, 'retry_after': verdict.retry_after})
    answer.status_code = 429
    answer.headers['Retry-After'] = str(verdict.retry_after)

    return answer


def install_throttling(app: Flask) -> None:
    """Count every request against the policy for its route."""
    @app.before_request
    def _throttle() -> Any:
        endpoint = request.endpoint or 'unknown'

        if endpoint in EXEMPT:
            return None

        limiter: RateLimiter = current_app.extensions['resume_services'].rate_limiter
        policy = POLICIES.get(endpoint, DEFAULT)
        account = _account()

        # By account first, when there is one and the route counts that way. It
        # is the ceiling that costs money to get past, so it is the one worth
        # answering with before spending anything else.
        if account and policy.per_account:
            verdict = limiter.hit(
                f'account:{endpoint}:{account}', policy.per_account, policy.window
            )
            g.rate_limit = verdict

            if not verdict.allowed:
                return _refuse(endpoint, 'account', verdict)

        # And by address, for anybody not signed in -- and for the routes where
        # being signed in is not a reason to stop counting.
        if not account or policy.ip_always:
            verdict = limiter.hit(
                f'ip:{endpoint}:{_caller()}', policy.per_ip, policy.window
            )
            g.rate_limit = verdict

            if not verdict.allowed:
                return _refuse(endpoint, 'ip', verdict)

        return None

    @app.after_request
    def _publish(response: Any) -> Any:
        """Say how much room is left, on every answer rather than only the last.

        A client that can see the ceiling can respect it. One that only finds
        out by being refused has already sent the request that was refused.
        """
        verdict = getattr(g, 'rate_limit', None)

        if isinstance(verdict, RateLimitVerdict) and verdict.remaining >= 0:
            response.headers.setdefault('X-RateLimit-Limit', str(verdict.limit))
            response.headers.setdefault('X-RateLimit-Remaining', str(verdict.remaining))

        return response


__all__ = ['DEFAULT', 'EXEMPT', 'POLICIES', 'Policy', 'install_throttling']
