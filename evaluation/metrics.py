"""What gets measured in a generated resume.

Two metrics, and neither means much without the other.

FIDELITY is the same check that runs in production
(``app.domain.fidelity``), used here as a score. It answers "did the model invent
anything?" and costs no tokens. Reusing the production code is deliberate: an
eval with rules of its own measures the eval, not the product.

RELEVANCE answers "did the model pick what the posting asked for?", against
hand-written labels in ``postings.yaml``. It has two halves: what had to appear
(``expects``) and what had to stay out (``rejects``). The first half alone would
be easy to game -- a resume that dumps the whole profile hits everything expected
and chose nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.domain.fidelity import normalise
from app.domain.models import FidelityFinding, ResumeContent


@dataclass
class Score:
    """One case's result."""

    name: str
    provider: str
    seconds: float

    findings: list[FidelityFinding] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    intruding: list[str] = field(default_factory=list)
    pages: int | None = None
    error: str | None = None

    @property
    def is_faithful(self) -> bool:
        return not self.findings

    @property
    def is_relevant(self) -> bool:
        return not self.missing and not self.intruding

    @property
    def passed(self) -> bool:
        return self.error is None and self.is_faithful and self.is_relevant and self.pages in (1, 2)


def _resume_text(content: ResumeContent) -> str:
    """Everything the model wrote, as one string.

    Serialising the whole object rather than walking field by field is
    deliberate: a subject may surface in the summary, in an experience bullet or
    in a skill family, and for relevance all three count the same.
    """
    payload = content.as_dict()
    payload.pop('provider', None)
    payload.pop('findings', None)

    return normalise(json.dumps(payload, ensure_ascii=False))


def score_case(
    case: dict[str, Any],
    content: ResumeContent,
    *,
    seconds: float,
    pages: int | None,
) -> Score:
    text = _resume_text(content)

    return Score(
        name=case['name'],
        provider=content.provider or '?',
        seconds=seconds,
        findings=list(content.findings),
        missing=[term for term in case.get('expects') or [] if normalise(term) not in text],
        intruding=[term for term in case.get('rejects') or [] if normalise(term) in text],
        pages=pages,
    )
