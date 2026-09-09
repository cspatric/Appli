"""What "a good resume for this posting" means, written down.

The fidelity check answers whether the model invented anything. It is exact, it
costs nothing, and it is the rule that does not bend. What it cannot answer is
whether the resume is any *good*: whether the summary speaks to the advert,
whether the bullets lead with what was done, whether the ordering puts the
relevant work first. Those are judgements, and the only cheap judge available is
another model.

This module holds the half of that which is not a model call: the criteria, the
scale, and what a verdict is. Kept pure so the rubric can be read, changed and
tested without an API key -- and so the thing that decides *what good means* does
not live inside the adapter that happens to ask an LLM about it.

Three decisions worth arguing with:

**The scale is 0-5 with named anchors, not 0-100.** A model asked for a
percentage returns 85 for everything; asked to choose between six described
states, it has to pick one. The anchors are what make two runs comparable.

**A judgement is advisory and cannot override fidelity.** ``verdict`` folds the
scores into pass or fail, and a resume that invented a job fails whatever the
judge said -- see ``Judgement.blocked_by``. A model that can be talked into
approving a fabrication must not be able to.

**Every criterion carries its reason.** A score with no rationale cannot be
argued with, and an eval nobody argues with is an eval nobody trusts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: The lowest average that counts as a pass. Four criteria at 3 is a resume
#: that answers the posting without being remarkable, which is the bar for
#: "would send this".
PASSING_AVERAGE = 3.0

#: No single criterion may be below this, whatever the average. A resume that is
#: excellent everywhere and claims nothing the posting asked for is not a good
#: resume with one weak spot -- it is the wrong resume.
PASSING_FLOOR = 2


@dataclass(frozen=True)
class Criterion:
    """One thing a judge scores, and what each score means."""

    key: str
    question: str
    #: What 0, 2 and 5 look like. Three anchors, not six: naming every point
    #: makes the prompt long without making the scale sharper.
    anchors: tuple[str, str, str]

    def as_prompt(self) -> str:
        low, middle, high = self.anchors

        return f'- {self.key}: {self.question}\n  0 = {low}\n  2 = {middle}\n  5 = {high}'


#: What the judge is asked. Deliberately four: a rubric long enough to be
#: thorough is a rubric a model skims, and each of these fails a real resume in
#: a different way.
CRITERIA: tuple[Criterion, ...] = (
    Criterion(
        key='relevance',
        question='Does what was chosen answer what the posting actually asks for?',
        anchors=(
            'the selection ignores the posting',
            'some of it answers the posting, much of it is filler',
            'every entry earns its place against a specific ask in the posting',
        ),
    ),
    Criterion(
        key='specificity',
        question='Do the bullets say what was done and what came of it?',
        anchors=(
            'duties and job titles restated',
            'actions named, outcomes vague',
            'each bullet opens on an action and closes on a result, numbers kept',
        ),
    ),
    Criterion(
        key='ordering',
        question='Does the most relevant work come first?',
        anchors=(
            'apparently arbitrary',
            'roughly reverse-chronological with no regard to the posting',
            'what the posting cares about most is what is read first',
        ),
    ),
    Criterion(
        key='language',
        question='Is it written in the requested language, plainly, without padding?',
        anchors=(
            'wrong language, or unreadable',
            'correct language, padded with adjectives and clichés',
            'plain, direct, no sentence that could be cut without loss',
        ),
    ),
)

CRITERION_KEYS = tuple(criterion.key for criterion in CRITERIA)


@dataclass(frozen=True)
class CriterionScore:
    """One criterion's score, and why."""

    key: str
    score: int
    reason: str


@dataclass(frozen=True)
class Judgement:
    """A model's opinion of one resume, scored against ``CRITERIA``.

    ``blocked_by`` is what keeps this advisory. The fidelity findings are passed
    in rather than judged: a resume that invented a company fails, and no
    argument from the judge changes that.
    """

    scores: tuple[CriterionScore, ...]
    summary: str = ''
    judge: str = ''
    blocked_by: tuple[str, ...] = field(default_factory=tuple)

    @property
    def average(self) -> float:
        if not self.scores:
            return 0.0

        return sum(score.score for score in self.scores) / len(self.scores)

    @property
    def lowest(self) -> int:
        return min((score.score for score in self.scores), default=0)

    @property
    def verdict(self) -> bool:
        """Would this resume be worth sending?

        Fidelity first, and it is not a tiebreak: an invented fact fails the
        resume before a single criterion is read.
        """
        if self.blocked_by:
            return False

        return bool(self.scores) and self.average >= PASSING_AVERAGE and self.lowest >= PASSING_FLOOR

    def score_for(self, key: str) -> int:
        return next((score.score for score in self.scores if score.key == key), 0)

    def as_dict(self) -> dict[str, Any]:
        return {
            'judge': self.judge,
            'average': round(self.average, 2),
            'verdict': self.verdict,
            'blocked_by': list(self.blocked_by),
            'summary': self.summary,
            'scores': [
                {'key': score.key, 'score': score.score, 'reason': score.reason}
                for score in self.scores
            ],
        }


def judgement_from(
    payload: dict[str, Any], *, judge: str = '', blocked_by: tuple[str, ...] = ()
) -> Judgement:
    """Build a judgement out of whatever a model returned.

    Defensive in the same way ``ResumeContent.from_model_output`` is: the schema
    asks for every criterion, and a model that skips one, invents a fifth or
    answers ``"4"`` as a string must not take the evaluation down with it. A
    missing criterion scores 0, which is the reading that cannot flatter.
    """
    reported = {
        str(entry.get('key')): entry
        for entry in payload.get('scores') or []
        if isinstance(entry, dict)
    }

    return Judgement(
        scores=tuple(
            CriterionScore(
                key=criterion.key,
                score=_score(reported.get(criterion.key, {}).get('score')),
                reason=str(reported.get(criterion.key, {}).get('reason') or '').strip(),
            )
            for criterion in CRITERIA
        ),
        summary=str(payload.get('summary') or '').strip(),
        judge=judge,
        blocked_by=blocked_by,
    )


def _score(raw: Any) -> int:
    """A 0-to-5 integer, whatever the model said."""
    try:
        value = int(round(float(raw)))
    except (TypeError, ValueError):
        return 0

    return max(0, min(5, value))
