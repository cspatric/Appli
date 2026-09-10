"""Where Mercado Pago tells this server that a payment moved.

One endpoint, server-to-server, and unauthenticated in the sense that it
carries no session -- Mercado Pago has no account here. What it does carry is a
signature, and unlike the Appmax webhook next door this one is checked.

**What the signature proves and what it does not.** ``x-signature`` is an
HMAC-SHA256 over the payment id, the request id and a timestamp, keyed with a
secret only this server and Mercado Pago hold. A valid one proves the
notification came from them and names a payment they chose. It proves nothing
about *the payment*, which is why the body is still not believed: the handler
re-reads the payment through the API and grants credits on what the API says.
The signature is what stops a stranger who guesses the URL from making this
server do that lookup a thousand times a second.

**A missing secret rejects everything.** That is the safe direction to fail in
here and it is a deliberate choice rather than an oversight: the page polls the
payment while somebody is watching it, so a rejected webhook delays credits
rather than losing them, while an unchecked one is an open endpoint that reads
from a payment API on demand.

**200 to almost everything.** A retry only helps when this server was the
problem. A notification about a payment that is still pending, or about one
nobody here is waiting for, is not going to be different in thirty seconds, and
answering 500 to it earns days of retries. Only a signature that does not check
out gets a 401, and only an internal failure gets a 500.

This route is not behind ``login_required`` and must not be. The CSRF check in
``hardening`` passes it for the same reason it passes any scripted client: a
request carrying no signed-in identity has no ambient credential to abuse.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any

from flask import Blueprint, jsonify, request

from .security import services

log = logging.getLogger(__name__)

blueprint = Blueprint('mercadopago', __name__, url_prefix='/mercadopago')

#: How far out of date a signed timestamp may be. Mercado Pago retries for
#: days, so this is not a delivery window -- it is a replay window, and the
#: thing being replayed is a lookup, not a grant. Ten minutes is loose enough
#: that a slow retry still lands and tight enough that a captured request is
#: not useful tomorrow.
MAX_AGE = 600

#: The only topic worth acting on. Merchant orders and plan events arrive on
#: the same endpoint and mean nothing to an application that sells one thing.
PAYMENT_TOPICS = frozenset({'payment'})


@blueprint.post('/webhook')
@blueprint.post('/notifications')
def webhook() -> Any:
    """A payment changed. Re-read it, and grant what it bought if it is paid.

    Two paths, because the panel has two fields and people fill in whichever
    they find first. Both do the same thing, and a 404 on the one somebody
    typed is a payment that never notifies.
    """
    settings = services().settings
    secret = settings.mercadopago_webhook_secret

    if not secret:
        log.warning('A Mercado Pago webhook arrived with no MERCADOPAGO_WEBHOOK_SECRET set.')

        return jsonify(error='This endpoint is not configured to accept notifications.'), 401

    payment_id = _payment_id()

    if not _signed(secret, payment_id):
        # Nothing about *why* goes back. A response that distinguishes a bad
        # timestamp from a bad digest is an oracle for producing a good one.
        log.warning('Rejected a Mercado Pago webhook with a signature that did not check out.')

        return jsonify(error='Signature rejected.'), 401

    if _topic() not in PAYMENT_TOPICS:
        return jsonify(status='ignored'), 200

    if not payment_id:
        return jsonify(status='ignored'), 200

    granted = services().checkout.settle(payment_id)

    return jsonify(status='granted' if granted else 'noted'), 200


def _topic() -> str:
    """``type`` in the body, ``topic`` in the query. Mercado Pago sends both."""
    body = request.get_json(silent=True) or {}
    named = body.get('type') or body.get('topic') if isinstance(body, dict) else None

    return str(named or request.args.get('type') or request.args.get('topic') or '').strip().lower()


def _payment_id() -> str:
    """The payment this is about, from wherever this notification put it.

    Three places, because the shape has changed across their API versions and
    all three are still delivered: ``data.id`` in the body, ``data.id`` in the
    query string, and a bare ``id`` on the older topic-style callback. The
    signature covers whichever one is used, so reading the wrong one fails the
    check rather than acting on the wrong payment.
    """
    body = request.get_json(silent=True) or {}

    if isinstance(body, dict):
        data = body.get('data')

        if isinstance(data, dict) and data.get('id'):
            return str(data['id']).strip()

    return str(request.args.get('data.id') or request.args.get('id') or '').strip()


def _signed(secret: str, payment_id: str) -> bool:
    """Whether ``x-signature`` was made by somebody holding the secret.

    The manifest is Mercado Pago's, character for character:
    ``id:<data.id>;request-id:<x-request-id>;ts:<ts>;`` -- with a part omitted
    entirely when this notification carries no such value. Getting a separator
    wrong produces a digest that never matches, and the symptom is every
    webhook being rejected with correct credentials, so the template is written
    out here rather than assembled cleverly.
    """
    header = request.headers.get('x-signature', '')
    parts = dict(
        piece.split('=', 1) for piece in header.split(',') if '=' in piece
    )
    timestamp = parts.get('ts', '').strip()
    digest = parts.get('v1', '').strip()

    if not timestamp or not digest:
        return False

    try:
        age = abs(time.time() - int(timestamp))
    except (TypeError, ValueError):
        return False

    if age > MAX_AGE:
        log.warning('Rejected a Mercado Pago webhook signed %.0f seconds out of date.', age)

        return False

    request_id = request.headers.get('x-request-id', '')
    manifest = ''

    # Alphanumeric ids are lowercased before signing on their side; numeric
    # ones are unaffected, so this is safe to apply either way.
    if payment_id:
        manifest += f'id:{payment_id.lower()};'

    if request_id:
        manifest += f'request-id:{request_id};'

    manifest += f'ts:{timestamp};'

    expected = hmac.new(
        secret.encode('utf-8'), manifest.encode('utf-8'), hashlib.sha256
    ).hexdigest()

    # Constant time: a comparison that returns early leaks how much of a forged
    # digest was right, one byte at a time.
    return hmac.compare_digest(expected, digest)
