"""Buying a plan with a payment provider configured.

The fake Appmax server that the payments tests already use, driving the whole
loop: a checkout is opened, a webhook arrives, the order is re-read, and only
then do credits appear.
"""

from __future__ import annotations

import pytest

from app.config import Settings
from tests.appmax_server import (
    APP_CLIENT_ID,
    APP_CLIENT_SECRET,
    APP_UUID,
    EXTERNAL_KEY,
    MERCHANT_CLIENT_ID,
    MERCHANT_CLIENT_SECRET,
    FakeAppmaxServer,
)


@pytest.fixture
def appmax():
    server = FakeAppmaxServer()

    yield server

    server.stop()


@pytest.fixture
def shop(secured_settings, appmax, tmp_path):
    """An application that can actually take money.

    The credential pairs are the ones the fake server was built to accept; the
    payments tests use the same, and inventing new ones only produces a very
    confusing 401.
    """
    from app import create_app

    settings = Settings(
        profile=secured_settings.profile,
        database_url=secured_settings.database_url,
        output=secured_settings.output,
        frontend=secured_settings.frontend,
        secret_key='test-secret',
        background=False,
        oidc_provider_names=('fake',),
        oidc_redirect_base='http://localhost:5000',
        credits_enabled=True,
        appmax_auth_base=appmax.url,
        appmax_api_base=appmax.url,
        appmax_app_id=APP_UUID,
        appmax_app_client_id=APP_CLIENT_ID,
        appmax_app_client_secret=APP_CLIENT_SECRET,
        appmax_client_id=MERCHANT_CLIENT_ID,
        appmax_client_secret=MERCHANT_CLIENT_SECRET,
        appmax_external_key=EXTERNAL_KEY,
        appmax_installation=tmp_path / 'appmax-installation.json',
    )

    return create_app(settings)


@pytest.fixture
def buyer(shop, sign_in):
    client = shop.test_client()
    sign_in(client, email='person@example.com')

    return client


def balance(client) -> int:
    return client.get('/api/credits').get_json()['balance']


class TestOpeningACheckout:
    def test_the_answer_is_a_url_and_no_credits(self, buyer, post):
        before = balance(buyer)

        body = post(buyer, '/api/credits/purchase', json={'plan': 'search'}).get_json()

        assert body['status'] == 'awaiting_payment'
        assert body['checkout_url'].startswith('http')
        assert balance(buyer) == before, 'nothing is granted before the money arrives'

    def test_the_provider_is_asked_for_the_right_amount(self, buyer, post, appmax):
        post(buyer, '/api/credits/purchase', json={'plan': 'search'})

        sent = appmax.recording.to('/v1/payment-link')[-1].body
        assert sent['value'] == 5990
        assert '50 créditos' in sent['name']


class TestSettling:
    def start(self, client, post, plan='search'):
        return post(client, '/api/credits/purchase', json={'plan': plan}).get_json()

    def test_a_paid_order_grants_the_plan(self, shop, buyer, post, appmax):
        self.start(buyer, post)
        before = balance(buyer)
        appmax.shapes['/v1/orders/113'] = {'data': {'order': {
            'id': 113, 'status': 'aprovado', 'total': '59.90',
            'customer': {'email': 'person@example.com'},
        }}}

        granted = shop.extensions['resume_services'].purchases.settle(113)

        assert granted is True
        assert balance(buyer) == before + 50

    def test_the_order_is_re_read_rather_than_believed(self, shop, buyer, post, appmax):
        # The webhook payload is unsigned; anyone who learns the URL can post to
        # it. What makes an event true is Appmax agreeing when asked.
        self.start(buyer, post)
        appmax.shapes['/v1/orders/113'] = {'data': {'order': {
            'id': 113, 'status': 'aprovado', 'total': '59.90',
            'customer': {'email': 'person@example.com'},
        }}}

        shop.extensions['resume_services'].purchases.settle(113)

        assert appmax.recording.to('/v1/orders/113'), 'the order was fetched'

    def test_an_unpaid_order_grants_nothing(self, shop, buyer, post, appmax):
        self.start(buyer, post)
        before = balance(buyer)
        appmax.shapes['/v1/orders/113'] = {'data': {'order': {
            'id': 113, 'status': 'pendente', 'total': '59.90',
            'customer': {'email': 'person@example.com'},
        }}}

        assert shop.extensions['resume_services'].purchases.settle(113) is False
        assert balance(buyer) == before

    def test_the_same_order_is_never_granted_twice(self, shop, buyer, post, appmax):
        # Webhooks are retried, sometimes enthusiastically.
        self.start(buyer, post)
        appmax.shapes['/v1/orders/113'] = {'data': {'order': {
            'id': 113, 'status': 'aprovado', 'total': '59.90',
            'customer': {'email': 'person@example.com'},
        }}}
        purchases = shop.extensions['resume_services'].purchases

        purchases.settle(113)
        after_first = balance(buyer)
        purchases.settle(113)

        assert balance(buyer) == after_first

    def test_a_payment_nobody_is_waiting_for_grants_nothing(self, shop, buyer, post, appmax):
        # Paid, and no purchase matches it. Granting on a hunch is how somebody
        # gets credits they did not buy.
        before = balance(buyer)
        appmax.shapes['/v1/orders/900'] = {'data': {'order': {
            'id': 900, 'status': 'aprovado', 'total': '59.90',
            'customer': {'email': 'stranger@example.com'},
        }}}

        assert shop.extensions['resume_services'].purchases.settle(900) is False
        assert balance(buyer) == before

    def test_an_order_that_cannot_be_read_grants_nothing(self, shop, buyer, post):
        assert shop.extensions['resume_services'].purchases.settle('not-a-number') is False

    def test_the_webhook_answers_200_either_way(self, shop):
        # Its only job is to say 200: anything else invites a retry storm.
        answer = shop.test_client().post('/appmax/webhook', json={'event': 'order_paid'})

        assert answer.status_code in (200, 202)
