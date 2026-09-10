"""Mercado Pago's transparent checkout: Pix and cards, charged from this server.

Transparent means the buyer never leaves. There is no hosted page and no
redirect: the card is tokenised in the browser by Mercado Pago's own script, the
token comes here, and one call to ``/v1/payments`` settles it. A Pix is the same
call with no token and answers with a QR code.

Four things about this API shape the adapter.

**One call, not three.** Where Appmax wants a customer, an order and then a
charge, this wants a payment. There is nothing to write down beforehand and
nothing to read back afterwards to find out what happened -- the response to the
charge *is* the answer. The port both adapters implement is written around that
difference; see ``domain/payments.py``.

**Reais, not cents.** ``transaction_amount`` is a decimal number of reais. The
rest of this application counts money in integer cents, so the conversion lives
here and it goes through ``Decimal``: ``2990 / 100`` in binary floating point is
29.900000000000002, and a gateway that receives that either rejects it or
rounds it somewhere this code cannot see.

**Retrying a payment must not charge twice.** Every write carries an
``X-Idempotency-Key``. Mercado Pago remembers the key and replays the original
answer, so a timeout that was actually delivered, retried by a nervous buyer
double-clicking, settles once. The key is derived from the purchase, not
random -- a random key per attempt is the same as no key at all.

**A token is single-use and short-lived.** The one the browser produces is good
for one charge and about seven days, and it dies the moment it is used. So a
refused card cannot simply be retried here with the same token: the page has to
tokenise again, which is also the only way the buyer gets to correct the number.
"""

from __future__ import annotations

import logging
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from ...config import Settings
from ...domain.errors import PaymentFailed, PaymentUnavailable
from ...domain.payments import (
    Buyer,
    CardPayment,
    Charge,
    PaymentRecord,
    PixCharge,
    Settlement,
)

log = logging.getLogger(__name__)

#: Mercado Pago was not reached, or was and could not answer. Waiting helps.
TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

#: Their vocabulary, mapped onto the three words the application knows.
#:
#: ``authorized`` is deliberately ``pending`` and not ``paid``. It is a hold on
#: a limit that has not been captured, and it can be released -- granting
#: credits for one gives away a resume for money that never moves. This
#: integration does not ask for holds, so seeing one means something was
#: configured to capture manually, and the safe reading is "not yet".
SETTLEMENTS: dict[str, Settlement] = {
    'approved': 'paid',
    'authorized': 'pending',
    'in_process': 'pending',
    'in_mediation': 'pending',
    'pending': 'pending',
    'rejected': 'refused',
    'cancelled': 'refused',
    'refunded': 'refused',
    'charged_back': 'refused',
}

#: What shows on the buyer's statement. Mercado Pago truncates past 13, and a
#: name nobody recognises on a statement is a chargeback being filed.
STATEMENT_DESCRIPTOR = 'APPLI'


