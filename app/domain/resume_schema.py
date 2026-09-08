"""The shape of a resume, in one place.

This module exists to kill a concrete problem: the response format used to be
described in prose at the end of the prompt, and every provider had its own way
of almost complying. Answers came back fenced in ```json, or with a sentence
before the object, or with ``bullets`` as a string instead of a list, and the
parser had to guess.

The format is now a JSON Schema, delivered over the protocol:

- on Bedrock, as the input of a tool the model is required to call, so what
  comes back is already an object, validated against the schema by Bedrock;
- on Gemini, as ``responseSchema``, which is its equivalent mechanism.

The prompt still explains what to do and what not to invent; what it no longer
does is draw braces and quotes.
"""

from __future__ import annotations

from typing import Any

#: Name of the tool the model calls to hand the resume over. It shows up in
#: Bedrock's response, so it is worth keeping readable: it is what a log shows.
TOOL_NAME = 'build_resume'

TOOL_DESCRIPTION = (
    'Hands over the resume chosen for the job posting. Call this tool once, with the '
    'final content; do not write the resume as free text.'
)


def _string_list(description: str, maximum: int) -> dict[str, Any]:
    return {
        'type': 'array',
        'description': description,
        'items': {'type': 'string'},
        'maxItems': maximum,
    }


def _record(fields: dict[str, str], required: list[str]) -> dict[str, Any]:
    return {
        'type': 'object',
        'properties': {name: {'type': 'string', 'description': text} for name, text in fields.items()},
        'required': required,
    }


def resume_schema() -> dict[str, Any]:
    """The resume schema.

    The size limits live here and not only in the prompt, because here they are
    enforced: ``maxItems`` of 4 on experience is what keeps the resume inside
    two pages even when the model gets carried away.

    Spoken languages are absent on purpose. They are not a choice, they are
    fixed profile data; routing them through the model only created a chance for
    it to rewrite "Portuguese: Native" -- and one more line for the fidelity
    check to police afterwards.
    """
    return {
        'type': 'object',
        'properties': {
            'title': {
                'type': 'string',
                'description': 'The line under the name, tuned to the posting.',
            },
            'summary': {
                'type': 'string',
                'description': 'Three or four lines, implied first person, without "I".',
            },
            'skills': {
                'type': 'array',
                'description': 'Skill families, ordered the way the posting asks for them.',
                'maxItems': 6,
                'items': _record(
                    {
                        'label': 'Family name, exactly as it appears in the material.',
                        'technologies': 'The family\'s skills, comma separated.',
                    },
                    ['label', 'technologies'],
                ),
            },
            'experience': {
                'type': 'array',
                'description': 'At most 4, most relevant first.',
                'maxItems': 4,
                'items': {
                    'type': 'object',
                    'properties': {
                        'role': {'type': 'string', 'description': 'Company | Role (arrangement).'},
                        'period': {'type': 'string', 'description': 'Copied from the material, unchanged.'},
                        'bullets': _string_list(
                            'Each bullet opens with an action verb and closes on the outcome.', 4
                        ),
                    },
                    'required': ['role', 'period', 'bullets'],
                },
            },
            'projects': {
                'type': 'array',
                'description': 'At most 2.',
                'maxItems': 2,
                'items': {
                    'type': 'object',
                    'properties': {
                        'name': {'type': 'string', 'description': 'Name | short subtitle.'},
                        'period': {'type': 'string'},
                        'link': {'type': 'string', 'description': 'The URL from the material, or empty.'},
                        'bullets': _string_list(
                            'What the project solves, in numbers where there are any.', 4
                        ),
                    },
                    'required': ['name', 'period', 'bullets'],
                },
            },
            'education': {
                'type': 'array',
                'maxItems': 4,
                'items': _record(
                    {'course': '', 'institution': '', 'period': ''},
                    ['course', 'institution', 'period'],
                ),
            },
            'certificates': {
                'type': 'array',
                'maxItems': 6,
                'items': _record(
                    {'name': '', 'institution': '', 'period': ''},
                    ['name', 'institution', 'period'],
                ),
            },
            'rationale': {
                'type': 'string',
                'description': 'Two or three sentences: what you prioritised, what you left out, and why.',
            },
        },
        'required': ['title', 'summary', 'skills', 'experience', 'rationale'],
    }


def to_gemini_dialect(schema: Any) -> Any:
    """The same schema in Gemini's dialect.

    It accepts a subset of OpenAPI: ``maxItems`` is a string there and
    ``additionalProperties`` does not exist. Translating is cheaper than keeping
    two schemas and finding out in production that they drifted apart.
    """
    if isinstance(schema, dict):
        translated = {}

        for key, value in schema.items():
            if key == 'additionalProperties':
                continue

            translated[key] = str(value) if key == 'maxItems' else to_gemini_dialect(value)

        return translated

    if isinstance(schema, list):
        return [to_gemini_dialect(item) for item in schema]

    return schema
