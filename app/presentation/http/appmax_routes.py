"""The two endpoints Appmax calls on this server.

Both are server-to-server, both are unauthenticated by design, and both are the
opposite of the rest of this layer: they exist for somebody else's convenience,
not this application's.

**The validation URL** is the health check that runs *inside*
``POST /app/client/generate``. Appmax will not issue a store's credentials until
this answers 200 with a fresh ``external_id``. It has to be publicly reachable,
which is why an installation cannot be completed against localhost -- use a
tunnel while developing.

**The webhook** is where order events land. It answers 200 and nothing else:
the payload carries no signature, so it is treated as a rumour rather than a
fact. What makes an event trustworthy is re-reading the order through the API,
and that is what any handler hung off here must do before it hands anything
over. Rejecting an unknown ``app_id`` or ``external_key`` is cheap and stops the
obvious forgery; it is not authentication.

They are not behind ``login_required`` and must not be: Appmax has no session.
The CSRF check in ``hardening`` passes them for the same reason it passes any
scripted client -- a request carrying no signed-in identity has no ambient
credential to abuse.
"""

from __future__ import annotations

import logging
from typing import Any

from flask import Blueprint, jsonify, request

from ...infrastructure.payments.installation import read_installation, record_installation
from .security import services

log = logging.getLogger(__name__)

blueprint = Blueprint('appmax', __name__, url_prefix='/appmax')

#: Events worth acting on. The rest are recorded and dropped -- an integration
#: that logs forty event types equally has no log, and every event Appmax sends
#: is one somebody chose to subscribe the app to.
PAID_EVENTS = frozenset({'order_paid', 'order_paid_by_pix', 'order_approved', 'order_up_sold'})

REVERSED_EVENTS = frozenset({'order_refund', 'order_partial_refund', 'order_chargeback_in_treatment'})


# Appmax's panel calls this one "URL de validação / Health check" and prefills
# `/appmax/health`; the docs call the same thing the validation URL. Both names
# answer, because the field is typed by hand into a form and a 404 there is an
# installation that aborts with a 500 nobody can read.
@blueprint.post('/validate')
@blueprint.post('/health')
def validate() -> Any:
    """The installation health check: answer with a brand new ``external_id``.

    The contract is narrow and unforgiving. Anything other than 200 with a valid
    UUID aborts ``/app/client/generate`` with a 500 and no credentials are
    issued, so this route does the least it can: mint, store, answer.
    """
    payload = request.get_json(silent=True) or {}
    external_id = record_installation(services().settings.appmax_installation, payload)

    return jsonify({'external_id': external_id}), 200


# Singular is what the docs use and plural is what the panel prefills. Same
# reason as above: whichever one gets pasted has to work.
@blueprint.post('/webhook')
@blueprint.post('/webhooks')
def webhook() -> Any:
    """Take an event, decide whether it is plausibly ours, record it.

    Always 200 on a payload that belongs here, including one this application
    does nothing with. Appmax retries what it cannot deliver, and a 500 for
    ``subscription_paused`` on a product with no subscriptions would be a
    redelivery loop over an event that will never matter.
    """
    payload = request.get_json(silent=True) or {}
    event = str(payload.get('event') or '')

    if not _addressed_to_us(payload):
        # 202, not 403: this says "not mine" without telling a prober which of
        # the two identifiers it got wrong.
        log.warning('Appmax webhook for another integration: event=%s app_id=%s',
                    event, (payload or {}).get('app_id'))

        return jsonify({'received': True}), 202

    data = payload.get('data')
    order: dict[str, Any] = data if isinstance(data, dict) else {}
    order_id = order.get('id')

    if event in PAID_EVENTS:
        # Handed to the use case, which re-reads the order through the API before
        # granting anything. This payload is unsigned and anyone who learns the
        # URL can post ``order_paid`` to it; nobody can make the API agree.
        log.info('Appmax reports order %s paid (%s); confirming', order_id, event)

        try:
            granted = _services().purchases.settle(order_id)
        except Exception:  # noqa: BLE001 - a webhook answers 200 or invites a retry storm
            log.exception('Settling order %s failed', order_id)
        else:
            if granted:
                log.info('Order %s settled and credits granted', order_id)
    elif event in REVERSED_EVENTS:
        log.warning('Appmax reports order %s reversed (%s).', order_id, event)
    else:
        log.info('Appmax event %s for order %s, no handler.', event or '<none>', order_id)

    return jsonify({'received': True}), 200


def _services() -> Any:
    from flask import current_app

    return current_app.extensions['resume_services']


def _addressed_to_us(payload: dict[str, Any]) -> bool:
    """Does this event name our app and our store?

    Each identifier is checked only when it is configured. A deployment that has
    not set ``APPMAX_EXTERNAL_KEY`` gets the ``app_id`` check alone, which is
    weaker and still better than accepting everything -- and it is the state a
    deployment is in while the first installation is being wired up.
    """
    settings = services().settings
    expected_app = settings.appmax_app_id
    expected_key = settings.appmax_external_key

    if expected_app and str(payload.get('app_id') or '') != expected_app:
        return False

    if expected_key:
        # Appmax sends the value this application chose under either name,
        # depending on the event; a merchant can also set ``client_key`` in the
        # panel. Matching either is what keeps the check from failing on a
        # legitimate event that happens to fill only one of them.
        presented = {str(payload.get('external_key') or ''), str(payload.get('client_key') or '')}

        if expected_key not in presented:
            return False

    return True


@blueprint.get('/installation')
def installation() -> Any:
    """What the last health check recorded.

    Here because the ``external_id`` is needed on the client side later, and
    because "did the installation actually reach this server?" is the first
    question when ``/app/client/generate`` answers 500. Read-only, and it
    carries no credential -- the id is an opaque identifier Appmax hands to the
    browser anyway.
    """
    recorded = read_installation(services().settings.appmax_installation)

    return jsonify({
        'external_id': recorded.get('external_id'),
        'installed_at': recorded.get('installed_at'),
        'environment': services().settings.appmax_environment,
    }), 200
