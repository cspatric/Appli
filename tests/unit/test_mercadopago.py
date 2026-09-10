"""The three things about this adapter that lose money when they are wrong.

The rest of it is a JSON body posted at a documented endpoint, and a test that
asserts the body has the keys the code just put in it proves nothing. What is
tested here is where the reasoning is:

**Cents to reais**, because it is the one place a float touches money and
because a wrong answer here charges the wrong amount and nobody notices until
somebody reads a statement.

**Their status vocabulary to ours**, because ``authorized`` is not ``paid`` and
treating it as such gives away a resume for a hold that can be released.

**Never charging twice**, because retrying is normal -- a nervous buyer, a
timeout that was actually delivered -- and the idempotency key is the only
thing standing between that and a double charge.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.config import Settings
from app.domain.errors import PaymentFailed, PaymentUnavailable
from app.domain.payments import Buyer, CardPayment
from app.infrastructure.payments.mercadopago import MercadoPagoClient

BUYER = Buyer(
    name='Ana Paula Souza',
    email='ana@example.com',
    phone='(11) 98888-7777',
    document='123.456.789-09',
    ip='203.0.113.9',
)


def client(**overrides: Any) -> MercadoPagoClient:
    base = {'mercadopago_access_token': 'TEST-token', 'mercadopago_public_key': 'TEST-key'}
    base.update(overrides)

    return MercadoPagoClient(Settings(**base))  # type: ignore[arg-type]


class Wire:
    """Records what was sent and answers with what it was given."""

    def __init__(self, *answers: dict[str, Any], status: int = 200) -> None:
        self.answers = list(answers)
        self.status = status
        self.sent: list[dict[str, Any]] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> Any:
        self.sent.append({'method': method, 'url': url, **kwargs})

        return _Response(self.answers.pop(0) if self.answers else {}, self.status)


class _Response:
    def __init__(self, payload: dict[str, Any], status: int) -> None:
        self._payload = payload
        self.status_code = status
        self.text = str(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


APPROVED = {'id': 99, 'status': 'approved', 'status_detail': 'accredited'}
PIX = {
    'id': 77,
    'status': 'pending',
    'point_of_interaction': {
        'transaction_data': {'qr_code': '000201...br.gov.bcb.pix', 'qr_code_base64': 'aGk='},
    },
    'date_of_expiration': '2026-09-10T12:00:00.000-03:00',
}


class TestTurningCentsIntoReais:
    """The one place a float touches money."""

    @pytest.mark.parametrize(
        ('cents', 'reais'),
        [(2990, 29.90), (100, 1.0), (1, 0.01), (99999, 999.99), (2895, 28.95)],
    )
    def test_the_amount_is_exact(self, monkeypatch: Any, cents: int, reais: float) -> None:
        """`2990 / 100` in binary floating point is 29.900000000000002."""
        wire = Wire(APPROVED)
        monkeypatch.setattr('httpx.request', wire)

        client().charge_card(
            buyer=BUYER, cents=cents, description='x', reference='r',
            card=CardPayment(token='tok'),
        )

        assert wire.sent[0]['json']['transaction_amount'] == reais

    @pytest.mark.parametrize('cents', [0, -1, -2990])
    def test_a_charge_for_nothing_is_refused_before_it_is_sent(self, cents: int) -> None:
        """A zero-real payment is accepted by the API and settles nothing."""
        with pytest.raises(PaymentFailed):
            client().charge_pix(buyer=BUYER, cents=cents, description='x', reference='r')

    def test_a_float_number_of_cents_is_refused(self) -> None:
        """`29.9` cents is somebody's rounding error arriving as an argument."""
        with pytest.raises(PaymentFailed):
            client().charge_pix(
                buyer=BUYER, cents=29.9, description='x', reference='r',  # type: ignore[arg-type]
            )


class TestReadingTheirVerdict:
    @pytest.mark.parametrize(
        ('status', 'settlement'),
        [
            ('approved', 'paid'),
            ('rejected', 'refused'),
            ('cancelled', 'refused'),
            ('refunded', 'refused'),
            ('charged_back', 'refused'),
            ('in_process', 'pending'),
            ('pending', 'pending'),
        ],
    )
    def test_each_word_maps_to_one_of_three(
        self, monkeypatch: Any, status: str, settlement: str
    ) -> None:
        monkeypatch.setattr('httpx.request', Wire({'id': 1, 'status': status}))

        assert client().read('1').settlement == settlement

    def test_an_authorisation_is_not_a_payment(self, monkeypatch: Any) -> None:
        """A hold can be released. Granting credits for one gives the product away."""
        monkeypatch.setattr('httpx.request', Wire({'id': 1, 'status': 'authorized'}))

        assert client().read('1').settlement == 'pending'

    def test_a_word_nobody_here_knows_is_pending(self, monkeypatch: Any) -> None:
        """Not paid and not refused: the poll asks again rather than guessing."""
        monkeypatch.setattr('httpx.request', Wire({'id': 1, 'status': 'quantum_superposition'}))

        assert client().read('1').settlement == 'pending'

    def test_our_own_reference_comes_back_with_it(self, monkeypatch: Any) -> None:
        """What lets a webhook find the purchase exactly rather than by guesswork."""
        monkeypatch.setattr(
            'httpx.request',
            Wire({'id': 1, 'status': 'approved', 'external_reference': 'the-uuid'}),
        )

        assert client().read('1').external == 'the-uuid'


