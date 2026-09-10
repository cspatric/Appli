"""Builds the provider chain from settings.

Construction lives here and not in ``ProviderChain`` so the chain depends only
on the port. This is the single place that knows which concrete adapters exist,
which is exactly what a factory is for.

An unknown name in the configured order is ignored rather than fatal: a typo in
``LLM_CHAIN`` must not take the feature offline.

There are two chains, and the second one is the point of this paragraph. The
selection chain is ordered by *quality* -- the resume is the product. The gate
chain is ordered by *price*, because what it does is answer one boolean about a
block of text, and paying Haiku rates to find out whether something is a job
posting is paying for judgement the question does not need. Nova Lite is $0.06
per million input tokens against Haiku's $1.00: the gate costs about 1/17th of
what the call it might prevent would have.
"""

from __future__ import annotations

from ...config import Settings
from ...domain.ports import LlmProvider
from .bedrock import BedrockProvider
from .chain import ProviderChain
from .gemini import GeminiProvider


def available_providers(settings: Settings, *, gate: bool = False) -> dict[str, LlmProvider]:
    """The providers this deployment can reach, by name.

    ``gate`` picks the smaller Claude. The two chains ask for different work --
    one writes a resume, the other answers "is this a job advert" -- and sizing
    them together meant improving the first would silently pay for the second.
    """
    models = settings.bedrock_gate_models() if gate else settings.bedrock_models()

    return {
        'claude': BedrockProvider('claude', models['claude'], settings),
        'nova': BedrockProvider('nova', models['nova'], settings),
        'gemini': GeminiProvider(settings),
    }


def build_provider_chain(settings: Settings) -> ProviderChain:
    registry = available_providers(settings)
    ordered = [registry[name] for name in settings.chain if name in registry]

    return ProviderChain(ordered or list(registry.values()))


#: Cheapest first, and only the cheap ones. Deliberately not read from
#: ``LLM_CHAIN``: that setting is about which model writes the resume, and a
#: deployment that puts Claude first for quality must not thereby buy Claude for
#: a yes/no question.
GATE_ORDER = ('nova', 'gemini', 'claude')


def build_gate_chain(settings: Settings) -> ProviderChain:
    """The chain for cheap structured questions, price-ordered.

    Claude is on the end rather than absent. It is the most expensive link and
    it is also the one most likely to be configured, and a gate that cannot run
    at all is worse than a gate that occasionally runs expensively -- see how
    the graph treats a gate failure.
    """
    registry = available_providers(settings, gate=True)

    return ProviderChain([registry[name] for name in GATE_ORDER if name in registry])
