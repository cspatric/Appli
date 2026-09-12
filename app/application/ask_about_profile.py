"""The questions to ask somebody before writing their résumé.

A profile is always missing something. Not because the person has not done the
work — because they wrote the profile once, months before this posting existed,
and nobody lists everything they have ever touched. The generator can only claim
what the profile backs, which is the rule that keeps a résumé honest and is also
the rule that costs somebody a job they were qualified for: a posting asks for
jQuery and BigQuery, the profile does not mention either, and the page reports
them as gaps to a person who has used both for years.

So this asks. It reads the posting against a digest of the profile and comes
back with the short list of named things the posting wants and the profile does
not show — each phrased as a question the person can answer yes or no. What they
say yes to goes into their profile, and the generation that follows reads it
from there like any other fact about them.

**Why the answers go to the profile and not straight to the generator.** Passing
them to the generation alone would mean a résumé claiming something the profile
does not back, which is the one thing this application refuses to do — the
fidelity check exists to catch exactly that. Written to the profile, the claim
is where every other claim about this person is: theirs, editable, and true the
next time as well. It fixes the cause rather than the symptom.

**Why this is a call of its own, made when somebody generates.** The obvious
place is the posting reading, which already has the advert — and that call fires
while somebody is still pasting, on every posting they look at and never answer.
It also deliberately has no profile in its prompt any more; see migration
``0008``. This runs once, at the moment a credit is about to be spent, which is
the only moment the answer is worth anything.

The cheap chain, because the work is comparison of two lists and a sentence in
the reader's language, not judgement. The expensive chain writes the resume.

It is typed against ``StructuredModel`` rather than against the chain class the
container hands it. Five older use cases name that class outright and
``test_architecture`` records it as debt; this is the sixth, and it needs
nothing the class adds beyond a prompt, a schema and an answer.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from ..domain.house_style import plain_tree
from ..domain.ports import ProfileReader, StructuredModel, UsageLedger
from ..domain.resume_schema import profile_questions_schema
from .translate import LANGUAGE_NAMES

log = logging.getLogger(__name__)

#: How much of the advert the model is shown. The same cap the reading uses: the
#: top of a posting is the role, the bottom is legal boilerplate.
POSTING_CHARACTERS = 6000

#: How many records of each kind describe what somebody has already done.
DIGEST_ENTRIES = 6

#: The most questions anybody is asked. They are answered one at a time before a
#: résumé is written, and a form that takes longer than the thing it improves is
#: a form people click past.
MAX_QUESTIONS = 5


class AskAboutProfile:
    """What the posting wants that the profile does not say, as questions."""

    def __init__(
        self,
        chain: StructuredModel,
        profile: ProfileReader,
        usage: UsageLedger | None = None,
    ) -> None:
        self._chain = chain
        self._profile = profile
        self._usage = usage

    @property
    def is_available(self) -> bool:
        """Whether any cheap model is configured. No model, no questions, no quiz."""
        return self._chain.is_available

    def __call__(
        self,
        posting: str,
        *,
        language: str = 'en',
        owner: str | None = None,
    ) -> list[dict[str, str]]:
        if not self._chain.is_available:
            return []

        profile = self._profile.for_owner(owner)
        prompt = self._prompt(posting[:POSTING_CHARACTERS], self._digest(profile), language)

        try:
            answer = self._chain.structure(prompt, profile_questions_schema())
        except Exception as failure:  # noqa: BLE001 - see below
            # Fail open, unlike the reading. This is an improvement on the way
            # to a résumé, never a gate in front of one: a model that will not
            # answer costs somebody a few questions, and stopping the
            # generation over it would cost them the thing they came for.
            log.warning('No model answered the profile questions: %s', failure)

            return []

        if answer.usage is not None and self._usage is not None:
            # Its own purpose, so the bill can say what asking costs against
            # how many generations it improved.
            self._usage.record(replace(answer.usage, purpose='questions', attempt=1), owner=owner)

        return _questions(plain_tree(answer.payload).get('questions'))

    def _digest(self, profile: ProfileReader) -> str:
        """What this person already says they have, in a few lines.

        Titles, organisations and skill families — the same shape the reading
        used to send. Enough to tell whether a posting's ask is already covered,
        and far short of the whole profile, which is thousands of tokens of
        description that this question does not turn on.
        """
        try:
            material = profile.material('en')
            skills = profile.skills()
        except Exception:  # noqa: BLE001 - an unreadable profile asks nothing
            log.warning('Could not read the profile for the questions.', exc_info=True)

            return ''

        lines: list[str] = []

        for family, technologies in list(skills.items())[:12]:
            lines.append(f'- {family}: {technologies}')

        for entry in (material.experience or [])[:DIGEST_ENTRIES]:
            lines.append(f"- {entry.get('title', '')} at {entry.get('organization', '')}")

        for project in (material.projects or [])[:DIGEST_ENTRIES]:
            lines.append(f"- project: {project.get('title', '')} ({project.get('technologies', '')})")

        for entry in (material.certificates or [])[:DIGEST_ENTRIES]:
            lines.append(f"- certificate: {entry.get('title', '')}")

        return '\n'.join(line for line in lines if line.strip(' -:'))

    def _prompt(self, posting: str, digest: str, language: str) -> str:
        name = LANGUAGE_NAMES.get(language, 'English')

        return (
            'A person is about to generate a resume for the posting below. What '
            'they have written about themselves is under it, and it is incomplete '
            '— people write a profile once and do not list everything they have '
            'ever used.\n\n'
            'Find what this posting names that their profile does not show, and ask '
            'about it. One question each, answerable with yes or no, written in '
            f'{name}, addressed to them.\n\n'
            'Rules that decide whether this is worth their time:\n'
            '- Only named things: a tool, a language, a platform, a certification, '
            'a database. Never a quality — "are you collaborative" asks nothing.\n'
            '- Only things a person could plausibly have and simply not have '
            'written down. Not years of seniority, not a degree they either hold '
            'or do not.\n'
            '- Nothing the profile already shows, in any form: if it lists '
            'PostgreSQL, do not ask about SQL.\n'
            '- The best few, hardest requirement first. Fewer is better than '
            f'padding; at most {MAX_QUESTIONS}. An empty list is a correct answer '
            'when the profile covers the posting.\n\n'
            f'THE POSTING\n{posting}\n\n'
            f'WHAT THEY HAVE WRITTEN\n{digest or "(nothing yet)"}\n'
        )


def _questions(raw: Any) -> list[dict[str, str]]:
    """The questions, with the half-written ones dropped.

    A question with no skill behind it cannot be answered into a profile — the
    yes has nowhere to go — so it is not asked.
    """
    if not isinstance(raw, list):
        return []

    found: list[dict[str, str]] = []

    for item in raw:
        if not isinstance(item, dict):
            continue

        skill = str(item.get('skill') or '').strip()
        question = str(item.get('question') or '').strip()

        if not skill or not question:
            continue

        found.append({
            'skill': skill,
            'question': question,
            'family': str(item.get('family') or '').strip(),
        })

    return found[:MAX_QUESTIONS]