class TestNotChargingTwice:
    def test_the_same_purchase_sends_the_same_idempotency_key(self, monkeypatch: Any) -> None:
        """Mercado Pago replays its first answer for a key it has seen."""
        wire = Wire(APPROVED, APPROVED)
        monkeypatch.setattr('httpx.request', wire)
        card = CardPayment(token='tok')

        for _ in range(2):
            client().charge_card(
                buyer=BUYER, cents=2990, description='x', reference='same-purchase', card=card
            )

        first, second = (sent['headers']['X-Idempotency-Key'] for sent in wire.sent)

        assert first == second

    def test_two_purchases_do_not_share_one(self, monkeypatch: Any) -> None:
        """The opposite failure: one key for everything settles only the first."""
        wire = Wire(APPROVED, APPROVED)
        monkeypatch.setattr('httpx.request', wire)

        for reference in ('purchase-a', 'purchase-b'):
            client().charge_card(
                buyer=BUYER, cents=2990, description='x', reference=reference,
                card=CardPayment(token='tok'),
            )

        first, second = (sent['headers']['X-Idempotency-Key'] for sent in wire.sent)

        assert first != second

    def test_a_pix_and_a_card_for_one_purchase_are_different_charges(
        self, monkeypatch: Any
    ) -> None:
        """Somebody who tries a card, is refused, and then pays by Pix."""
        wire = Wire(APPROVED, PIX)
        monkeypatch.setattr('httpx.request', wire)

        client().charge_card(
            buyer=BUYER, cents=2990, description='x', reference='one',
            card=CardPayment(token='tok'),
        )
        client().charge_pix(buyer=BUYER, cents=2990, description='x', reference='one')

        card, pix = (sent['headers']['X-Idempotency-Key'] for sent in wire.sent)

        assert card != pix


class TestWhatIsSent:
    def test_a_card_is_only_ever_a_token(self, monkeypatch: Any) -> None:
        wire = Wire(APPROVED)
        monkeypatch.setattr('httpx.request', wire)

        client().charge_card(
            buyer=BUYER, cents=2990, description='x', reference='r',
            card=CardPayment(token='tok', installments=3, method='master', issuer='24'),
        )

        body = wire.sent[0]['json']

        assert body['token'] == 'tok'
        assert body['installments'] == 3
        assert body['payment_method_id'] == 'master'
        assert body['issuer_id'] == '24'
        assert not {'card_number', 'security_code', 'cvv', 'pan'} & set(body)

    def test_an_untokenised_card_never_reaches_the_wire(self, monkeypatch: Any) -> None:
        wire = Wire(APPROVED)
        monkeypatch.setattr('httpx.request', wire)

        with pytest.raises(PaymentFailed):
            client().charge_card(
                buyer=BUYER, cents=2990, description='x', reference='r',
                card=CardPayment(token='   '),
            )

        assert wire.sent == []

    def test_a_brand_the_page_did_not_identify_is_omitted_not_blanked(
        self, monkeypatch: Any
    ) -> None:
        """An empty `payment_method_id` is a validation error, not a default."""
        wire = Wire(APPROVED)
        monkeypatch.setattr('httpx.request', wire)

        client().charge_card(
            buyer=BUYER, cents=2990, description='x', reference='r',
            card=CardPayment(token='tok'),
        )

        assert 'payment_method_id' not in wire.sent[0]['json']
        assert 'issuer_id' not in wire.sent[0]['json']

    def test_the_document_is_labelled_by_its_length(self, monkeypatch: Any) -> None:
        wire = Wire(PIX, PIX)
        monkeypatch.setattr('httpx.request', wire)

        client().charge_pix(buyer=BUYER, cents=2990, description='x', reference='r')
        company = Buyer(name='Loja', email='l@example.com', document='12.345.678/0001-95')
        client().charge_pix(buyer=company, cents=2990, description='x', reference='r')

        assert wire.sent[0]['json']['payer']['identification'] == {
            'type': 'CPF', 'number': '12345678909',
        }
        assert wire.sent[1]['json']['payer']['identification']['type'] == 'CNPJ'

    def test_our_purchase_id_travels_with_the_charge(self, monkeypatch: Any) -> None:
        """So the webhook names the row instead of a buyer and an amount."""
        wire = Wire(PIX)
        monkeypatch.setattr('httpx.request', wire)

        client().charge_pix(buyer=BUYER, cents=2990, description='x', reference='the-uuid')

        assert wire.sent[0]['json']['external_reference'] == 'the-uuid'


