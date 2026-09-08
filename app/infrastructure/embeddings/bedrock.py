"""Embeddings from Bedrock, over the same bearer key as the chat models.

``InvokeModel``, not ``Converse``. Converse is the chat protocol and refuses an
embedding model id outright -- same host, same credential, different path. That
is the one thing worth knowing before reading this file, and it cost a 400 to
find out.

Two models, in a chain, for the same reason the chat side has one: a resume
generation that fails because one endpoint is briefly unwell is a bad trade when
a second one is right there.

Cohere goes first, and the reason is not quality in the abstract. This profile is
stored in three languages and a posting arrives in whichever one the company
wrote it in, so the index and the query are routinely in *different* languages.
``embed-multilingual-v3`` puts those in the same space. Titan v2 is
English-first, which would mean a Portuguese posting matching a Portuguese
description well and an English one badly -- and the profile's English is the
fallback every untranslated field resolves to.

Both produce 1024 dimensions, which is what makes them interchangeable behind
one index. A model with a different width could not be a fallback for these
without a re-index, so the chain checks.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from ...config import Settings
from ...domain.models import EmbeddingResult, ModelUsage

log = logging.getLogger(__name__)

#: Cohere's own names for the two sides of an asymmetric embedding.
INPUT_TYPES = {'document': 'search_document', 'query': 'search_query'}

#: Cohere takes at most 96 texts per call.
BATCH = 96


@dataclass(frozen=True)
class EmbeddingModel:
    """One model and how to talk to it.

    The two request shapes are different enough that a single body builder would
    be a branch pretending to be a template, so each model carries its own.
    """

    name: str
    model_id: str
    dimensions: int
    multilingual: bool


MODELS = (
    EmbeddingModel('cohere', 'cohere.embed-multilingual-v3', 1024, multilingual=True),
    EmbeddingModel('titan', 'amazon.titan-embed-text-v2:0', 1024, multilingual=False),
)


class BedrockEmbedder:
    """The embedding chain. Implements ``Embedder``."""

    def __init__(self, settings: Settings, models: Sequence[EmbeddingModel] = MODELS) -> None:
        self._settings = settings
        self._models = tuple(models)

        widths = {model.dimensions for model in self._models}

        if len(widths) > 1:
            raise ValueError(
                f'Every model in the chain has to produce the same width; got {sorted(widths)}. '
                'One index cannot hold two.'
            )

    @property
    def dimensions(self) -> int:
        return self._models[0].dimensions

    def is_available(self) -> bool:
        return bool(self._settings.bedrock_api_key and self._models)

    def embed(self, texts: Sequence[str], *, kind: str = 'document') -> EmbeddingResult:
        """One vector per text, in the same order, with what it consumed.

        Empty strings are answered with zero vectors rather than sent: a blank
        profile field is a real thing to embed nothing for, and a request with an
        empty text in it is refused for the whole batch.
        """
        if not self.is_available():
            raise RuntimeError('No Bedrock API key, so nothing can be embedded.')

        wanted = [(index, text) for index, text in enumerate(texts) if text and text.strip()]
        vectors: list[list[float]] = [[0.0] * self.dimensions for _ in texts]
        spent: list[ModelUsage] = []

        if not wanted:
            return EmbeddingResult(vectors=vectors, usage=spent)

        for start in range(0, len(wanted), BATCH):
            batch = wanted[start:start + BATCH]
            produced, usage = self._embed_batch([text for _, text in batch], kind)
            spent.extend(usage)

            for (index, _), vector in zip(batch, produced, strict=True):
                vectors[index] = vector

        return EmbeddingResult(vectors=vectors, usage=spent)

    def _embed_batch(
        self, texts: list[str], kind: str
    ) -> tuple[list[list[float]], list[ModelUsage]]:
        failures = []

        for model in self._models:
            try:
                return self._call(model, texts, kind)
            except (httpx.HTTPError, ValueError, KeyError) as failure:
                # The model id is in the message, the key never is: it travels
                # in a header, so httpx's own error text is safe to log.
                log.warning('Embedding with %s failed: %s', model.name, failure)
                failures.append(f'{model.name}: {failure}')

        raise RuntimeError('No embedding model answered. ' + '; '.join(failures))

    def _call(
        self, model: EmbeddingModel, texts: list[str], kind: str
    ) -> tuple[list[list[float]], list[ModelUsage]]:
        settings = self._settings
        url = (
            f'https://bedrock-runtime.{settings.bedrock_region}.amazonaws.com'
            f'/model/{model.model_id}/invoke'
        )

        if model.name == 'cohere':
            body: dict = {
                'texts': texts,
                'input_type': INPUT_TYPES.get(kind, INPUT_TYPES['document']),
                'truncate': 'END',
            }
        else:
            # Titan takes one text per call. Sending the batch would embed the
            # concatenation and return a single vector, which is worse than an
            # error because it looks like it worked.
            pairs = [self._titan(url, model, text) for text in texts]

            return [vector for vector, _ in pairs], [usage for _, usage in pairs]

        response = httpx.post(
            url,
            json=body,
            headers={
                'Authorization': f'Bearer {settings.bedrock_api_key}',
                'Content-Type': 'application/json',
            },
            timeout=settings.timeout,
        )
        response.raise_for_status()
        payload = response.json()

        return (
            [[float(value) for value in vector] for vector in payload['embeddings']],
            [self._usage_of(model, payload.get('meta') or {}, texts, response)],
        )

    def _titan(
        self, url: str, model: EmbeddingModel, text: str
    ) -> tuple[list[float], ModelUsage]:
        response = httpx.post(
            url,
            json={'inputText': text, 'dimensions': model.dimensions, 'normalize': True},
            headers={
                'Authorization': f'Bearer {self._settings.bedrock_api_key}',
                'Content-Type': 'application/json',
            },
            timeout=self._settings.timeout,
        )
        response.raise_for_status()
        payload = response.json()

        # Titan reports its own count; Cohere reports one in ``meta`` that is
        # not always there, so the estimate below covers it.
        return (
            [float(value) for value in payload['embedding']],
            self._usage_of(
                model, {'inputTextTokenCount': payload.get('inputTextTokenCount')},
                [text], response,
            ),
        )

    def _usage_of(
        self, model: EmbeddingModel, meta: dict, texts: Sequence[str], response: httpx.Response
    ) -> ModelUsage:
        """What the call consumed, counting tokens the vendor did not report.

        Embeddings are the cheap half of the bill and the easy half to lose
        track of: they are called on every save and every generation, and a
        provider that does not return a count would leave the cost of all of
        that at zero. Four characters per token is the rough English/Portuguese
        ratio, and an estimate that is 20% out on a $0.10-per-million line is
        worth more than a confident zero.
        """
        counted = meta.get('inputTextTokenCount') or meta.get('billed_units', {}).get('input_tokens')
        tokens = int(counted) if counted else sum(len(text) for text in texts) // 4

        return ModelUsage(
            provider=model.name,
            model=model.model_id,
            input_tokens=tokens,
            output_tokens=0,
            latency_ms=int(response.elapsed.total_seconds() * 1000),
            purpose='embedding',
        )
