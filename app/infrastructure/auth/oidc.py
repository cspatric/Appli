"""An OpenID Connect provider, discovered rather than hard-coded.

There is no Google in this file. What a provider is, here, is an issuer URL plus
a client id and secret: everything else -- where to send the browser, where to
trade the code, where the signing keys live -- is read from the issuer's
``/.well-known/openid-configuration``. Adding a second provider is a settings
entry, not a new adapter, which is the Open-Closed Principle doing actual work.

The flow is the authorization code flow for a confidential client: the browser
is sent to the provider, comes back with a one-time code, and the **server**
trades that code for tokens over its own TLS connection. The client secret never
leaves this process and no token ever passes through the browser.

Four things carry the security, and each answers a specific attack.

**The state is server side and single use** (see ``LoginAttemptStore``). A value
that is only echoed back proves nothing; one that has to be found in a store and
is deleted on use is what makes a forged callback fail.

**PKCE.** The authorization request publishes the SHA-256 of a secret; the token
exchange presents the secret itself. An intercepted authorization code is then
worth nothing without the verifier, which never left this process.

**The nonce** is minted per attempt and must come back inside the ID token. That
is what stops a token obtained in one sign-in from being replayed into another.

**The ID token's signature is verified against the issuer's JWKS**, along with
``iss``, ``aud`` and ``exp``. ProfPlan skips the signature check and argues the
channel is the proof -- the token arrived on the server's own authenticated TLS
connection -- which is sound for that shape. It is checked here anyway, for two
reasons: this adapter is generic, so it cannot assume every issuer it is ever
pointed at is as careful as Google, and a verified signature is what makes the
``nonce`` binding mean something.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from jwt import PyJWKClient

from ...domain.errors import AuthenticationFailed
from ...domain.models import Identity, LoginAttempt

#: Everything this needs and nothing else: who the person is, and an address to
#: recognise them by. No Drive, no calendar, no offline access.
SCOPES = ('openid', 'email', 'profile')

DISCOVERY_PATH = '/.well-known/openid-configuration'

HTTP_TIMEOUT = 15.0

#: Clock skew tolerated when checking ``exp``. Small on purpose: this is one
#: server talking to one issuer, not a fleet with drifting clocks.
LEEWAY_SECONDS = 30


def make_verifier() -> str:
    """A PKCE code verifier: 43-128 unreserved characters, per RFC 7636."""
    return secrets.token_urlsafe(64)[:96]


def challenge_for(verifier: str) -> str:
    """The S256 challenge published in the authorization request."""
    digest = hashlib.sha256(verifier.encode('ascii')).digest()

    return base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')


@dataclass(frozen=True)
class OidcSettings:
    """What one provider needs to exist."""

    name: str
    label: str
    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str

    #: Google returns an email on the first consent only, unless asked. Without
    #: this a second sign-in arrives with no address to recognise anyone by.
    prompt: str = 'select_account'


class OidcProvider:
    """One OIDC issuer. Implements ``IdentityProvider``."""

    def __init__(self, settings: OidcSettings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._document: dict[str, Any] | None = None
        self._keys: PyJWKClient | None = None

    @property
    def name(self) -> str:
        return self._settings.name

    @property
    def label(self) -> str:
        return self._settings.label

    def is_available(self) -> bool:
        return bool(self._settings.client_id and self._settings.client_secret and self._settings.issuer)

    def authorization_url(self, attempt: LoginAttempt) -> str:
        endpoint = self._discover()['authorization_endpoint']
        query = urlencode({
            'client_id': self._settings.client_id,
            'redirect_uri': self._settings.redirect_uri,
            'response_type': 'code',
            'scope': ' '.join(SCOPES),
            'state': attempt.state,
            'nonce': attempt.nonce,
            'code_challenge': challenge_for(attempt.verifier),
            'code_challenge_method': 'S256',
            'prompt': self._settings.prompt,
        })

        return f'{endpoint}?{query}'

    def exchange(self, code: str, attempt: LoginAttempt) -> Identity:
        document = self._discover()

        response = httpx.post(
            document['token_endpoint'],
            data={
                'code': code,
                'client_id': self._settings.client_id,
                'client_secret': self._settings.client_secret,
                'redirect_uri': self._settings.redirect_uri,
                'grant_type': 'authorization_code',
                'code_verifier': attempt.verifier,
            },
            headers={'Accept': 'application/json'},
            timeout=HTTP_TIMEOUT,
        )

        if response.status_code != 200:
            # The body carries the provider's own error code, which is the
            # difference between "the code expired" and "your secret is wrong".
            raise AuthenticationFailed(
                f'{self.name} refused the code exchange ({response.status_code}: {response.text[:200]}).'
            )

        id_token = response.json().get('id_token')

        if not id_token:
            raise AuthenticationFailed(f'{self.name} returned no ID token.')

        return self._read_id_token(id_token, attempt)

    def _read_id_token(self, id_token: str, attempt: LoginAttempt) -> Identity:
        document = self._discover()

        try:
            signing_key = self._signing_keys(document).get_signing_key_from_jwt(id_token)
            claims = jwt.decode(
                id_token,
                signing_key.key,
                algorithms=document.get('id_token_signing_alg_values_supported') or ['RS256'],
                audience=self._settings.client_id,
                issuer=document['issuer'],
                leeway=LEEWAY_SECONDS,
                options={'require': ['exp', 'iss', 'aud', 'sub']},
            )
        except (jwt.PyJWTError, httpx.HTTPError) as error:
            raise AuthenticationFailed(f'The ID token from {self.name} did not check out: {error}') from error

        if not secrets.compare_digest(str(claims.get('nonce') or ''), attempt.nonce):
            # Genuine, signed, and belonging to a different sign-in.
            raise AuthenticationFailed('The ID token does not belong to this sign-in.')

        email = str(claims.get('email') or '').strip().lower()

        if not email:
            raise AuthenticationFailed(f'{self.name} returned no email address.')

        return Identity(
            issuer=str(claims['iss']),
            subject=str(claims['sub']),
            email=email,
            email_verified=bool(claims.get('email_verified')),
            name=str(claims.get('name') or email.split('@')[0]),
            # Part of the `profile` scope this already asks for, so it costs no
            # extra permission. Empty for an account with no photograph.
            picture=str(claims.get('picture') or ''),
        )

    def _discover(self) -> dict[str, Any]:
        """Read the issuer's configuration once and keep it.

        Cached for the life of the process because these endpoints change on the
        scale of years, and fetching them on every sign-in would put a third
        party's availability in front of the login button.
        """
        with self._lock:
            if self._document is not None:
                return self._document

        url = self._settings.issuer.rstrip('/') + DISCOVERY_PATH

        try:
            response = httpx.get(url, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            document = response.json()
        except httpx.HTTPError as error:
            raise AuthenticationFailed(f'Could not read the configuration of {self.name}: {error}') from error

        for required in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'issuer'):
            if not document.get(required):
                raise AuthenticationFailed(f'{self.name} published no {required}.')

        with self._lock:
            self._document = document

        return document

    def _signing_keys(self, document: dict[str, Any]) -> PyJWKClient:
        with self._lock:
            if self._keys is None:
                # The JWKS is cached with a lifespan rather than forever: issuers
                # rotate signing keys, and a cache with no expiry turns a routine
                # rotation into an outage.
                self._keys = PyJWKClient(document['jwks_uri'], cache_keys=True, lifespan=3600)

            return self._keys
