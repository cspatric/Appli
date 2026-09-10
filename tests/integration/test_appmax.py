"""The Appmax adapter and the two routes Appmax calls back on.

What is checked here is the wire and the boundary: which host the token comes
from, that it is reused, that the two credential pairs stay apart, which status
becomes which error, and that the health check answers the exact shape the
installation refuses to proceed without.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app import create_app
from app.config import Settings
from app.domain.errors import PaymentFailed, PaymentUnavailable
from app.infrastructure.payments.appmax import AppmaxClient

from ..appmax_server import (
    APP_CLIENT_ID,
    APP_CLIENT_SECRET,
    APP_UUID,
    EXTERNAL_KEY,
    MERCHANT_CLIENT_ID,
    MERCHANT_CLIENT_SECRET,
    FakeAppmaxServer,
)


@pytest.fixture
def appmax() -> Iterator[FakeAppmaxServer]:
    server = FakeAppmaxServer()

    yield server

    server.stop()


@pytest.fixture
def paid_settings(
    tmp_path: Path, profile_path: Path, appmax: FakeAppmaxServer, database_url: str,
) -> Settings:
    """Settings with a fully installed Appmax: both credential pairs present."""
    return Settings(
        profile=profile_path,
        database_url=database_url,
        output=tmp_path / 'compilations',
        frontend=tmp_path / 'no-build',
        secret_key='test-secret',
        background=False,
        oidc_provider_names=(),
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


@pytest.fixture
def gateway(paid_settings: Settings) -> AppmaxClient:
    return AppmaxClient(paid_settings)


def test_disabled_until_the_merchant_pair_is_configured(settings: Settings) -> None:
    """Nothing about a resume requires a payment gateway to exist."""
    assert AppmaxClient(settings).is_available() is False
    assert settings.payments_enabled is False
    assert settings.appmax_installable is False


def test_environment_picks_the_hostnames(monkeypatch: Any) -> None:
    monkeypatch.setenv('APPMAX_ENVIRONMENT', 'production')
    production = Settings()

    monkeypatch.setenv('APPMAX_ENVIRONMENT', 'sandbox')
    sandbox = Settings()

    assert production.appmax_auth_base == 'https://auth.appmax.com.br'
    assert production.appmax_api_base == 'https://api.appmax.com.br'
    assert production.appmax_sandbox is False
    assert sandbox.appmax_auth_base == 'https://auth.sandboxappmax.com.br'
    assert sandbox.appmax_api_base == 'https://api.sandboxappmax.com.br'


def test_checkout_mints_one_token_and_reuses_it(
    gateway: AppmaxClient, appmax: FakeAppmaxServer
) -> None:
    """A customer, an order and a Pix are three calls behind one bearer."""
    customer_id = gateway.create_customer(
        first_name='Junior',
        last_name='Almeida',
        email='junior@example.com',
        phone='51983655100',
        ip='203.0.113.7',
    )
    order_id = gateway.create_order(
        customer_id=customer_id,
        products=[{'sku': 'resume-1', 'name': 'Currículo', 'quantity': 1, 'unit_value': 990}],
    )
    charge = gateway.pay_with_pix(order_id, document_number='25226493029')

    assert (customer_id, order_id) == (29, 113)
    assert charge.emv.startswith('00020101')
    assert charge.expires_at == '2026-09-08 05:34:30'

    # One token for three calls: the cache is what keeps a checkout off the
    # 5 req/s ceiling.
    assert appmax.tokens_issued == 1
    assert appmax.recording.paths == [
        '/oauth2/token', '/v1/customers', '/v1/orders', '/v1/payments/pix',
    ]

    # And it was the merchant pair, on the auth host, as a form.
    token_call = appmax.recording.to('/oauth2/token')[0]
    assert token_call.body['client_id'] == [MERCHANT_CLIENT_ID]
    assert token_call.body['grant_type'] == ['client_credentials']
    assert appmax.recording.to('/v1/orders')[0].headers['Authorization'] == 'Bearer merchant-token-1'


def test_an_expiring_token_is_minted_again(gateway: AppmaxClient, appmax: FakeAppmaxServer) -> None:
    """A bearer inside the renewal margin is not worth spending a call on.

    ``expires_in`` below the margin means every token is already too old to
    reuse, which is the shape of the bug this guards: a cached token used a
    second after it expired answers 401 mid-checkout.
    """
    appmax.expires_in = 30

    gateway.order(113)
    gateway.order(113)

    assert appmax.tokens_issued == 2


def test_the_installation_flow_uses_the_app_pair(
    gateway: AppmaxClient, appmax: FakeAppmaxServer
) -> None:
    """The app credentials install; the merchant credentials charge."""
    hash_token = gateway.authorize_installation(
        external_key=EXTERNAL_KEY,
        url_callback='https://resume.example.com/appmax/installed',
        domain_name='resume.example.com',
    )
    client_id, client_secret = gateway.merchant_credentials(hash_token)

    assert hash_token == 'authorization-hash'
    assert (client_id, client_secret) == (MERCHANT_CLIENT_ID, MERCHANT_CLIENT_SECRET)

    authorize = appmax.recording.to('/app/authorize')[0]
    assert authorize.body['app_id'] == APP_UUID
    assert authorize.headers['Authorization'] == 'Bearer app-token-1'


def test_a_refusal_and_an_outage_are_different_failures(
    gateway: AppmaxClient, appmax: FakeAppmaxServer
) -> None:
    """One of these is worth retrying and the other is not.

    Sandbox answers 503 on its own schedule, and a buyer waiting on a QR code
    should be asked to try again rather than told the payment was refused.
    """
    appmax.statuses = [422]

    with pytest.raises(PaymentFailed) as refused:
        gateway.create_order(customer_id=29, products=[])

    assert refused.value.transient is False

    appmax.statuses = [503]

    with pytest.raises(PaymentUnavailable) as outage:
        gateway.create_order(customer_id=29, products=[])

    assert outage.value.transient is True


def test_a_2xx_in_an_unknown_shape_is_a_failure(
    gateway: AppmaxClient, appmax: FakeAppmaxServer
) -> None:
    """An order id of ``None`` would only surface when the buyer asks for their PDF."""
    appmax.shapes['/v1/orders'] = {'data': {'created': True}}

    with pytest.raises(PaymentFailed, match='order'):
        gateway.create_order(customer_id=29, products=[{'sku': 'x', 'name': 'x', 'quantity': 1}])


def test_a_payment_link_below_the_floor_never_leaves_the_process(
    gateway: AppmaxClient, appmax: FakeAppmaxServer
) -> None:
    """Appmax refuses under 500 cents, so there is nothing to gain by asking."""
    with pytest.raises(PaymentFailed, match='500'):
        gateway.create_payment_link(name='Currículo', description='PDF', value=299)

    assert appmax.recording.calls == []

    link = gateway.create_payment_link(name='Currículo', description='PDF', value=990)
    assert link['checkout_url'] == 'https://pay.appmax.com.br/abc123'


def test_bad_credentials_do_not_reach_the_log(gateway: AppmaxClient, appmax: FakeAppmaxServer) -> None:
    """A token refusal is reported without echoing what was posted."""
    settings = AppmaxClient(Settings(
        appmax_auth_base=appmax.url,
        appmax_api_base=appmax.url,
        appmax_client_id='wrong',
        appmax_client_secret='also-wrong',
    ))

    with pytest.raises(PaymentFailed) as error:
        settings.order(113)

    assert 'also-wrong' not in str(error.value)
    assert '401' in str(error.value)


# --- The routes Appmax calls -------------------------------------------------


@pytest.fixture
def paid_client(paid_settings: Settings) -> Any:
    application = create_app(paid_settings)
    application.config['TESTING'] = True

    return application.test_client()


def test_the_health_check_answers_a_fresh_uuid(paid_client: Any, paid_settings: Settings) -> None:
    """This exact shape is what ``/app/client/generate`` will not proceed without."""
    first = paid_client.post('/appmax/validate', json={'app_id': 699, 'external_key': EXTERNAL_KEY})
    second = paid_client.post('/appmax/validate', json={'app_id': 699})

    assert first.status_code == 200
    assert uuid.UUID(first.json['external_id'])
    # Appmax requires a new value per installation, and the previous one stops
    # being valid. Answering the same id twice would silently keep a stale
    # installation alive.
    assert first.json['external_id'] != second.json['external_id']

    stored = json.loads(paid_settings.appmax_installation.read_text())
    assert stored['external_id'] == second.json['external_id']
    assert stored['history'][0]['external_id'] == first.json['external_id']
    assert paid_client.get('/appmax/installation').json['external_id'] == second.json['external_id']


def test_a_webhook_for_another_integration_is_not_acted_on(paid_client: Any) -> None:
    ours = paid_client.post('/appmax/webhook', json={
        'event': 'order_paid',
        'event_type': 'order',
        'app_id': APP_UUID,
        'external_key': EXTERNAL_KEY,
        'data': {'id': 113},
    })
    theirs = paid_client.post('/appmax/webhook', json={
        'event': 'order_paid',
        'event_type': 'order',
        'app_id': 'somebody-elses-app',
        'external_key': 'somebody-elses-store',
        'data': {'id': 113},
    })

    assert ours.status_code == 200
    assert theirs.status_code == 202


def test_both_spellings_of_each_url_answer(paid_client: Any) -> None:
    """The panel prefills one name and the docs use another.

    `/appmax/health` and `/appmax/webhooks` are what the installation form
    suggests; `/appmax/validate` and `/appmax/webhook` are what the reference
    calls them. Whichever gets typed into that form has to work: a 404 on the
    validation URL aborts the whole installation with a 500 that says nothing
    about a path.
    """
    minted = paid_client.post('/appmax/health', json={'app_id': 699})
    delivered = paid_client.post('/appmax/webhooks', json={
        'event': 'order_paid',
        'event_type': 'order',
        'app_id': APP_UUID,
        'external_key': EXTERNAL_KEY,
        'data': {'id': 113},
    })

    assert minted.status_code == 200
    assert uuid.UUID(minted.json['external_id'])
    assert delivered.status_code == 200


def test_the_urls_answer_before_the_app_exists_in_the_panel(
    tmp_path: Path, profile_path: Path, database_url: str
) -> None:
    """An ordering problem, and the reason the gate is not the app credentials.

    Pasting these URLs into Appmax's form is what creates the app; the
    credentials only exist afterwards. Gated on them, the validation URL is a
    404 at exactly the moment it has to be a 200.

    ``APPMAX_EXTERNAL_KEY`` is enough, and it is a name this deployment picks
    for itself rather than one the panel hands out.
    """
    from app import create_app

    settings = Settings(
        profile=profile_path,
        database_url=database_url,
        output=tmp_path / 'compilations',
        frontend=tmp_path / 'no-build',
        secret_key='test-secret',
        background=False,
        oidc_provider_names=(),
        credits_enabled=None,
        bedrock_api_key='',
        gemini_api_key='',
        pinecone_api_key='',
        otlp_endpoint='',
        appmax_external_key='appli',
        appmax_installation=tmp_path / 'appmax-installation.json',
    )
    application = create_app(settings)
    application.config['TESTING'] = True

    assert settings.appmax_installable is False
    assert settings.appmax_configured is True
    assert application.test_client().post('/appmax/health', json={'app_id': 1}).status_code == 200


def test_the_appmax_routes_stay_unpublished_when_nothing_is_configured(anonymous: Any) -> None:
    """A deployment that sells nothing does not mint identifiers for strangers.

    Asked without a session, because these are the two routes a payment
    provider calls and a provider has no cookie. A signed-in client gets 403
    from the CSRF check before routing ever happens, which would make this pass
    or fail for a reason that has nothing to do with what it is asking.
    """
    # 404 or 405: the SPA's catch-all owns every unclaimed path now and answers
    # a browser's GET, so a POST to one gets "method not allowed" rather than
    # "no such thing". Either way the blueprint is not registered, which is
    # what is being asserted -- the distinction belongs to the catch-all.
    assert anonymous.post('/appmax/validate', json={}).status_code in (404, 405)
    assert anonymous.post('/appmax/webhook', json={}).status_code in (404, 405)
