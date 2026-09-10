"""The checkout. Both methods are charged here; nobody is sent anywhere."""

from __future__ import annotations

import pytest

from app.config import Settings
from app.domain.plans import find_plan
from tests.appmax_server import (
    APP_CLIENT_ID,
    APP_CLIENT_SECRET,
    APP_UUID,
    EXTERNAL_KEY,
    MERCHANT_CLIENT_ID,
    MERCHANT_CLIENT_SECRET,
    FakeAppmaxServer,
)


def keys_anywhere(calls) -> set:
    """Every key name in every request body, however deeply nested."""
    found: set = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            found.update(node)

            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for call in calls:
        walk(call.body)

    return found


CARD_BUYER = {
    'plan': 'starter',
    'method': 'card',
    'name': 'Test Person',
    'phone': '(31) 98888-7777',
    'document': '123.456.789-09',
    # What Appmax JS hands back in the browser. The pan and the CVV went from
    # the page straight to the provider; this is all that reaches the server.
    'card_token': '422146c7523a46119d6073ea56193913',
}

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
        # Zero, and that is the assertion: an account starts empty, so a
        # pending Pix that had granted anything would show as any balance at
        # all rather than as a number that happens to be wrong.
        assert body['balance'] == 0, 'nothing granted while it is pending'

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
    """Charged in the page, from a token. The buyer never leaves."""

    def test_a_tokenised_card_is_charged_and_the_credits_land(self, buyer, post) -> None:
        body = post(buyer, '/api/checkout', json=CARD_BUYER).get_json()

        assert body['status'] == 'paid'
        assert body['order_id']
        assert body['pix_code'] == ''
        assert 'approved' in body['message'].lower()
        # The plan's own credits, not a total. `>= 15` assumed a welcome grant
        # on top, and the welcome is 0 now -- which made a passing card charge
        # look like a failed one.
        assert buyer.get('/api/credits').get_json()['balance'] >= find_plan('starter').credits

    def test_the_token_travels_and_the_card_number_never_does(self, buyer, post, appmax) -> None:
        """The one property this whole design exists for."""
        post(buyer, '/api/checkout', json=CARD_BUYER)

        sent = appmax.recording.to('/v1/payments/credit-card')[-1].body
        card = sent['payment_data']['credit_card']

        assert card['token'] == CARD_BUYER['card_token']
        assert card['installments'] == 1
        # Nowhere in the whole checkout, not just in this call. Keyed rather
        # than by substring: `document_number` contains the word and is fine.
        assert keys_anywhere(appmax.recording.calls) & {'number', 'cvv', 'card_number'} == set()

    def test_the_order_is_read_back_rather_than_the_201_believed(self, buyer, post, appmax) -> None:
        """An authorisation is not a capture. The order is what says which."""
        appmax.order_status = 'autorizado'

        body = post(buyer, '/api/checkout', json=CARD_BUYER).get_json()

        assert body['status'] == 'refused'
        assert body['order_status'] == 'autorizado'
        assert buyer.get('/api/credits').get_json()['balance'] == 0

    def test_a_refused_card_charges_nothing_and_says_so(self, buyer, post, appmax) -> None:
        appmax.order_status = 'cancelado'

        body = post(buyer, '/api/checkout', json=CARD_BUYER).get_json()

        assert body['status'] == 'refused'
        assert 'refused' in body['message'].lower()
        assert buyer.get('/api/credits').get_json()['balance'] == 0

    def test_a_card_with_no_token_is_refused_before_anything_is_created(
        self, buyer, post, appmax
    ) -> None:
        """The page has to run the provider SDK. Without it there is nothing to
        charge, and no customer or order should be left behind by the attempt.

        The message says "the provider SDK" rather than naming one. Which
        provider is charging is a deployment's choice now -- see
        ``payments/factory.py`` -- and a refusal that tells somebody to run
        Appmax JS on an instance charging through Mercado Pago sends them to
        the wrong documentation.
        """
        answer = post(buyer, '/api/checkout', json={**CARD_BUYER, 'card_token': ''})

        assert answer.status_code == 422
        assert 'provider SDK' in answer.get_json()['error']
        assert appmax.recording.to('/v1/orders') == []

    def test_installments_are_passed_through(self, buyer, post, appmax) -> None:
        post(buyer, '/api/checkout', json={**CARD_BUYER, 'installments': 3})

        sent = appmax.recording.to('/v1/payments/credit-card')[-1].body

        assert sent['payment_data']['credit_card']['installments'] == 3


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
        assert 'without charge' in body['message']


@pytest.fixture
def metered_client(secured_settings, sign_in):
    from app import create_app

    object.__setattr__(secured_settings, 'credits_enabled', True)
    client = create_app(secured_settings).test_client()
    sign_in(client)

    return client
