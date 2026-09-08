"""The checkout: Pix charged here, card sent to the provider's page."""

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

PIX_BUYER = {
    'plan': 'search',
    'method': 'pix',
    'name': 'Test Person',
    'phone': '(31) 98888-7777',
    'document': '123.456.789-09',
}


@pytest.fixture
def appmax():
    server = FakeAppmaxServer()

    yield server

    server.stop()


@pytest.fixture
def shop(secured_settings, appmax, tmp_path):
    from app import create_app

    return create_app(Settings(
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
    ))


@pytest.fixture
def buyer(shop, sign_in):
    client = shop.test_client()
    sign_in(client, email='person@example.com')

    return client


def balance(client) -> int:
    return client.get('/api/credits').get_json()['balance']


class TestPix:
    def test_the_qr_code_comes_back_on_the_page(self, buyer, post):
        # Nothing sensitive passes through here — a Pix charge is a string and
        # an image — so there is no reason to send anybody elsewhere.
        body = post(buyer, '/api/checkout', json=PIX_BUYER).get_json()

        assert body['status'] == 'pix_pending'
        assert body['pix_qrcode']
        assert body['pix_code'].startswith('00020101')
        assert body['order_id']

    def test_nothing_is_granted_before_the_money(self, buyer, post):
        before = balance(buyer)

        post(buyer, '/api/checkout', json=PIX_BUYER)

        assert balance(buyer) == before

    def test_the_buyer_reaches_the_provider_as_the_provider_wants_them(self, buyer, post, appmax):
        post(buyer, '/api/checkout', json=PIX_BUYER)

        customer = appmax.recording.to('/v1/customers')[-1].body
        assert customer['first_name'] == 'Test'
        assert customer['last_name'] == 'Person'
        assert customer['phone'] == '31988887777', 'punctuation stripped'
        assert customer['document_number'] == '12345678909'
        assert customer['ip'], 'the fraud score needs the buyer address'

    def test_the_order_carries_the_price_in_cents(self, buyer, post, appmax):
        post(buyer, '/api/checkout', json=PIX_BUYER)

        order = appmax.recording.to('/v1/orders')[-1].body
        assert order['products_value'] == 5990

    def test_a_pix_without_a_cpf_is_refused_before_the_provider_sees_it(self, buyer, post):
        answer = post(buyer, '/api/checkout', json={**PIX_BUYER, 'document': ''})

        assert answer.status_code == 422
        assert 'CPF' in answer.get_json()['error']

    def test_polling_says_it_is_still_waiting(self, buyer, post, appmax):
        started = post(buyer, '/api/checkout', json=PIX_BUYER).get_json()
        appmax.shapes[f"/v1/orders/{started['order_id']}"] = {'data': {'order': {
            'id': int(started['order_id']), 'status': 'pendente', 'total': '59.90',
        }}}

        body = buyer.get(f"/api/checkout/{started['purchase_id']}").get_json()

        assert body['status'] == 'awaiting_payment'
        assert body['balance'] == 3, 'nothing granted while it is pending'

    def test_and_grants_the_credits_once_the_provider_says_paid(self, buyer, post, appmax):
        started = post(buyer, '/api/checkout', json=PIX_BUYER).get_json()
        before = balance(buyer)
        appmax.shapes[f"/v1/orders/{started['order_id']}"] = {'data': {'order': {
            'id': int(started['order_id']), 'status': 'aprovado', 'total': '59.90',
        }}}

        body = buyer.get(f"/api/checkout/{started['purchase_id']}").get_json()

        assert body['status'] == 'paid'
        assert body['balance'] == before + 50

    def test_polling_twice_does_not_pay_twice(self, buyer, post, appmax):
        started = post(buyer, '/api/checkout', json=PIX_BUYER).get_json()
        appmax.shapes[f"/v1/orders/{started['order_id']}"] = {'data': {'order': {
            'id': int(started['order_id']), 'status': 'aprovado', 'total': '59.90',
        }}}

        first = buyer.get(f"/api/checkout/{started['purchase_id']}").get_json()['balance']
        second = buyer.get(f"/api/checkout/{started['purchase_id']}").get_json()['balance']

        assert first == second

    def test_a_webhook_and_a_poll_racing_pay_out_once(self, shop, buyer, post, appmax):
        # Both paths reach the same UPDATE, and whoever changes the row grants.
        started = post(buyer, '/api/checkout', json=PIX_BUYER).get_json()
        appmax.shapes[f"/v1/orders/{started['order_id']}"] = {'data': {'order': {
            'id': int(started['order_id']), 'status': 'aprovado', 'total': '59.90',
        }}}
        before = balance(buyer)

        shop.extensions['resume_services'].purchases.settle(started['order_id'])
        buyer.get(f"/api/checkout/{started['purchase_id']}")

        assert balance(buyer) == before + 50

    def test_somebody_elses_purchase_is_not_visible(self, shop, buyer, post, sign_in):
        started = post(buyer, '/api/checkout', json=PIX_BUYER).get_json()

        stranger = shop.test_client()
        sign_in(stranger, subject='sub-other', email='other@example.com')

        assert stranger.get(f"/api/checkout/{started['purchase_id']}").get_json()['status'] == 'unknown'


class TestCard:
    def test_it_answers_with_the_hosted_page(self, buyer, post):
        # Taking a card number here would put this server in PCI scope to sell
        # a PDF.
        body = post(buyer, '/api/checkout', json={'plan': 'starter', 'method': 'card'}).get_json()

        assert body['status'] == 'redirect'
        assert body['checkout_url'].startswith('http')
        assert body['pix_code'] == ''

    def test_the_link_offers_card_and_boleto(self, buyer, post, appmax):
        post(buyer, '/api/checkout', json={'plan': 'starter', 'method': 'card'})

        sent = appmax.recording.to('/v1/payment-link')[-1].body
        assert sent['payments'] == ['credit-card', 'boleto']
        assert sent['value'] == 2490

    def test_the_message_says_where_the_card_goes(self, buyer, post):
        body = post(buyer, '/api/checkout', json={'plan': 'starter', 'method': 'card'}).get_json()

        assert 'não passa por aqui' in body['message']


class TestRefusals:
    def test_a_plan_that_cannot_be_bought(self, buyer, post):
        assert post(buyer, '/api/checkout', json={'plan': 'free'}).status_code == 404

    def test_an_unknown_method(self, buyer, post):
        answer = post(buyer, '/api/checkout', json={**PIX_BUYER, 'method': 'bitcoin'})

        assert answer.status_code == 422

    def test_checking_out_needs_a_session(self, shop):
        assert shop.test_client().post('/api/checkout', json=PIX_BUYER).status_code == 401


class TestWithoutAProvider:
    def test_both_methods_fulfil_and_say_nothing_was_charged(self, metered_client, post):
        body = post(metered_client, '/api/checkout', json=PIX_BUYER).get_json()

        assert body['status'] == 'fulfilled'
        assert 'sem cobrança' in body['message']


@pytest.fixture
def metered_client(secured_settings, sign_in):
    from app import create_app

    object.__setattr__(secured_settings, 'credits_enabled', True)
    client = create_app(secured_settings).test_client()
    sign_in(client)

    return client