class MercadoPagoClient:
    """The transparent checkout, behind the ``PaymentGateway`` port."""

    name = 'mercadopago'

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def is_available(self) -> bool:
        return bool(self._settings.mercadopago_access_token)

    def browser_config(self) -> dict[str, str]:
        """The publishable key, and only when there is a secret one to match it.

        Both halves or neither: a page given a public key with no access token
        behind it tokenises a card successfully and then fails at the charge,
        which is the worst place to discover a half-finished configuration.
        """
        if not self.is_available() or not self._settings.mercadopago_public_key:
            return {}

        return {
            'provider': self.name,
            'public_key': self._settings.mercadopago_public_key,
            'locale': 'pt-BR',
        }

    # --- Charging -------------------------------------------------------------

    def charge_pix(self, *, buyer: Buyer, cents: int, description: str, reference: str) -> Charge:
        body = self._common(buyer, cents, description, reference)
        body['payment_method_id'] = 'pix'

        payment = self._post('/v1/payments', body, idempotency=f'{reference}:pix')
        interaction = payment.get('point_of_interaction') or {}
        data = interaction.get('transaction_data') or {} if isinstance(interaction, dict) else {}

        emv = str(data.get('qr_code') or '')

        if not emv:
            # A Pix with no copy-and-paste string is a QR code nobody with a
            # desktop banking app can pay. Better to fail here than to draw an
            # empty box and let the buyer work out that it is broken.
            raise PaymentFailed('Mercado Pago opened a Pix with no payment code in it.')

        return Charge(
            reference=str(payment.get('id') or ''),
            settlement=self._settlement_of(payment),
            detail=str(payment.get('status_detail') or ''),
            pix=PixCharge(
                qrcode_base64=str(data.get('qr_code_base64') or ''),
                emv=emv,
                expires_at=str(payment.get('date_of_expiration') or ''),
            ),
        )

    def charge_card(
        self, *, buyer: Buyer, cents: int, description: str, reference: str, card: CardPayment
    ) -> Charge:
        if not card.is_usable:
            raise PaymentFailed(
                'This card was not tokenised. The page has to run the Mercado Pago '
                'SDK and send the token it produces; a card number is never accepted here.'
            )

        body = self._common(buyer, cents, description, reference)
        body.update({
            'token': card.token.strip(),
            'installments': max(1, card.installments),
            'statement_descriptor': STATEMENT_DESCRIPTOR,
        })

        # Sent when the page worked them out, omitted when it did not. Mercado
        # Pago can derive both from the token, and sending an empty string is
        # not the same as sending nothing -- it is a validation error.
        if card.method:
            body['payment_method_id'] = card.method

        if card.issuer:
            body['issuer_id'] = card.issuer

        headers = {'X-meli-session-id': card.device_id} if card.device_id else None
        payment = self._post(
            '/v1/payments', body, idempotency=f'{reference}:card', headers=headers
        )

        return Charge(
            reference=str(payment.get('id') or ''),
            settlement=self._settlement_of(payment),
            detail=str(payment.get('status_detail') or ''),
        )

    def cancel(self, reference: str) -> bool:
        """``PUT /v1/payments/{id}`` with ``cancelled``, which only pending takes.

        A payment that is already approved answers 400 and stays approved,
        which is the right outcome -- money that arrived is not cancelled by
        somebody closing a tab -- so the failure is swallowed and reported as
        "not cancelled" rather than raised.
        """
        if not str(reference).strip():
            return False

        try:
            payment = self._request(
                'PUT', f'/v1/payments/{reference.strip()}',
                json={'status': 'cancelled'}, headers=self._headers(),
            )
        except PaymentFailed as failure:
            log.info('Mercado Pago would not cancel payment %s: %s', reference, failure)

            return False

        return str(payment.get('status') or '') == 'cancelled'

    def read(self, reference: str) -> PaymentRecord:
        if not str(reference).strip():
            return PaymentRecord(settlement='pending')

        payment = self._get(f'/v1/payments/{reference.strip()}')

        return PaymentRecord(
            settlement=self._settlement_of(payment),
            reference=str(payment.get('id') or ''),
            external=str(payment.get('external_reference') or ''),
            detail=str(payment.get('status_detail') or ''),
        )

    # --- Shaping the request --------------------------------------------------

    def _common(self, buyer: Buyer, cents: int, description: str, reference: str) -> dict[str, Any]:
        """The half of the body that a Pix and a card have in common."""
        payer: dict[str, Any] = {'email': buyer.email.strip()}

        if buyer.first_name:
            payer['first_name'] = buyer.first_name

        if buyer.last_name:
            payer['last_name'] = buyer.last_name

        document = buyer.digits_document

        if document:
            # CPF is 11 digits, CNPJ is 14. Naming the wrong one is a 400 with a
            # message about the number's format, which sends whoever reads it
            # looking at the digits rather than at the label.
            payer['identification'] = {
                'type': 'CNPJ' if len(document) == 14 else 'CPF',
                'number': document,
            }

        body: dict[str, Any] = {
            'transaction_amount': self._reais(cents),
            'description': description[:255],
            # Ours, not theirs. It is what the webhook is matched on, which is
            # the difference between settling a payment exactly and guessing at
            # it from a buyer and an amount.
            'external_reference': reference,
            'payer': payer,
        }

        # Derived from PUBLIC_URL when it is not spelled out, and empty on a
        # laptop -- Mercado Pago rejects a plain-http notification URL, and one
        # that does not resolve is a payment that never notifies.
        notify = self._settings.resolved_webhook_url()

        if notify:
            body['notification_url'] = notify

        return body

    @staticmethod
    def _reais(cents: int) -> float:
        """Cents to reais, through ``Decimal`` and never through a float divide."""
        if not isinstance(cents, int) or cents <= 0:
            raise PaymentFailed(f'A payment has to be a positive number of cents, not {cents!r}.')

        amount = (Decimal(cents) / Decimal(100)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        # `float` at the very last step, because that is what JSON has. The
        # quantise above is what guarantees two decimal places survive it.
        return float(amount)

    @staticmethod
    def _settlement_of(payment: dict[str, Any]) -> Settlement:
        status = str(payment.get('status') or '').strip().lower()
        settlement = SETTLEMENTS.get(status)

        if settlement is None:
            # A status nobody here has seen. Treated as pending rather than as
            # paid or refused: the poll will ask again, and neither the credits
            # nor the refusal message go out on a guess.
            log.warning('Mercado Pago reported an unknown payment status %r', status)

            return 'pending'

        return settlement

    # --- The wire -------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        token = self._settings.mercadopago_access_token

        if not token:
            raise PaymentFailed('The Mercado Pago access token is not configured.')

        return {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        }

    def _post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        idempotency: str,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """A write, keyed so that sending it twice charges once.

        The key is a UUID *derived from* the purchase rather than a fresh one,
        so a retry of the same charge carries the same key and Mercado Pago
        replays its first answer instead of taking the money again.
        """
        sent = dict(self._headers())
        sent['X-Idempotency-Key'] = str(uuid.uuid5(uuid.NAMESPACE_URL, f'appli:{idempotency}'))
        sent.update(headers or {})

        return self._request('POST', path, json=body, headers=sent)

    def _get(self, path: str) -> dict[str, Any]:
        return self._request('GET', path, json=None, headers=self._headers())

    def _request(
        self, method: str, path: str, *, json: dict[str, Any] | None, headers: dict[str, str]
    ) -> dict[str, Any]:
        url = f'{self._settings.mercadopago_api_base}{path}'

        try:
            response = httpx.request(
                method, url, json=json, headers=headers,
                timeout=self._settings.mercadopago_timeout,
            )
        except httpx.HTTPError as error:
            raise PaymentUnavailable(f'Mercado Pago could not be reached: {error}') from error

        return self._decode(response, path)

    @staticmethod
    def _decode(response: httpx.Response, path: str) -> dict[str, Any]:
        if response.status_code in TRANSIENT_STATUSES:
            raise PaymentUnavailable(
                f'Mercado Pago answered {response.status_code} for {path}. Try again shortly.'
            )

        if response.status_code >= 400:
            raise PaymentFailed(
                f'Mercado Pago refused {path} with {response.status_code}: '
                f'{_complaint(response)}'
            )

        try:
            payload = response.json()
        except ValueError as error:
            raise PaymentFailed(f'Mercado Pago answered {path} with something that is not JSON.') from error

        if not isinstance(payload, dict):
            raise PaymentFailed(f'Mercado Pago answered {path} with a {type(payload).__name__}.')

        return payload


def _complaint(response: httpx.Response) -> str:
    """The reason, short enough for a log line and without the request in it.

    Mercado Pago answers errors as ``{"message": ..., "cause": [{"description":
    ...}]}``. The cause is the useful half and the message is often generic, so
    both go in when both exist. Nothing from the *request* is echoed: a card
    payment's body has a token in it.
    """
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]

    if not isinstance(payload, dict):
        return str(payload)[:200]

    parts = [str(payload.get('message') or payload.get('error') or '').strip()]
    causes = payload.get('cause')

    if isinstance(causes, list):
        parts += [
            str(cause.get('description') or cause.get('code') or '').strip()
            for cause in causes
            if isinstance(cause, dict)
        ]

    return ' / '.join(part for part in parts if part)[:300] or 'no reason given'
