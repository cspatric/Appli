"""Gemini through the Google AI Studio API.

It sits at the end of the chain as the least predictable of the three: on the
free tier it answers 503 "high demand" at busy hours and has taken 20 to 90
seconds for an answer that usually lands in 6. It stays in the chain because it
is the only one that does not depend on Bedrock, and a chain entirely behind one
vendor protects against quota, not against that vendor going down.

It is also the only one that takes the schema directly in ``responseSchema``,
without going through a tool: that is its mechanism for the same guarantee
Bedrock gives with tool use.
"""

from __future__ import annotations

from typing import Any

import httpx

from ...config import Settings
from ...domain.errors import ProviderError
from ...domain.models import ModelUsage, ProviderAnswer
from ...domain.resume_schema import to_gemini_dialect
from .parsing import extract_json


class GeminiProvider:
    """Implements ``LlmProvider`` against Google AI Studio."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def name(self) -> str:
        return 'gemini'

    def is_available(self) -> bool:
        return bool(self._settings.gemini_api_key)

    def structure(
        self, prompt: str, schema: dict[str, Any], system: str | None = None
    ) -> ProviderAnswer:
        key = self._settings.gemini_api_key

        if not key:
            raise ProviderError('The Gemini API key is not configured.')

        body: dict[str, Any] = {
            'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
            'generationConfig': {
                'responseMimeType': 'application/json',
                'responseSchema': to_gemini_dialect(schema),
                'maxOutputTokens': self._settings.max_tokens,
                'temperature': 0.4,
            },
        }

        if system:
            body['systemInstruction'] = {'parts': [{'text': system}]}

        url = (
            f'https://generativelanguage.googleapis.com/{self._settings.gemini_api_version}'
            f'/models/{self._settings.gemini_model}:generateContent'
        )

        # The key travels in a header rather than in ``?key=``: httpx puts the
        # whole URL in the error it raises, and that message reaches the log and
        # the resume's error field. With the key in the query string, a 503 from
        # Gemini wrote the credential out in clear text.
        response = httpx.post(
            url,
            json=body,
            headers={'Content-Type': 'application/json; charset=utf-8', 'x-goog-api-key': key},
            timeout=self._settings.timeout,
        )
        response.raise_for_status()

        payload = response.json()

        # Gemini names them differently and does not report a latency, so this
        # one is measured here. It is the round trip rather than the model's own
        # time, which is worth knowing when comparing it with Bedrock's.
        counted = payload.get('usageMetadata') or {}
        usage = ModelUsage(
            provider='gemini',
            model=self._settings.gemini_model,
            input_tokens=int(counted.get('promptTokenCount') or 0),
            output_tokens=int(counted.get('candidatesTokenCount') or 0),
            latency_ms=int(response.elapsed.total_seconds() * 1000),
        )
        candidates = payload.get('candidates') or [{}]
        parts = (candidates[0].get('content') or {}).get('parts') or []
        text = ''.join(part.get('text', '') for part in parts if isinstance(part, dict))

        # With ``responseSchema`` the answer is the object, but it still arrives
        # as text inside the envelope; the tolerant parser covers the rest.
        parsed = extract_json(text) if text.strip() else None

        if parsed:
            return ProviderAnswer(payload=parsed, usage=usage)

        reason = candidates[0].get('finishReason', 'no reason given')

        raise ProviderError(f'gemini returned no object ({reason}).')
