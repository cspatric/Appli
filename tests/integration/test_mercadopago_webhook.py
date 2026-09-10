"""The notification endpoint, which is the one route a stranger can reach.

Everything here is about what it refuses. The happy path is one assertion; the
rest is the forgeries, because this endpoint is a URL on the public internet
whose whole job is to make this server go and read a payment API, and the
signature is the only thing between it and anybody who finds the address.

The credits are deliberately not granted from the body. A valid signature
proves Mercado Pago sent the notification; it does not prove the payment is
paid, so the handler re-reads it. That is what the last class checks.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import replace
from typing import Any

import pytest

from app import create_app
from app.config import Settings
from app.domain.payments import PaymentRecord

SECRET = 'a-webhook-secret-from-the-panel'
PAYMENT = '1234567890'
REQUEST_ID = 'abc-123'


def sign(secret: str, *, payment: str, request_id: str, ts: int) -> str:
    manifest = f'id:{payment.lower()};request-id:{request_id};ts:{ts};'

    return hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()


def headers(
    *, secret: str = SECRET, payment: str = PAYMENT, ts: int | None = None, digest: str = ''
) -> dict[str, str]:
    stamp = int(time.time()) if ts is None else ts
    v1 = digest or sign(secret, payment=payment, request_id=REQUEST_ID, ts=stamp)

    return {
        'x-request-id': REQUEST_ID,
        'x-signature': f'ts={stamp},v1={v1}',
    }


class Gateway:
    """A provider that answers whatever this test says it answers."""

    name = 'mercadopago'

    def __init__(self, record: PaymentRecord) -> None:
        self.record = record
        self.reads: list[str] = []

    def is_available(self) -> bool:
        return True

    def browser_config(self) -> dict[str, str]:
        return {'provider': 'mercadopago', 'public_key': 'TEST-key'}

    def charge_pix(self, **_: Any) -> Any:
        raise AssertionError('The webhook must not open a charge.')

    def charge_card(self, **_: Any) -> Any:
        raise AssertionError('The webhook must not open a charge.')

    def read(self, reference: str) -> PaymentRecord:
        self.reads.append(reference)

        return self.record


@pytest.fixture
def notified(settings: Settings) -> Any:
    """An application with the webhook published and a provider that answers."""
    application = create_app(replace(settings, mercadopago_webhook_secret=SECRET))
    application.config['TESTING'] = True

    gateway = Gateway(PaymentRecord(settlement='pending', reference=PAYMENT))
    pieces = application.extensions['resume_services']
    object.__setattr__(pieces, 'gateway', gateway)
    pieces.checkout._gateway = gateway

    return application, gateway


def post(app: Any, **kwargs: Any) -> Any:
    return app.test_client().post(
        '/mercadopago/webhook',
        json={'type': 'payment', 'data': {'id': PAYMENT}},
        **kwargs,
    )


class TestWhatItRefuses:
    def test_a_notification_with_no_signature_at_all(self, notified: Any) -> None:
        app, gateway = notified

        assert post(app).status_code == 401
        assert gateway.reads == []

    def test_a_signature_made_with_the_wrong_secret(self, notified: Any) -> None:
        """The forgery this endpoint actually has to survive."""
        app, gateway = notified

        response = post(app, headers=headers(secret='not-the-secret'))

        assert response.status_code == 401
        assert gateway.reads == []

    def test_a_signature_for_a_different_payment(self, notified: Any) -> None:
        """A captured notification, replayed with the id swapped for another."""
        app, gateway = notified

        response = post(app, headers=headers(payment='9999999999'))

        assert response.status_code == 401
        assert gateway.reads == []

    def test_a_signature_from_last_week(self, notified: Any) -> None:
        """A captured request must not stay useful indefinitely."""
        app, gateway = notified

        response = post(app, headers=headers(ts=int(time.time()) - 7 * 86400))

        assert response.status_code == 401
        assert gateway.reads == []

    def test_a_timestamp_that_is_not_a_number(self, notified: Any) -> None:
        app, _ = notified

        response = post(app, headers={'x-signature': 'ts=soon,v1=' + 'a' * 64})

        assert response.status_code == 401

    def test_a_header_that_is_not_the_shape_it_should_be(self, notified: Any) -> None:
        app, _ = notified

        assert post(app, headers={'x-signature': 'garbage'}).status_code == 401

    def test_the_reason_is_never_given_back(self, notified: Any) -> None:
        """A response that says *which* half was wrong is an oracle for the other."""
        app, _ = notified

        stale = post(app, headers=headers(ts=int(time.time()) - 7 * 86400))
        forged = post(app, headers=headers(secret='not-the-secret'))

        assert stale.get_json() == forged.get_json()


class TestWhenNoSecretIsConfigured:
    def test_the_route_is_not_even_published(self, app: Any) -> None:
        """Rather than published and answering 401 to everything.

        The poll is a second way in, so a webhook that cannot be verified
        delays credits instead of losing them -- and an endpoint that reads a
        payment API for anyone who posts to it is worse than a slow one.
        """
        # 405, not 404: the SPA's catch-all answers the path for a browser
        # doing a GET, and refuses the method. Either way nothing here
        # processes it, which is what is being asserted -- the distinction
        # belongs to the route that is missing, not to this test.
        assert app.test_client().post('/mercadopago/webhook', json={}).status_code in (404, 405)


class TestWhatItDoesWithAGoodOne:
    def test_a_pending_payment_is_noted_and_grants_nothing(self, notified: Any) -> None:
        app, gateway = notified

        response = post(app, headers=headers())

        assert response.status_code == 200
        assert response.get_json()['status'] == 'noted'
        # Read anyway: the body said nothing about the status, and that is the point.
        assert gateway.reads == [PAYMENT]

    def test_the_body_is_not_believed_about_the_amount_or_the_status(
        self, notified: Any
    ) -> None:
        """A signed notification still only names a payment; the API says the rest."""
        app, gateway = notified
        gateway.record = PaymentRecord(settlement='refused', reference=PAYMENT)

        response = app.test_client().post(
            '/mercadopago/webhook',
            json={'type': 'payment', 'data': {'id': PAYMENT}, 'status': 'approved'},
            headers=headers(),
        )

        assert response.get_json()['status'] == 'noted'

    def test_a_paid_payment_nobody_is_waiting_for_is_not_granted(
        self, notified: Any
    ) -> None:
        """Loud in the log, and no credits: granting on a hunch is how somebody
        gets a plan they did not buy."""
        app, gateway = notified
        gateway.record = PaymentRecord(
            settlement='paid', reference=PAYMENT, external='11111111-1111-4111-8111-111111111111'
        )

        response = post(app, headers=headers())

        assert response.status_code == 200
        assert response.get_json()['status'] == 'noted'

    def test_a_topic_that_is_not_a_payment_is_ignored_without_a_lookup(
        self, notified: Any
    ) -> None:
        """Merchant orders and plan events land on the same URL."""
        app, gateway = notified

        response = app.test_client().post(
            '/mercadopago/webhook',
            json={'type': 'merchant_order', 'data': {'id': PAYMENT}},
            headers=headers(),
        )

        assert response.status_code == 200
        assert gateway.reads == []

    def test_the_id_can_arrive_in_the_query_string_instead(self, notified: Any) -> None:
        """Their older topic-style callback, still delivered."""
        app, gateway = notified

        response = app.test_client().post(
            f'/mercadopago/webhook?type=payment&data.id={PAYMENT}',
            headers=headers(),
        )

        assert response.status_code == 200
        assert gateway.reads == [PAYMENT]
