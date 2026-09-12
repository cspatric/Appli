"""Tries providers in order and returns the first good answer.

It exists because depending on a single model is not realistic: free-tier Gemini
answers 503 at busy hours, a Bedrock family can run out of quota, and any of them
can simply take too long. Each stumble drops one link, not the request.

The chain receives its providers already built and ordered. That is the
Open-Closed Principle in practice: adding a fourth vendor means writing an
adapter and registering it in the factory, and this file does not change. It is
also Dependency Inversion -- the chain depends on the ``LlmProvider`` port, and
knows nothing about httpx, keys or endpoints.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from ...domain.errors import AllProvidersFailed
from ...domain.models import ModelUsage
from ...domain.ports import LlmProvider

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChainAnswer:
    """What came back, which link produced it, and what that link consumed."""

    payload: dict[str, Any]
    provider: str
    usage: ModelUsage | None = None


class ProviderChain:
    """Ordered fallback across providers.

    Implements no port itself: it is what ``GraphContentSelector`` and the other
    model-facing use cases depend on.
    """

    def __init__(self, providers: Sequence[LlmProvider]) -> None:
        self._providers = list(providers)

    @property
    def is_available(self) -> bool:
        """Whether any link could answer at all.

        A chain of unconfigured providers is not a chain, and a page that offers
        a feature nothing can serve is worse than a page that says the feature
        is off.
        """
        return any(provider.is_available() for provider in self._providers)

    def structure(
        self,
        prompt: str,
        schema: dict[str, Any],
        system: str | None = None,
        avoid: str = '',
        accept: Callable[[dict[str, Any]], bool] | None = None,
    ) -> ChainAnswer:
        """Ask for the object in the schema's shape and report who delivered it.

        A model that answers but escapes the shape counts as a failure and the
        next one takes over: the following link's answer beats a resume built on
        half an object.

        ``avoid`` names a provider to try last rather than first. It exists for
        one caller -- the judge, which should not be the model whose work it is
        scoring, because a model rates its own output higher. Last rather than
        never: on a chain with one configured link, a judgement from the author
        beats no judgement at all, and the answer says who gave it.

        ``accept`` is the same idea one step further in. Escaping the *shape* is
        already a failure here; ``accept`` lets a caller say that an answer of
        the right shape is still not an answer, and hand the question to the next
        model. It exists because the cheapest links will occasionally return the
        input: a translation that comes back in the language it went in is
        shaped perfectly and is not a translation.
        """
        attempts: dict[str, str] = {}
        ordered = sorted(self._providers, key=lambda provider: provider.name == avoid)

        for provider in ordered:
            if not provider.is_available():
                attempts[provider.name] = 'not configured'

                continue

            try:
                answer = provider.structure(prompt, schema, system)

                if not answer.payload:
                    raise ValueError('the answer came back empty')

                if accept is not None and not accept(answer.payload):
                    raise ValueError('the answer did not do what was asked')

                return ChainAnswer(
                    payload=answer.payload, provider=provider.name, usage=answer.usage
                )
            except Exception as error:  # noqa: BLE001 - any failure drops the link, not the request
                attempts[provider.name] = _summarise(error)

                # A misconfigured link and an unwell one are not the same event,
                # and logging them at the same level cost months of bad output.
                # Production had `BEDROCK_CLAUDE_MODEL` set to a model the
                # account cannot call: every generation answered 403, fell
                # quietly through to Nova Lite, and produced resumes written by
                # the cheapest model in the chain while the dashboard showed a
                # healthy service. A 403 or a 404 is not an outage to ride out,
                # it is somebody's `.env` being wrong, and it will still be
                # wrong tomorrow. So it is an error with the fix in the message.
                if _is_configuration(error):
                    log.error(
                        'AI provider %s is refusing every request (%s). This is a '
                        'configuration problem, not an outage: check the model id and '
                        'the key for it. Falling through to a weaker model meanwhile.',
                        provider.name, _summarise(error),
                    )
                else:
                    log.warning(
                        'AI provider failed, trying the next one: %s (%s)', provider.name, error
                    )

        # Nobody answered. The message lists what each one claimed, because
        # otherwise the page would only say "failed" and the log would have to be
        # opened by hand.
        detail = ' | '.join(f'{name}: {error}' for name, error in attempts.items())

        raise AllProvidersFailed(f'No model answered. {detail}')


#: Statuses that mean "you are not allowed to ask this", rather than "not now".
#:
#: 401 and 403 are a key or an entitlement; 404 is a model id that does not
#: exist. None of them gets better by waiting, and all three had been arriving
#: once per generation, at warning, for as long as the setting was wrong.
NOT_AN_OUTAGE = (401, 403, 404)


def _is_configuration(error: Exception) -> bool:
    """Is this the deployment being wrong rather than the provider being down?"""
    response = getattr(error, 'response', None)

    return getattr(response, 'status_code', None) in NOT_AN_OUTAGE


def _summarise(error: Exception) -> str:
    """One line per failure: the log keeps the rest."""
    if isinstance(error, httpx.HTTPStatusError):
        return f'HTTP {error.response.status_code}'

    if isinstance(error, httpx.TimeoutException):
        return 'timed out'

    if isinstance(error, httpx.HTTPError):
        return f'network failure: {type(error).__name__}'

    return str(error)[:90]
