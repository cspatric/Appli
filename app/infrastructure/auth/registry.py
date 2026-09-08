"""Builds the identity providers from settings.

Construction lives here so nothing else has to know which providers exist. A
name in ``OIDC_PROVIDERS`` with credentials becomes a provider; one without them
is skipped rather than offered as a button that cannot work.
"""

from __future__ import annotations

from ...config import Settings
from ...domain.ports import IdentityProvider
from .oidc import OidcProvider, OidcSettings


def build_identity_providers(settings: Settings) -> dict[str, IdentityProvider]:
    providers: dict[str, IdentityProvider] = {}

    for name, client in settings.oidc_clients().items():
        provider = OidcProvider(OidcSettings(
            name=name,
            label=client['label'],
            issuer=client['issuer'],
            client_id=client['client_id'],
            client_secret=client['client_secret'],
            redirect_uri=client['redirect_uri'],
        ))

        if provider.is_available():
            providers[name] = provider

    return providers
