"""Amazon Bedrock models, over the Converse API, with the shape enforced by a tool.

Three things make this simpler than Bedrock usually is.

The key travels in an ``Authorization: Bearer`` header, so this is an ordinary
HTTP call: no SigV4, no request signing, no AWS SDK with opinions of its own
about credentials. That is why there is raw httpx here rather than the Anthropic
SDK: the SDK's Bedrock clients authenticate with AWS credentials. Against the
Anthropic API directly the right call would be ``anthropic.Anthropic()``;
against Bedrock with a bearer key, it is this.

Converse is Bedrock's vendor-agnostic surface: the same ``messages``,
``inferenceConfig`` and ``toolConfig`` for every family. Speaking InvokeModel
would mean knowing each vendor's particular body.

And the response shape comes from ``toolConfig``, not from the prompt. We declare
a tool whose parameter IS the resume and require the model to call it; what comes
back in ``toolUse.input`` is already an object, validated against the schema by
Bedrock itself. That erases this project's most annoying class of failure: the
right answer wrapped in a code fence, or behind a polite sentence.

One class serves several families because what differs between them is the model
id, not the transport. The consequence is worth stating plainly: Claude and Nova
behind the same vendor protect against one family running out of quota, which is
real, but not against Bedrock as a whole going down. That is why Gemini sits at
the end of the chain, at a different vendor.
"""

from __future__ import annotations

from typing import Any

import httpx

from ...config import Settings
from ...domain.errors import ProviderError
from ...domain.models import ModelUsage, ProviderAnswer
from ...domain.resume_schema import tool_of
from .parsing import extract_json


#: How to demand the tool, firmest first.
#:
#: ``tool`` names the tool and leaves no choice; ``any`` requires some tool to be
#: called, which is the same thing when there is only one; ``auto`` lets the
#: model decide.
#:
#: Claude Haiku and Nova Lite accept all three, and in practice only the first is
#: ever used. The list exists because this is per family, not per API: the newer
#: Anthropic models already refuse forced tool choice and answer 400, and a 400
#: does not announce what a model supports -- it only says this request will not
#: do. Changing the model id in ``.env`` must not take generation down.
#: The firmest form names the tool, so it cannot be a module constant any more:
#: it has to be the name *this* schema declared. A hardcoded ``build_resume``
#: against a toolConfig that publishes ``classify_input`` is a 400 that reads
#: like the model refusing forced choice.
def tool_choices(tool_name: str) -> tuple[dict[str, Any], ...]:
    return (
        {'tool': {'name': tool_name}},
        {'any': {}},
        {'auto': {}},
    )


class BedrockProvider:
    """One Bedrock model family behind the Converse API. Implements ``LlmProvider``."""

    def __init__(self, name: str, model_id: str, settings: Settings) -> None:
        self._name = name
        self._model_id = model_id
        self._settings = settings

    @property
    def name(self) -> str:
        return self._name

    def is_available(self) -> bool:
        return bool(self._settings.bedrock_api_key) and bool(self._model_id)

    def structure(
        self, prompt: str, schema: dict[str, Any], system: str | None = None
    ) -> ProviderAnswer:
        key = self._settings.bedrock_api_key

        if not key:
            raise ProviderError('The Bedrock API key is not configured.')

        last: Exception | None = None
        tool_name, _ = tool_of(schema)

        for choice in tool_choices(tool_name):
            try:
                return self._converse(key, prompt, schema, system, choice)
            except httpx.HTTPStatusError as error:
                # A 400 here means "I do not accept being asked this way", not
                # "your request is invalid": the next form is worth trying. Any
                # other status is a real problem and drops the link at once.
                if error.response.status_code != 400:
                    raise

                last = error

        raise ProviderError(f'{self._name} refused every way of demanding the tool ({last}).')

    def _converse(
        self,
        key: str,
        prompt: str,
        schema: dict[str, Any],
        system: str | None,
        tool_choice: dict[str, Any],
    ) -> ProviderAnswer:
        tool_name, tool_description = tool_of(schema)
        body: dict[str, Any] = {
            'messages': [{'role': 'user', 'content': [{'text': prompt}]}],
            'inferenceConfig': {'maxTokens': self._settings.max_tokens, 'temperature': 0.2},
            'toolConfig': {
                'tools': [{
                    'toolSpec': {
                        'name': tool_name,
                        'description': tool_description,
                        # The schema's own naming keys are not part of the input
                        # shape, so they are stripped: Bedrock validates this
                        # object and a stray `title` is a field the model would
                        # be asked to fill in.
                        'inputSchema': {'json': {
                            key: value for key, value in schema.items()
                            if key not in ('title', 'description')
                        }},
                    },
                }],
                'toolChoice': tool_choice,
            },
        }

        if system:
            # Converse has its own field for this rather than a message with a
            # system role: it is what makes the text behave as an instruction in
            # models that tell the two apart.
            body['system'] = [{'text': system}]

        url = (
            f'https://bedrock-runtime.{self._settings.bedrock_region}.amazonaws.com'
            f'/model/{self._model_id}/converse'
        )

        response = httpx.post(
            url,
            json=body,
            headers={'Authorization': f'Bearer {key}', 'content-type': 'application/json'},
            timeout=self._settings.timeout,
        )
        response.raise_for_status()

        payload = response.json()
        blocks = (payload.get('output') or {}).get('message', {}).get('content') or []

        # Converse reports both, and the latency it reports is the model's own
        # rather than the round trip -- which is the number worth comparing
        # between providers, since the network is ours and not theirs.
        counted = payload.get('usage') or {}
        usage = ModelUsage(
            provider=self._name,
            model=self._model_id,
            input_tokens=int(counted.get('inputTokens') or 0),
            output_tokens=int(counted.get('outputTokens') or 0),
            latency_ms=int((payload.get('metrics') or {}).get('latencyMs') or 0),
        )

        for block in blocks:
            arguments = (block or {}).get('toolUse', {}).get('input')

            if isinstance(arguments, dict) and arguments:
                return ProviderAnswer(payload=arguments, usage=usage)

        # No tool call. Under ``auto`` that is a legitimate choice, and the text
        # the model wrote instead is usually the object: the tolerant parser is
        # what is left, and it used to be the only path.
        text = ''.join(block.get('text', '') for block in blocks if isinstance(block, dict))

        if text.strip():
            parsed = extract_json(text)

            if parsed:
                return ProviderAnswer(payload=parsed, usage=usage)

        reason = payload.get('stopReason', 'no reason given')

        raise ProviderError(f'{self._name} returned no object ({reason}).')
