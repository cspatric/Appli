"""Pulls a JSON object out of a text answer.

A safety net, not the main path: with the format enforced over the protocol, an
object is what normally arrives. This covers the case where a model answers in
text anyway and the object is right there, fenced in ```json or preceded by a
sentence of introduction. Slicing from the first ``{`` to the last ``}`` is
cheaper than spending another call on an answer that came back fine.
"""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE = re.compile(r'^```(?:json)?\s*|\s*```$', re.MULTILINE)


def extract_json(text: str) -> dict[str, Any] | None:
    cleaned = _FENCE.sub('', text.strip()).strip()

    try:
        parsed = json.loads(cleaned)
    except ValueError:
        parsed = None

    if isinstance(parsed, dict):
        return parsed

    start = cleaned.find('{')
    end = cleaned.rfind('}')

    if start < 0 or end <= start:
        return None

    try:
        parsed = json.loads(cleaned[start:end + 1])
    except ValueError:
        return None

    return parsed if isinstance(parsed, dict) else None
