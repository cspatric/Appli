"""The sign-in use case: start a flow, and finish one.

Two methods, one per leg, and between them the whole of what this application
decides about identity. Everything about OAuth mechanics is behind the
``IdentityProvider`` port; everything about who is allowed in is here.

The policy is deliberately small, because this is a personal tool and not a
multi-tenant product:

- the provider must have said the address is verified. An unverified address is
  the provider declining to say it controls that mailbox, and letting one in is
  how somebody claims an account by merely typing an address;
- if an allow list exists, the address has to be on it.

ProfPlan's version has a third case this one does not: linking an external
identity to a pre-existing local account. There are no local accounts here, so
the account-takeover shape it guards against cannot arise -- there is nothing to
take over.
"""

from __future__ import annotations

import logging
import secrets

from ..domain.errors import AccessDenied, AuthenticationFailed
from ..domain.models import Identity, LoginAttempt
from ..domain.ports import IdentityProvider, LoginAttemptStore
from ..infrastructure.auth.oidc import make_verifier

log = logging.getLogger(__name__)


class SignIn:
    """Starts and completes an OIDC sign-in."""

    def __init__(
        self,
        providers: dict[str, IdentityProvider],
        attempts: LoginAttemptStore,
        *,
        allowed_emails: tuple[str, ...],
        attempt_ttl: int,
    ) -> None:
        self._providers = providers
        self._attempts = attempts
        self._allowed_emails = allowed_emails
        self._attempt_ttl = attempt_ttl

    @property
    def providers(self) -> dict[str, IdentityProvider]:
        return self._providers

    @property
    def is_enabled(self) -> bool:
        return bool(self._providers)

    def start(self, provider_name: str, redirect_to: str = '/') -> str:
        """Remember an attempt and return the URL to send the browser to."""
        provider = self._providers.get(provider_name)

        if provider is None:
            raise AuthenticationFailed(f'No sign-in provider named {provider_name!r} is configured.')

        attempt = LoginAttempt(
            state=secrets.token_urlsafe(32),
            provider=provider_name,
            nonce=secrets.token_urlsafe(24),
            verifier=make_verifier(),
            redirect_to=redirect_to,
        )

        self._attempts.issue(attempt, self._attempt_ttl)

        return provider.authorization_url(attempt)

    def complete(self, provider_name: str, code: str, state: str) -> tuple[Identity, str]:
        """Verify a callback and return the identity behind it, with where to go next."""
        attempt = self._attempts.consume(state)

        if attempt is None:
            # Unknown, already used, or expired. All three mean the same thing to
            # the caller, and saying which would help somebody probing.
            raise AuthenticationFailed('This sign-in did not start here, or it has already been used.')

        if attempt.provider != provider_name:
            raise AuthenticationFailed('This sign-in belongs to a different provider.')

        provider = self._providers.get(provider_name)

        if provider is None:
            raise AuthenticationFailed(f'No sign-in provider named {provider_name!r} is configured.')

        identity = provider.exchange(code, attempt)

        self._authorise(identity)

        log.info('Signed in %s via %s', identity.email, provider_name)

        return identity, attempt.redirect_to

    def _authorise(self, identity: Identity) -> None:
        if not identity.email_verified:
            raise AccessDenied(
                f'{identity.email} is not verified with the provider, so it cannot be trusted here.'
            )

        if self._allowed_emails and identity.email not in self._allowed_emails:
            raise AccessDenied(f'{identity.email} is not on the allow list for this application.')
