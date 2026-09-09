"""The session, as a JWT.

What a token buys here: the server stops having to be asked twice. The claims
carry the account id, so a request arrives already knowing who is making it,
and the same token authenticates the browser, a script and (later) a mobile
client without three code paths.

What it costs, said plainly because it is the part that bites: **a JWT cannot be
revoked.** There is no server-side record to delete, so a token stays valid
until it expires no matter what happens to the account. Two decisions follow.

``TTL`` is short-ish for that reason -- long enough that nobody is thrown out
mid-form, short enough that a leaked token is not a permanent key.

And every token carries the account's ``password_version``, checked against the
row on each request. Changing a password bumps it, which is what makes "sign out
everywhere" possible at all: existing tokens stop verifying because the claim no
longer matches. It is a revocation list of one integer.

The token travels in an HttpOnly cookie, not in ``localStorage``. A token
JavaScript can read is a token an XSS can exfiltrate, and this application
already has the CSRF defence that a cookie requires -- so the cookie is strictly
safer here. An ``Authorization: Bearer`` header is accepted as well, for callers
that are not browsers and therefore have no cookie jar.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

log = logging.getLogger(__name__)

ALGORITHM = 'HS256'

#: Where the token lives in a browser.
#:
#: Not ``session``. Flask's own signed cookie already has that name -- it still
#: carries the CSRF token -- and two ``Set-Cookie`` headers for one name on one
#: response means the last one wins. The symptom is a login that answers 200,
#: sets the token, and is anonymous on the very next request, which reads like a
#: broken token and is a name collision.
COOKIE = 'auth'

ISSUER = 'resume-builder'


@dataclass(frozen=True)
class TokenClaims:
    """What a verified token says. Nothing here is trusted until it verified."""

    user_id: str
    email: str
    name: str
    password_version: int

    def as_session(self) -> dict[str, Any]:
        """The shape the rest of the application already expects of an identity."""
        return {
            'owner': self.user_id,
            'email': self.email,
            'name': self.name,
            'issuer': ISSUER,
        }


class Tokens:
    """Mints and verifies the session token.

    One instance, built from ``SECRET_KEY``. The same secret signs the Flask
    session cookie, which is fine -- both are this server proving something to
    itself -- and it means a deployment that rotates the secret invalidates both
    at once, which is the behaviour somebody rotating a secret wants.
    """

    def __init__(self, secret: str, *, ttl_hours: int = 168) -> None:
        if not secret:
            raise ValueError('A session token needs a signing secret.')

        self._secret = secret
        self._ttl = timedelta(hours=ttl_hours)

    @property
    def ttl_seconds(self) -> int:
        return int(self._ttl.total_seconds())

    def issue(self, *, user_id: str, email: str, name: str, password_version: int) -> str:
        now = datetime.now(UTC)

        return jwt.encode(
            {
                'sub': user_id,
                'email': email,
                'name': name,
                'pv': password_version,
                'iss': ISSUER,
                'iat': now,
                'exp': now + self._ttl,
            },
            self._secret,
            algorithm=ALGORITHM,
        )

    def read(self, token: str) -> TokenClaims | None:
        """Verify a token and return its claims, or ``None``.

        ``None`` for every kind of failure -- expired, forged, truncated, signed
        with another secret. The caller's next move is the same in all of those
        cases, and a route that told them apart would be telling a prober which
        half of the token to work on.

        ``algorithms`` is pinned to one value. Accepting the token's own ``alg``
        is the oldest JWT vulnerability there is: it lets a forger set ``none``
        and skip the signature entirely.
        """
        if not token:
            return None

        try:
            payload = jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                issuer=ISSUER,
                options={'require': ['exp', 'sub']},
            )
        except jwt.PyJWTError as failure:
            log.debug('Rejected a session token: %s', failure)

            return None

        subject = payload.get('sub')

        if not isinstance(subject, str) or not subject:
            return None

        return TokenClaims(
            user_id=subject,
            email=str(payload.get('email') or ''),
            name=str(payload.get('name') or ''),
            password_version=int(payload.get('pv') or 0),
        )
