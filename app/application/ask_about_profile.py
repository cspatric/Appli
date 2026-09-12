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

**The model lists; this decides.** It used to be asked which of the posting's
demands the profile was missing, and it was bad at it in both directions on the
same screen: it asked about React, which the profile lists, twice about Node.js,
and never about Bootstrap, which the résumé then reported as a gap. So the model
now names everything the posting asks for -- extraction, which a cheap model is
good at -- and the comparison against the profile happens here, against the same
sieve the fidelity check uses. A judgement a set intersection can make is not a
judgement to buy from a model.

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

from ..domain.fidelity import matches, names_in, normalise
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

#: How many the model may name before the filter runs.
#:
#: More than are ever asked, because the model lists everything the posting
#: names and the *code* decides which of those the profile is missing. Cut to
#: five before that comparison and the five it happened to pick first are the
#: only ones anybody can be asked about -- which is how a posting that wanted
#: Bootstrap produced five questions with Bootstrap not among them.
MAX_NAMED = 12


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

        named = _questions(plain_tree(answer.payload).get('questions'))
        # The model lists what the posting wants; this decides what is missing.
        worth_asking = _unanswered(named, profile)[:MAX_QUESTIONS]

        if len(worth_asking) < len(named):
            dropped = [one['skill'] for one in named if one not in worth_asking]
            log.info(
                'Asking %s of %s named: dropped %s',
                len(worth_asking), len(named), ', '.join(dropped),
            )

        return worth_asking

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
            'A person is about to generate a resume for the posting below. List '
            'every named thing the posting asks for, each written as a question '
            f'they can answer yes or no, in {name}, addressed to them.\n\n'
            'What to name, and what not to:\n'
            '- Named things only: a tool, a language, a platform, a database, a '
            'certification. Never a quality - "are you collaborative" asks '
            'nothing and cannot be answered into a profile.\n'
            '- Only things a person could plausibly have and simply not have '
            'written down. Not years of seniority, not a degree they either hold '
            'or do not.\n'
            '- One thing per question. "Node.js and Express" is two.\n'
            '- Never the same thing twice, however the posting spells it.\n'
            '- Hardest requirement first, at most twelve.\n\n'
            'List them whether or not the profile below shows them. Which ones '
            'are missing is worked out after you answer, by comparing your list '
            'against that profile - so leaving something out because you judged '
            'they already have it only means nobody is ever asked about it. Your '
            'job is the posting; the comparison is not yours to make.\n\n'
            f'THE POSTING\n{posting}\n\n'
            f'WHAT THEY HAVE WRITTEN, for context only\n{digest or "(nothing yet)"}\n'
        )


def _unanswered(asked: list[dict[str, str]], profile: ProfileReader) -> list[dict[str, str]]:
    """The questions that are actually questions.

    Two ways a question is a waste of somebody's time, and the model produced
    both on the same screen: it asked about React, which the profile lists, and
    it asked about Node.js twice in one batch. The prompt forbids the first and
    implies the second. Neither instruction held, so neither is trusted here.

    The profile sieve is the one the fidelity check uses -- skills, and what is
    tagged on a project or a job -- so a skill the *previous* quiz wrote into
    the profile is never asked about again either. That is the loop this closes:
    without it, saying yes puts a skill in the profile and the next generation
    asks about it as though nothing had happened.
    """
    known = names_in(profile)
    kept: list[dict[str, str]] = []

    for question in asked:
        skill = question['skill']

        if matches(skill, known):
            continue

        # And not the same thing twice in one batch.
        if any(matches(skill, [normalise(one['skill'])]) for one in kept):
            continue

        kept.append(question)

    return kept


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

    return found[:MAX_NAMED]
