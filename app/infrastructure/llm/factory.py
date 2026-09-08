"""Builds the provider chain from settings.

Construction lives here and not in ``ProviderChain`` so the chain depends only
on the port. This is the single place that knows which concrete adapters exist,
which is exactly what a factory is for.

An unknown name in the configured order is ignored rather than fatal: a typo in
``LLM_CHAIN`` must not take the feature offline.
"""

from __future__ import annotations

from ...config import Settings
from ...domain.ports import LlmProvider
from .bedrock import BedrockProvider
from .chain import ProviderChain
from .gemini import GeminiProvider


def available_providers(settings: Settings) -> dict[str, LlmProvider]:
    models = settings.bedrock_models()

    return {
        'claude': BedrockProvider('claude', models['claude'], settings),
        'nova': BedrockProvider('nova', models['nova'], settings),
        'gemini': GeminiProvider(settings),
    }


def build_provider_chain(settings: Settings) -> ProviderChain:
    registry = available_providers(settings)
    ordered = [registry[name] for name in settings.chain if name in registry]

    return ProviderChain(ordered or list(registry.values()))
