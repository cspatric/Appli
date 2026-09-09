"""Appmax over httpx: tokens, customers, orders, Pix and payment links.

Three things about this API shape the adapter, and each one has a comment where
it bites:

**Tokens are minted, not configured.** ``/oauth2/token`` answers a bearer good
for an hour, from a different host than the API itself. Asking for a fresh one
per call would spend a request on every checkout and walk into the 5 req/s
limit, so tokens are cached here until shortly before they expire.

**There are two credential pairs.** The app pair authorizes an installation; the
merchant pair charges money. They have the same shape, so nothing but care keeps
them apart -- which is why they are separate arguments to ``_token`` rather than
one field that callers pass around.

**Every amount is an integer in cents.** No floats reach this module. A resume
priced at R$ 9,90 is ``990``, and the type is ``int`` so that a stray ``9.9``
fails at the boundary instead of charging nine cents.

**A card is charged from a token, never from a number.** The browser runs
Appmax JS, which sends the pan and the CVV straight from the page to Appmax and
hands back a single-use token; this process only ever sees that token. Appmax
does document tokenising server-side, and it is the reason to be careful here:
that path puts the raw card in this process and its own documentation allows it
only inside PCI-DSS scope. So ``pay_with_card`` takes a token and there is no
method that takes a number.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx

from ...config import Settings
from ...domain.errors import PaymentFailed, PaymentUnavailable

log = logging.getLogger(__name__)

#: Renew this many seconds before the hour is up. A token that expires while a
#: request is in flight answers 401, and the checkout is not the place to
#: discover that.
EXPIRY_MARGIN = 120

#: Appmax was not reached, or was and could not answer. Waiting helps.
TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class PixCharge:
    """What the buyer needs on screen to pay.

    ``expires_at`` comes from Appmax rather than from a constant here: the
    window varies, and a countdown drawn from a hardcoded duration eventually
    tells somebody their Pix is alive when it is not.
    """

    qrcode_base64: str
    emv: str
    expires_at: str


@dataclass(frozen=True)
class _Token:
    value: str
    expires_at: float

    @property
    def usable(self) -> bool:
        return bool(self.value) and time.monotonic() < self.expires_at - EXPIRY_MARGIN


class AppmaxClient:
    """The store's half of Appmax: customers, orders, payments.

    One instance per process. It holds no per-request state beyond the token
    cache, which is guarded because generations run on background threads and
    two of them minting a token at once would spend two requests to keep one.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._tokens: dict[str, _Token] = {}
        self._lock = threading.Lock()

    def is_available(self) -> bool:
        """Configured well enough to take money?"""
        return self._settings.payments_enabled

    # --- Customers and orders -------------------------------------------------

    def create_customer(
        self,
        *,
        first_name: str,
        last_name: str,
        email: str,
        phone: str,
        ip: str,
        document_number: str | None = None,
        address: dict[str, str] | None = None,
        products: list[dict[str, Any]] | None = None,
        tracking: dict[str, str] | None = None,
        cart_link: str | None = None,
    ) -> int:
        """Create or update the buyer, and return their Appmax id.

        Appmax identifies a customer by name, email, phone and IP together, so
        the same person checking out twice updates one record instead of
        creating two. ``ip`` is required and is the buyer's, not this server's:
        it feeds the anti-fraud score, and sending the host's address makes
        every order in the country look like it came from one machine.
        """
        body: dict[str, Any] = {
            'first_name': first_name,
            'last_name': last_name,
            'email': email,
            'phone': phone,
            'ip': ip,
        }

        for key, value in (
            ('document_number', document_number),
            ('address', address),
            ('products', products),
            ('tracking', tracking),
            ('cart_link', cart_link),
        ):
            if value:
                body[key] = value

        payload = self._call('POST', '/v1/customers', body)

        return int(self._dig(payload, 'customer', 'id'))

    def create_order(
        self,
        *,
        customer_id: int,
        products: list[dict[str, Any]],
        products_value: int | None = None,
        discount_value: int = 0,
        shipping_value: int = 0,
    ) -> int:
        """Open a pending order and return its id.

        The id is the handle for everything afterwards -- paying it, polling it,
        matching a webhook to it -- so a caller that drops it has taken a
        customer's money with no way to say which purchase it was.
        """
        body: dict[str, Any] = {
            'customer_id': customer_id,
            'products': products,
            'discount_value': discount_value,
            'shipping_value': shipping_value,
        }

        # Either the products carry ``unit_value`` or the order carries the
        # total. Sending neither is a 422; computing the total here when the
        # products already state it is how the two disagree by a cent.
        if products_value is not None:
            body['products_value'] = products_value

        payload = self._call('POST', '/v1/orders', body)

        return int(self._dig(payload, 'order', 'id'))

    def order(self, order_id: int) -> dict[str, Any]:
        """The order as Appmax sees it, ``status`` included.

        This is what a webhook is checked against. The notification says an
        order was paid; only the API says so with authority, and re-reading the
        order is what keeps a forged POST from unlocking a download.
        """
        payload = self._call('GET', f'/v1/orders/{order_id}')

        return dict(self._dig(payload, 'order'))

    # --- Taking the money -----------------------------------------------------

    def pay_with_pix(self, order_id: int, document_number: str | None = None) -> PixCharge:
        """Turn a pending order into a QR code and a copy-and-paste string."""
        body: dict[str, Any] = {'order_id': order_id}

        if document_number:
            body['payment_data'] = {'pix': {'document_number': document_number}}

        payment = self._dig(self._call('POST', '/v1/payments/pix', body), 'payment')

        return PixCharge(
            qrcode_base64=str(payment.get('pix_qrcode', '')),
            emv=str(payment.get('pix_emv', '')),
            expires_at=str(payment.get('pix_expiration_date', '')),
        )

    def pay_with_card(
        self,
        *,
        order_id: int,
        customer_id: int,
        token: str,
        holder_name: str,
        holder_document: str,
        installments: int = 1,
        soft_descriptor: str = '',
    ) -> dict[str, Any]:
        """Charge a card that the browser already turned into a token.

        ``token`` comes from Appmax JS, which tokenises in the page: the number
        and the CVV go from the buyer's browser straight to Appmax and never
        reach this server. That is what keeps a card form of our own out of the
        heavy end of PCI scope -- tokenising here instead would put the raw pan
        in this process, which the API documents as allowed only inside it.

        Returns the payment object. Whether the money actually arrived is read
        from the order afterwards rather than assumed from a 201: an authorised
        payment is not a captured one, and the two have different statuses.
        """
        if not token.strip():
            raise PaymentFailed('A card payment needs a token from Appmax JS.')

        card: dict[str, Any] = {
            'token': token.strip(),
            'holder_name': holder_name.strip(),
            'holder_document_number': holder_document.strip(),
            'installments': max(1, installments),
        }

        if soft_descriptor:
            # What shows on the statement. Trimmed because acquirers cut it
            # anyway, and a truncated name a buyer does not recognise is a
            # chargeback waiting to be filed.
            card['soft_descriptor'] = soft_descriptor[:13]

        payload = self._call(
            'POST',
            '/v1/payments/credit-card',
            {'order_id': order_id, 'customer_id': customer_id, 'payment_data': {'credit_card': card}},
        )

        return dict(self._dig(payload, 'payment'))

    def create_payment_link(
        self,
        *,
        name: str,
        description: str,
        value: int,
        payments: tuple[str, ...] = ('pix', 'credit-card', 'boleto'),
        max_installments: int = 1,
        product_type: str = 'digital',
        fee_transfer_from_installment: int = 0,
    ) -> dict[str, Any]:
        """A checkout page Appmax hosts, for a fixed price.

        The shortest path to charging for something: no customer record, no
        order, no card data here -- one call, and a URL to send somebody to.
        Appmax refuses anything under 500 cents, so a price below R$ 5,00 has to
        be sold in bundles rather than per unit.
        """
        if value < 500:
            raise PaymentFailed('Appmax refuses a payment link below 500 cents (R$ 5,00).')

        payload = self._call(
            'POST',
            '/v1/payment-link',
            {
                'name': name,
                'description': description,
                'value': value,
                'product_type': product_type,
                'payments': list(payments),
                'max_installments': max_installments,
                'fee_transfer_from_installment': fee_transfer_from_installment,
            },
        )

        return dict(payload.get('data') or payload)

    # --- Installing this app in a store --------------------------------------

    def authorize_installation(
        self,
        *,
        external_key: str,
        url_callback: str,
        domain_name: str | None = None,
    ) -> str:
        """Start an installation and return the hash the store has to approve.

        Runs on the *app* credentials -- the merchant pair does not exist yet,
        which is the whole point of this call. Send the App UUID: the numerical
        id from the same panel answers 422.
        """
        settings = self._settings

        if not settings.appmax_installable:
            raise PaymentFailed('The Appmax app credentials are not configured.')

        body: dict[str, Any] = {
            'app_id': settings.appmax_app_id,
            'external_key': external_key,
            'url_callback': url_callback,
        }

        if domain_name:
            body['domain_name'] = domain_name

        payload = self._call('POST', '/app/authorize', body, merchant=False)

        return str(self._dig(payload, 'token'))

    def merchant_credentials(self, hash_token: str) -> tuple[str, str]:
        """Trade an approved hash for the store's own credentials.

        Appmax calls this application's validation URL while answering, and
        returns nothing until that call gets a 200 with an ``external_id``. So a
        500 here is usually not about the hash: it is this server's health check
        being unreachable, which on a laptop it always is.
        """
        payload = self._call('POST', '/app/client/generate', {'hash': hash_token}, merchant=False)
        data = payload.get('data') or payload

        return str(data.get('client_id', '')), str(data.get('client_secret', ''))

    # --- The wire -------------------------------------------------------------

    def _token(self, *, merchant: bool) -> str:
        """A bearer for one of the two credential pairs, cached until it ages out."""
        settings = self._settings
        kind = 'merchant' if merchant else 'app'

        if merchant:
            client_id, client_secret = settings.appmax_client_id, settings.appmax_client_secret
        else:
            client_id, client_secret = settings.appmax_app_client_id, settings.appmax_app_client_secret

        if not client_id or not client_secret:
            raise PaymentFailed(f'The Appmax {kind} credentials are not configured.')

        with self._lock:
            cached = self._tokens.get(kind)

            if cached and cached.usable:
                return cached.value

            payload = self._post_form(
                f'{settings.appmax_auth_base}/oauth2/token',
                {
                    'grant_type': 'client_credentials',
                    'client_id': client_id,
                    'client_secret': client_secret,
                },
            )

            value = str(payload.get('access_token') or '')

            if not value:
                raise PaymentFailed(f'Appmax returned no access token for the {kind} credentials.')

            expires_in = int(payload.get('expires_in') or 3600)
            self._tokens[kind] = _Token(value, time.monotonic() + expires_in)

            return value

    def _call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        merchant: bool = True,
    ) -> dict[str, Any]:
        """One authenticated request, with the token minted or reused as needed."""
        settings = self._settings
        url = f'{settings.appmax_api_base}{path}'
        headers = {
            'Authorization': f'Bearer {self._token(merchant=merchant)}',
            'Accept': 'application/json',
        }

        try:
            response = httpx.request(
                method,
                url,
                json=body,
                headers=headers,
                timeout=settings.appmax_timeout,
            )
        except httpx.HTTPError as error:
            # The message is what reaches a log and possibly a response, and
            # httpx puts the URL in it. The URL is safe here -- the credential
            # travels in a header, not the query string.
            raise PaymentUnavailable(f'Appmax could not be reached: {error}') from error

        return self._decode(response, path)

    def _post_form(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        """``/oauth2/token`` takes a form, not JSON. Sending JSON answers 400."""
        try:
            response = httpx.post(
                url,
                data=form,
                headers={'Content-Type': 'application/x-www-form-urlencoded'},
                timeout=self._settings.appmax_timeout,
            )
        except httpx.HTTPError as error:
            raise PaymentUnavailable(f'Appmax could not be reached: {error}') from error

        # Never the body: on a bad request some gateways echo what was posted,
        # and what was posted here is a client secret.
        if response.status_code in TRANSIENT_STATUSES:
            raise PaymentUnavailable(f'Appmax answered {response.status_code} while issuing a token.')

        if response.status_code >= 400:
            raise PaymentFailed(
                f'Appmax refused these credentials ({response.status_code}). '
                'A 401 here means the wrong pair; a 403 means the wrong host -- '
                'tokens are minted on auth., not api.'
            )

        return self._json(response)

    def _decode(self, response: httpx.Response, path: str) -> dict[str, Any]:
        if response.status_code in TRANSIENT_STATUSES:
            raise PaymentUnavailable(f'Appmax answered {response.status_code} on {path}.')

        if response.status_code >= 400:
            raise PaymentFailed(f'Appmax refused {path} ({response.status_code}): {self._reason(response)}')

        return self._json(response)

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as error:
            raise PaymentFailed(f'Appmax answered {response.status_code} with something other than JSON.') \
                from error

        return payload if isinstance(payload, dict) else {'data': payload}

    @staticmethod
    def _reason(response: httpx.Response) -> str:
        """The message Appmax wrote, when it wrote one.

        Errors arrive as ``{"error": {"message": ...}}``, sometimes as
        ``{"error": "..."}``, and sometimes as validation errors keyed by field.
        Truncated because the last shape can be long, and this ends up in a log
        line and an error field.
        """
        try:
            payload = response.json()
        except ValueError:
            return response.text[:200]

        error = payload.get('error') if isinstance(payload, dict) else None

        if isinstance(error, dict):
            return str(error.get('message') or error)[:200]

        return str(error or payload)[:200]

    @staticmethod
    def _dig(payload: dict[str, Any], *keys: str) -> Any:
        """Reach into ``data`` for the one object the call was about.

        Every success is wrapped in ``data``, and some are wrapped twice --
        ``data.order.id``, ``data.payment.pix_emv``. Missing means Appmax
        answered 2xx in a shape this code does not know, which is a failure and
        not an empty result: the alternative is an order id of ``None`` that
        only surfaces when the buyer asks where their PDF is.
        """
        current: Any = payload.get('data', payload)

        for key in keys:
            if not isinstance(current, dict) or key not in current:
                raise PaymentFailed(f'Appmax answered without "{key}": {str(payload)[:200]}')

            current = current[key]

        return current
