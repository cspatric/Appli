"""A stand-in for Appmax, as an HTTP server rather than a mock.

Same reasoning as ``llm_provider`` and ``oidc_provider``: the interesting part of
this adapter is the wire. Which host the token is minted on, that it is a form
and not JSON, that the bearer is reused instead of re-minted per call, and which
status code turns into which of the two payment errors. Patching ``httpx`` would
assert that the code calls a function, which is not the half that breaks.

It answers both hosts from one port. The adapter takes the auth and the API base
URLs as separate settings, and pointing both here is what lets a test check that
the token went to ``/oauth2/token`` and the order went to ``/v1/orders``.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

POLL_INTERVAL = 0.02

APP_CLIENT_ID = 'app-client-id'
APP_CLIENT_SECRET = 'app-client-secret'
APP_UUID = 'f9e8d7c6-b5a4-3210-fedc-ba0987654321'
MERCHANT_CLIENT_ID = 'merchant-client-id'
MERCHANT_CLIENT_SECRET = 'merchant-client-secret'
EXTERNAL_KEY = 'resume-io'


@dataclass
class Call:
    """One request, kept so a test can assert on what crossed the wire."""

    method: str
    path: str
    headers: dict[str, str]
    body: Any


@dataclass
class Recording:
    calls: list[Call] = field(default_factory=list)

    @property
    def paths(self) -> list[str]:
        return [call.path for call in self.calls]

    def to(self, path: str) -> list[Call]:
        return [call for call in self.calls if call.path == path]

    @property
    def last(self) -> Call:
        return self.calls[-1]


class FakeAppmaxServer:
    """Answers the handful of Appmax endpoints this application calls."""

    def __init__(self) -> None:
        self.recording = Recording()

        #: Status codes to answer with, in order, for API calls. Empty means 200.
        self.statuses: list[int] = []

        #: Replaces the body for one path, so a test can answer 2xx in a shape
        #: the adapter does not know.
        self.shapes: dict[str, Any] = {}

        #: How long a minted token claims to live. Short values are how a test
        #: makes the cache expire without waiting an hour.
        self.expires_in = 3600

        #: Bumped per token issued, so a test can tell a reused bearer from a
        #: freshly minted one by reading the Authorization header.
        self.tokens_issued = 0

        #: What the order says after a card charge. Appmax's own words: a card
        #: that authorises without capturing leaves ``autorizado``, which is not
        #: a payment, and a test needs to be able to produce that.
        self.order_status = 'aprovado'
        self.card_status = 'approved'

        self._server = HTTPServer(('127.0.0.1', 0), self._handler())
        self.url = f'http://127.0.0.1:{self._server.server_port}'
        threading.Thread(
            target=self._server.serve_forever,
            kwargs={'poll_interval': POLL_INTERVAL},
            daemon=True,
        ).start()

    def stop(self) -> None:
        self._server.shutdown()

    # --- What each endpoint answers ------------------------------------------

    def _token(self, form: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
        client_id = (form.get('client_id') or [''])[0]
        client_secret = (form.get('client_secret') or [''])[0]
        known = {
            (APP_CLIENT_ID, APP_CLIENT_SECRET): 'app',
            (MERCHANT_CLIENT_ID, MERCHANT_CLIENT_SECRET): 'merchant',
        }
        kind = known.get((client_id, client_secret))

        if kind is None:
            return 401, {'error': {'message': 'invalid_client'}}

        self.tokens_issued += 1

        return 200, {
            'access_token': f'{kind}-token-{self.tokens_issued}',
            'token_type': 'Bearer',
            'expires_in': self.expires_in,
        }

    def _api(self, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        if path in self.shapes:
            return 200, self.shapes[path]

        if path == '/v1/customers':
            return 201, {'data': {'customer': {'id': 29}}}

        if path == '/v1/orders':
            return 201, {'data': {'order': {'id': 113, 'status': 'pendente'}}}

        if path.startswith('/v1/orders/'):
            return 200, {'data': {'order': {
                'id': int(path.rsplit('/', 1)[-1]), 'status': self.order_status,
            }}}

        if path == '/v1/payments/credit-card':
            # A token, never a number: the fake refuses a body carrying a pan
            # for the same reason the client has no method that sends one.
            card = (body or {}).get('payment_data', {}).get('credit_card', {})

            if 'number' in card or 'cvv' in card:
                return 422, {'error': {'message': 'send a token, not a card'}}

            return 201, {'data': {'payment': {
                'pay_reference': 'card-1', 'status': self.card_status,
            }}}

        if path == '/v1/payments/pix':
            return 200, {'data': {'payment': {
                'pix_qrcode': 'iVBORw0KGgo=',
                'pix_emv': '00020101021226850014br.gov.bcb.pix',
                'pix_expiration_date': '2026-09-08 05:34:30',
            }}}

        if path == '/v1/payment-link':
            return 201, {'data': {'checkout_url': 'https://pay.appmax.com.br/abc123', 'value': body['value']}}

        if path == '/app/authorize':
            return 200, {'data': {'token': 'authorization-hash'}}

        if path == '/app/client/generate':
            return 200, {'data': {
                'client_id': MERCHANT_CLIENT_ID,
                'client_secret': MERCHANT_CLIENT_SECRET,
            }}

        return 404, {'error': {'message': f'no such route: {path}'}}

    def _handler(self):  # noqa: ANN202 - a closure over the server, as in the other fakes
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                """Quiet."""

            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
                self._serve('GET')

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
                self._serve('POST')

            def _serve(self, method: str) -> None:
                path = urlparse(self.path).path
                length = int(self.headers.get('Content-Length', 0))
                raw = self.rfile.read(length) if length else b''

                if path == '/oauth2/token':
                    body: Any = parse_qs(raw.decode())
                    status, payload = server._token(body)  # noqa: SLF001 - the fake is one object
                else:
                    body = json.loads(raw) if raw else None
                    status = server.statuses.pop(0) if server.statuses else 0

                    if status:
                        payload = {'error': {'message': 'refused'}}
                    else:
                        status, payload = server._api(path, body)  # noqa: SLF001

                server.recording.calls.append(Call(method, path, dict(self.headers), body))

                encoded = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        return Handler