class TestWhenItGoesWrong:
    def test_a_pix_with_no_payment_code_is_a_failure_not_an_empty_box(
        self, monkeypatch: Any
    ) -> None:
        """Nobody on a desktop banking app can pay a QR code they cannot copy."""
        monkeypatch.setattr('httpx.request', Wire({'id': 1, 'status': 'pending'}))

        with pytest.raises(PaymentFailed, match='no payment code'):
            client().charge_pix(buyer=BUYER, cents=2990, description='x', reference='r')

    @pytest.mark.parametrize('status', [429, 500, 502, 503, 504])
    def test_a_bad_minute_is_retryable_and_says_so(self, monkeypatch: Any, status: int) -> None:
        """A buyer waiting on a QR code is told to try again, not that they were refused."""
        monkeypatch.setattr('httpx.request', Wire({}, status=status))

        with pytest.raises(PaymentUnavailable):
            client().charge_pix(buyer=BUYER, cents=2990, description='x', reference='r')

    def test_a_refusal_is_not_retryable(self, monkeypatch: Any) -> None:
        monkeypatch.setattr(
            'httpx.request',
            Wire({'message': 'invalid card_token_id'}, status=400),
        )

        with pytest.raises(PaymentFailed) as raised:
            client().charge_card(
                buyer=BUYER, cents=2990, description='x', reference='r',
                card=CardPayment(token='stale'),
            )

        assert not isinstance(raised.value, PaymentUnavailable)
        assert 'invalid card_token_id' in str(raised.value)

    def test_no_credentials_means_no_call_and_no_pretending(self) -> None:
        assert client(mercadopago_access_token='').is_available() is False

        with pytest.raises(PaymentFailed, match='not configured'):
            client(mercadopago_access_token='').read('1')


class TestWhatTheBrowserIsTold:
    def test_the_publishable_key_and_nothing_else(self) -> None:
        config = client().browser_config()

        assert config['public_key'] == 'TEST-key'
        assert 'TEST-token' not in str(config)

    def test_a_public_key_with_no_secret_one_behind_it_offers_nothing(self) -> None:
        """Tokenising successfully and then failing at the charge is the worst
        place to discover a half-finished configuration."""
        assert client(mercadopago_access_token='').browser_config() == {}

    def test_a_secret_key_with_no_public_one_offers_nothing_either(self) -> None:
        assert client(mercadopago_public_key='').browser_config() == {}


class TestTheOlderHostedCheckoutDoesNotGiveThePlanAway:
    """A regression with a price on it.

    ``POST /api/credits/purchase`` is what is left of the journey that sent
    somebody to a hosted page. It asks whether this deployment charges, and if
    the answer is no it grants the plan for nothing and says so -- which is
    right for a laptop.

    It used to ask *Appmax* that question. The moment a second provider existed,
    an instance charging through Mercado Pago with Appmax unconfigured -- the
    normal state, while an Appmax application is under review -- answered "no
    payment method is configured" and handed a signed-in caller any plan they
    named, for free, as often as they liked.
    """

    @staticmethod
    def _purchases(*, appmax: bool, gateway: bool):
        from app.application.purchases import Purchases

        class Store:
            def start(self, **fields: Any) -> Any:
                from types import SimpleNamespace

                return SimpleNamespace(id=1, public_id='p')

        class Billing:
            granted: list[str] = []

            def fulfil(self, owner: str, plan: Any) -> int:
                Billing.granted.append(plan.code)

                return 99

            def balance(self, owner: str) -> int:
                return 0

        class Appmax:
            def is_available(self) -> bool:
                return appmax

        class Gateway:
            def is_available(self) -> bool:
                return gateway

        Billing.granted = []

        return Purchases(Billing(), Appmax(), Store(), Gateway()), Billing  # type: ignore[arg-type]

    def test_an_instance_that_charges_elsewhere_refuses_instead_of_granting(self) -> None:
        from app.domain.plans import find_plan

        purchases, billing = self._purchases(appmax=False, gateway=True)

        with pytest.raises(PaymentFailed, match='/api/checkout'):
            purchases.start(owner='someone', email='a@example.com', plan=find_plan('search'))

        assert billing.granted == []

    def test_an_instance_that_charges_nowhere_still_grants_and_says_so(self) -> None:
        """The laptop case, which is the reason the demo path exists at all."""
        from app.domain.plans import find_plan

        purchases, billing = self._purchases(appmax=False, gateway=False)

        started = purchases.start(owner='someone', email='a@example.com', plan=find_plan('search'))

        assert started.status == 'fulfilled'
        assert 'without charge' in started.message
        assert billing.granted == ['search']
