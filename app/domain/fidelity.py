"""Checks a chosen resume against the profile.

The prompt asks the model to invent nothing. Asking is not guaranteeing: a model
can turn "Senac" into "SENAI", stretch a period by a year, or add a technology
that suits the posting and does not exist in the material. None of that shows up
in the PDF as an error, and it is exactly the kind of thing that sinks a
candidate in an interview.

This check is deterministic and costs no tokens: it compares what came back with
what the profile holds. It runs on every generation, and whatever does not line
up is recorded on the resume itself. It deliberately does not block the PDF --
the decision to send it belongs to the person applying, and a false positive
must not stop a legitimate generation.

The criteria are loose where rewriting is expected and strict where it is not:

- NAMES of companies, institutions, skill families and projects must exist in
  the profile, because names are not rewritten;
- PERIODS are compared by the years they cite rather than by their text:
  "Mar 2025 - Present" and "mar 2025 - atual" are the same period in two
  languages, and demanding the exact string would flag translation as invention;
- DESCRIPTIONS are not checked, because rewriting descriptions is the job, with
  one exception: a description may not claim something this same answer lists as
  a gap. See ``_check_gaps_are_not_claimed``.

The class depends on the ``ProfileReader`` port, not on the YAML file: the check
is domain policy, and the profile happening to live in YAML is a detail.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Any

from .experience import ROUNDING, claimable_years, stated_years
from .models import FidelityFinding, ResumeContent
from .ports import ProfileReader

YEAR = re.compile(r'\b(?:19|20)\d{2}\b')

#: How short a gap's name may be before it stops being checked against prose.
#:
#: "Go" is a language and it is also a word, and a word boundary cannot tell the
#: two apart. Three characters keeps Git, AWS and Vue while dropping the handful
#: of two letter names, and the cost of dropping them is one missed finding
#: rather than a retry spent on a sentence that was fine.
MINIMUM_GAP_NAME = 3


def normalise(text: Any) -> str:
    """Lowercase, unaccented, unpunctuated: enough to compare names.

    Apostrophes vanish rather than becoming spaces. The profile writes
    "Bachelor's" with a curly apostrophe and the model returns the straight one;
    turned into a space, one gave "bachelor s" and the other "bachelors", and the
    correct name was flagged as invention.
    """
    raw = '' if text is None else str(text)
    without_apostrophes = re.sub(r"['‘’ʼ]", '', raw)
    ascii_only = unicodedata.normalize('NFKD', without_apostrophes).encode('ascii', 'ignore').decode()

    return re.sub(r'[^a-z0-9]+', ' ', ascii_only.lower()).strip()


def years_in(text: Any) -> set[str]:
    """The years a period cites. Years are what survives translation."""
    return set(YEAR.findall(str(text or '')))


def _translations(value: Any) -> list[str]:
    """Every form of a profile field: a plain string, or the three languages."""
    if isinstance(value, dict):
        return [item for item in value.values() if isinstance(item, str) and item.strip()]

    return [value] if isinstance(value, str) and value.strip() else []


def _before_pipe(text: Any) -> str:
    """The name, out of the "Company | Role" shape the schema asks for."""
    return str(text or '').split('|')[0]


def matches(name: Any, known: Iterable[str]) -> bool:
    """Does this name line up with anything known?

    Word-set containment in both directions, because the model shortens and
    lengthens names both ways: it writes "Unileste" where the profile has
    "Unileste - Centro Universitario Catolico", and "PostgreSQL (pgvector)"
    where the profile has "PostgreSQL (and pgvector)".
    """
    target = set(normalise(name).split())

    if not target:
        return False

    for candidate in known:
        words = set((candidate or '').split())

        if words and (target <= words or words <= target):
            return True

    return False


def names_in(profile: ProfileReader) -> set[str]:
    """Everything this profile names anywhere, normalised and ready to compare.

    Skill families, the technologies in them, and what is tagged on a project or
    a job. Public because two different questions turn on it and only one of
    them is a fidelity check: "is the résumé claiming something unsupported"
    and "is the page about to tell somebody to learn what they already have".
    """
    return _ProfileIndex(profile).named


class _ProfileIndex:
    """The profile seen as sets of names and years, ready to compare against."""

    def __init__(self, profile: ProfileReader) -> None:
        raw = profile.raw()

        self.companies = self._names_with_years(raw.get('experience'))
        self.institutions = self._names_with_years(
            [*(raw.get('education') or []), *(raw.get('certificates') or [])]
        )

        self.qualifications = {
            normalise(name)
            for key in ('education', 'certificates')
            for entry in raw.get(key) or []
            for name in _translations(entry.get('title'))
        }

        self.projects = {
            normalise(name)
            for entry in raw.get('projects') or []
            for name in _translations(entry.get('title'))
        }

        self.links = {
            str(entry.get('link')).strip()
            for entry in raw.get('projects') or []
            if str(entry.get('link') or '').strip()
        }

        self.families = {normalise(label) for label in profile.skills()}

        # One sieve for technologies: which family the model filed each one
        # under does not matter, only that it exists in some family.
        self.technologies = {
            normalise(part)
            for items in profile.skills().values()
            for part in re.split(r'[,;]', items)
            if normalise(part)
        }

        # Everything the profile names anywhere, which is a wider question than
        # "is it in the skills list". A person who tagged a project with jQuery
        # and never added it to a family still has jQuery, and a page telling
        # them to go and learn it is reading their profile worse than they
        # wrote it.
        self.named = self.technologies | {
            normalise(part)
            for key in ('projects', 'experience')
            for entry in raw.get(key) or []
            if isinstance(entry, dict)
            for value in _translations(entry.get('technologies')) + _translations(entry.get('tags'))
            for part in re.split(r'[,;]', str(value))
            if normalise(part)
        }

    @staticmethod
    def _names_with_years(entries: Any) -> dict[str, set[str]]:
        index: dict[str, set[str]] = {}

        for entry in entries or []:
            if not isinstance(entry, dict):
                continue

            years = {
                year
                for period in _translations(entry.get('period'))
                for year in years_in(period)
            }

            for name in _translations(entry.get('organization')):
                index.setdefault(normalise(name), set()).update(years)

        return index


class ProfileFidelityChecker:
    """Verifies chosen content against the profile behind it."""

    def __init__(self, profile: ProfileReader) -> None:
        self._profile = profile

    def check(self, content: ResumeContent, owner: str | None = None) -> list[FidelityFinding]:
        # Bound to the account whose resume this is. Checking against an
        # unbound profile would let one account's records vouch for another's
        # claims — which is the check saying "backed by the profile" about a
        # profile that is not theirs.
        # Bound once and passed down. Twice would be two reads of the same
        # account for one check, and `test_it_binds_before_it_compares` counts
        # the bindings precisely so that nobody adds a second one by accident.
        bound = self._profile.for_owner(owner)
        index = _ProfileIndex(bound)

        return [
            *self._check_experience(content, index),
            *self._check_qualifications(content, index),
            *self._check_projects(content, index),
            *self._check_skills(content, index),
            *self._check_gaps_are_not_claimed(content),
            *self._check_years(content, bound),
        ]

    def drop_covered_gaps(self, content: ResumeContent, owner: str | None = None) -> list[str]:
        """Take out of ``content.gaps`` whatever the profile already names.

        A gap is "what the posting asks for and you do not have", and the page
        offers to put each one on a learning roadmap. So a gap the profile
        already covers is worse than noise: it tells somebody to go and learn a
        thing they told us they know, on the same screen where they told us.

        That happened for real, and it is why this is a pass over the answer
        rather than another sentence in the prompt. The questions asked before
        a generation write a confirmed skill straight into the profile; the
        model was given that profile, was asked to leave out what the material
        covers, and listed jQuery as missing anyway with the freshly written
        line in front of it. A model can be asked; a set intersection cannot
        decline.

        Mutates the content, because the caller wants the corrected answer and
        this class is the only thing holding the profile to correct it against.
        Returns what it removed, for the log.
        """
        if not content.gaps:
            return []

        index = _ProfileIndex(self._profile.for_owner(owner))
        kept: list[dict[str, str]] = []
        dropped: list[str] = []

        for gap in content.gaps:
            skill = str(gap.get('skill') or '')

            if skill and matches(skill, index.named):
                dropped.append(skill)
            else:
                kept.append(gap)

        content.gaps = kept

        return dropped

    @staticmethod
    def _check_period(field: str, name: str, period: Any, known: set[str]) -> FidelityFinding | None:
        invented = years_in(period) - known

        if not invented:
            return None

        return FidelityFinding(
            field=field,
            value=str(period),
            reason=f'{name}: the profile has no year {", ".join(sorted(invented))} on this record.',
        )

    def _check_experience(self, content: ResumeContent, index: _ProfileIndex) -> list[FidelityFinding]:
        findings = []

        for position, entry in enumerate(content.experience):
            name = _before_pipe(entry.get('role'))
            known = next((key for key in index.companies if matches(name, [key])), None)

            if known is None:
                findings.append(FidelityFinding(
                    field=f'experience[{position}].role',
                    value=str(entry.get('role') or ''),
                    reason='no experience in the profile carries this company.',
                ))

                continue

            finding = self._check_period(
                f'experience[{position}].period', name.strip(), entry.get('period'), index.companies[known]
            )

            if finding:
                findings.append(finding)

        return findings

    def _check_qualifications(self, content: ResumeContent, index: _ProfileIndex) -> list[FidelityFinding]:
        findings = []
        sections = (
            ('education', content.education, 'course'),
            ('certificates', content.certificates, 'name'),
        )

        for section, entries, name_field in sections:
            for position, entry in enumerate(entries):
                institution = entry.get('institution')
                known = next((key for key in index.institutions if matches(institution, [key])), None)

                if known is None:
                    findings.append(FidelityFinding(
                        field=f'{section}[{position}].institution',
                        value=str(institution or ''),
                        reason='the profile has no such institution.',
                    ))
                else:
                    finding = self._check_period(
                        f'{section}[{position}].period',
                        str(institution),
                        entry.get('period'),
                        index.institutions[known],
                    )

                    if finding:
                        findings.append(finding)

                if not matches(entry.get(name_field), index.qualifications):
                    findings.append(FidelityFinding(
                        field=f'{section}[{position}].{name_field}',
                        value=str(entry.get(name_field) or ''),
                        reason='the profile has no such qualification.',
                    ))

        return findings

    @staticmethod
    def _check_projects(content: ResumeContent, index: _ProfileIndex) -> list[FidelityFinding]:
        findings = []

        for position, entry in enumerate(content.projects):
            if not matches(_before_pipe(entry.get('name')), index.projects):
                findings.append(FidelityFinding(
                    field=f'projects[{position}].name',
                    value=str(entry.get('name') or ''),
                    reason='the profile has no such project.',
                ))

            link = str(entry.get('link') or '').strip()

            if link and link not in index.links:
                findings.append(FidelityFinding(
                    field=f'projects[{position}].link',
                    value=link,
                    reason='this address is not in the profile.',
                ))

        return findings

    @staticmethod
    def _check_years(content: ResumeContent, profile: ProfileReader) -> list[FidelityFinding]:
        """A summary may not claim more years than anything can back.

        The one number on a resume that nothing else on the page states, which
        is exactly why a model writes one whether or not it has grounds. On a
        real page it opened "com mais de 4 anos de experiencia" over an
        experience list whose oldest entry was March 2024, so the page argued
        with itself on one sheet and the reader only has to look down.

        A year of rounding is allowed. Two years and some months called three is
        a person rounding; called four it is a claim, and the entries underneath
        disprove it.

        Nothing is flagged for being too small. Somebody may describe the part
        of their career that counts rather than all of it, and it is their page.
        """
        claimed = stated_years(content.summary)

        if claimed is None:
            return []

        allowed = claimable_years(
            profile.header('en'), (profile.raw() or {}).get('experience')
        )

        if allowed is None:
            return [FidelityFinding(
                field='summary',
                value=f'{claimed} years',
                reason='nothing in the profile says how long this person has been working.',
            )]

        if claimed <= allowed + ROUNDING:
            return []

        return [FidelityFinding(
            field='summary',
            value=f'{claimed} years',
            reason=(
                f'the profile supports {allowed}: it neither states a longer span nor '
                f'carries entries reaching that far back.'
            ),
        )]

    @staticmethod
    def _check_gaps_are_not_claimed(content: ResumeContent) -> list[FidelityFinding]:
        """The page may not claim what the same answer calls missing.

        This one needs no profile, because it is a contradiction inside a single
        answer: the advice column says "you do not have Kubernetes, here is why
        it is worth learning" while the summary two inches away says "with
        experience in Kubernetes". Both were true of a real generation on
        production, on the same screen, at the same time.

        It catches what the checks above cannot. They compare names against the
        profile, and prose is deliberately exempt because rewriting prose is the
        job. But prose is exactly where a borrowed keyword lands: it reads
        naturally in a summary, nothing around it looks like a claim, and it is
        the first thing an interview opens with. `gaps` gives a candidate list
        that no heuristic could -- named technologies, chosen by a model that
        has just read both the posting and the profile -- so the match can be
        exact rather than clever.

        Short names are skipped. A two letter gap like "Go" cannot be told from
        an ordinary word by a word boundary, and a false positive here costs a
        retry somebody paid for.
        """
        missing = [
            normalise(gap.get('skill'))
            for gap in content.gaps
            if len(normalise(gap.get('skill'))) >= MINIMUM_GAP_NAME
        ]

        if not missing:
            return []

        claimed = {
            'summary': content.summary,
            **{
                f'experience[{position}].bullets': ' '.join(entry.get('bullets') or [])
                for position, entry in enumerate(content.experience)
            },
            **{
                f'projects[{position}].bullets': ' '.join(entry.get('bullets') or [])
                for position, entry in enumerate(content.projects)
            },
        }

        return [
            FidelityFinding(
                field=field,
                value=name,
                reason='the same answer lists this as something the profile is missing.',
            )
            for field, prose in claimed.items()
            for name in missing
            if re.search(rf'\b{re.escape(name)}\b', normalise(prose))
        ]

    @staticmethod
    def _check_skills(content: ResumeContent, index: _ProfileIndex) -> list[FidelityFinding]:
        findings = []

        for position, group in enumerate(content.skills):
            if not matches(group.get('label'), index.families):
                findings.append(FidelityFinding(
                    field=f'skills[{position}].label',
                    value=str(group.get('label') or ''),
                    reason='the profile has no such skill family.',
                ))

            for part in re.split(r'[,;]', str(group.get('technologies') or '')):
                if normalise(part) and not matches(part, index.technologies):
                    findings.append(FidelityFinding(
                        field=f'skills[{position}].technologies',
                        value=part.strip(),
                        reason='this technology is in no skill family of the profile.',
                    ))

        return findings
