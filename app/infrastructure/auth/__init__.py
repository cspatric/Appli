"""Authentication adapters: OpenID Connect providers and their registry."""

from .oidc import OidcProvider, OidcSettings
from .registry import build_identity_providers

__all__ = ['OidcProvider', 'OidcSettings', 'build_identity_providers']
