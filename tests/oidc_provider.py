"""A real OpenID Connect provider, on localhost, for the tests.

Not a mock of httpx. An actual HTTP server that publishes a discovery document
and a JWKS, and signs ID tokens with a real RSA key -- so the adapter's discovery
call, its token exchange and PyJWT's signature verification all run for real.
Mocking those away would leave the one thing worth testing untested.

The knobs on ``TokenRecipe`` exist so a test can bend exactly one thing (an
unverified email, somebody else's nonce) and watch the application refuse it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

CLIENT_ID = 'test-client-id'
CLIENT_SECRET = 'test-client-secret'
KEY_ID = 'test-key-1'

#: Generated once for the whole session, not per server.
#:
#: A 2048-bit key takes a couple of hundred milliseconds to make, and the
#: sign-in tests build a provider each. Two keys per test turned a fast suite
#: into a slow one for no added confidence: the keys are interchangeable, and
#: only the fact that one is published and the other is not matters.
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
UNPUBLISHED_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

#: How often the server checks whether it has been told to stop. The default is
#: half a second, and it is spent on every single teardown.
POLL_INTERVAL = 0.02


@dataclass
class TokenRecipe:
    """What the next ID token should claim."""

    subject: str = 'sub-123'
    email: str = 'person@example.com'
    email_verified: bool = True
    name: str = 'Test Person'

    #: Set to sign with a key the JWKS does not publish.
    wrong_key: bool = False

    #: Set to answer with a nonce from some other sign-in.
    nonce_override: str | None = None

    #: Filled in by the server, so a test can assert PKCE actually travelled.
    last_verifier: str | None = None
    challenges: dict[str, str] = field(default_factory=dict)
    nonces: dict[str, str] = field(default_factory=dict)


class FakeIdentityProviderServer:
    """Serves discovery, JWKS and the token endpoint."""

    def __init__(self) -> None:
        self.key = SIGNING_KEY
        self.other_key = UNPUBLISHED_KEY
        self.recipe = TokenRecipe()
        self._server = HTTPServer(('127.0.0.1', 0), self._handler())
        self.issuer = f'http://127.0.0.1:{self._server.server_port}'
        threading.Thread(
            target=self._server.serve_forever,
            kwargs={'poll_interval': POLL_INTERVAL},
            daemon=True,
        ).start()

    def stop(self) -> None:
        self._server.shutdown()

    def authorize(self, query: dict[str, str]) -> str:
        """Play the browser leg: hand back the code the provider would issue."""
        import httpx

        return httpx.get(f'{self.issuer}/authorize', params=query).json()['code']

    def _jwk(self) -> dict:
        raw = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        raw.update({'kid': KEY_ID, 'use': 'sig', 'alg': 'RS256'})

        return raw

    def _handler(self):  # noqa: C901 - one small dispatcher reads better than five classes
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                """Quiet: the test output is the interesting stream."""

            def _reply(self, payload: dict, status: int = 200) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
                path = urlparse(self.path).path

                if path == '/.well-known/openid-configuration':
                    self._reply({
                        'issuer': provider.issuer,
                        'authorization_endpoint': f'{provider.issuer}/authorize',
                        'token_endpoint': f'{provider.issuer}/token',
                        'jwks_uri': f'{provider.issuer}/jwks',
                        'id_token_signing_alg_values_supported': ['RS256'],
                    })
                elif path == '/jwks':
                    self._reply({'keys': [provider._jwk()]})
                elif path == '/authorize':
                    query = parse_qs(urlparse(self.path).query)
                    code = 'code-' + hashlib.sha256(query['state'][0].encode()).hexdigest()[:12]
                    provider.recipe.challenges[code] = query['code_challenge'][0]
                    provider.recipe.nonces[code] = query['nonce'][0]
                    self._reply({'code': code})
                else:
                    self._reply({'error': 'not_found'}, 404)

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
                if urlparse(self.path).path != '/token':
                    return self._reply({'error': 'not_found'}, 404)

                length = int(self.headers.get('Content-Length', 0))
                form = parse_qs(self.rfile.read(length).decode())
                code = form.get('code', [''])[0]
                verifier = form.get('code_verifier', [''])[0]
                provider.recipe.last_verifier = verifier

                if form.get('client_secret', [''])[0] != CLIENT_SECRET:
                    return self._reply({'error': 'invalid_client'}, 401)

                # PKCE enforced for real, so the test proves the verifier matters.
                expected = provider.recipe.challenges.get(code)
                digest = base64.urlsafe_b64encode(
                    hashlib.sha256(verifier.encode()).digest()
                ).decode().rstrip('=')

                if expected is None or digest != expected:
                    return self._reply({'error': 'invalid_grant'}, 400)

                now = int(time.time())
                claims = {
                    'iss': provider.issuer,
                    'sub': provider.recipe.subject,
                    'aud': CLIENT_ID,
                    'exp': now + 300,
                    'iat': now,
                    'nonce': provider.recipe.nonce_override or provider.recipe.nonces.get(code),
                    'email': provider.recipe.email,
                    'email_verified': provider.recipe.email_verified,
                    'name': provider.recipe.name,
                }
                key = provider.other_key if provider.recipe.wrong_key else provider.key
                token = jwt.encode(claims, key, algorithm='RS256', headers={'kid': KEY_ID})

                return self._reply({'id_token': token, 'token_type': 'Bearer'})

        return Handler
