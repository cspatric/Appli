"""The check that makes "do not invent anything" enforceable rather than hoped for."""

from __future__ import annotations

import pytest

from app.domain.fidelity import ProfileFidelityChecker, normalise, years_in
from app.domain.models import ResumeContent
from app.infrastructure.profile.yaml_profile import YamlProfile


@pytest.fixture
def checker(profile_path):
    return ProfileFidelityChecker(YamlProfile(profile_path))


def content(**overrides) -> ResumeContent:
    base = {
        'title': 'Backend Engineer',
        'summary': 'A summary.',
        'skills': [{'label': 'Backend', 'technologies': 'Python (FastAPI)'}],
        'experience': [{'role': 'Acme | Back-End Engineer', 'period': 'Mar 2025 – Present', 'bullets': []}],
        'projects': [],
        'education': [],
        'certificates': [],
    }
    base.update(overrides)

    return ResumeContent(**base)


class TestNormalisation:
    def test_strips_accents_and_punctuation(self):
        assert normalise('Formação Acadêmica!') == 'formacao academica'

    def test_apostrophes_vanish_rather_than_splitting_a_word(self):
        # The profile writes the curly one, models return the straight one. As
        # spaces they gave "bachelor s" and "bachelors", and the correct name was
        # flagged as an invention.
        assert normalise("Bachelor's") == normalise('Bachelor’s') == 'bachelors'

    def test_years_survive_a_translated_period(self):
        assert years_in('Mar 2025 – Present') == {'2025'}
        assert years_in('mar 2025 – atual') == {'2025'}


class TestFaithfulContent:
    def test_content_drawn_from_the_profile_raises_nothing(self, checker):
        assert checker.check(content()) == []

    def test_a_translated_period_is_not_an_invention(self, checker):
        # Same period, other language. Demanding the exact string would call
        # translation a lie.
        findings = checker.check(content(
            experience=[{'role': 'Acme | Engenheiro Back-End', 'period': 'mar 2025 – atual', 'bullets': []}]
        ))

        assert findings == []

    def test_a_shortened_institution_name_is_accepted(self, checker):
        findings = checker.check(content(
            education=[{'course': 'Bachelor’s in Software Engineering',
                        'institution': 'Test University', 'period': 'Jan 2024'}]
        ))

        assert findings == []

    def test_a_technology_written_differently_is_accepted(self, checker):
        # The profile says "PostgreSQL (and pgvector)".
        findings = checker.check(content(
            skills=[{'label': 'Databases', 'technologies': 'PostgreSQL (pgvector)'}]
        ))

        assert findings == []


class TestInventedContent:
    def test_an_unknown_company_is_caught(self, checker):
        findings = checker.check(content(
            experience=[{'role': 'Initech | Engineer', 'period': 'Mar 2025', 'bullets': []}]
        ))

        assert [f.field for f in findings] == ['experience[0].role']
        assert 'no experience in the profile carries this company' in findings[0].reason

    def test_a_stretched_period_is_caught(self, checker):
        findings = checker.check(content(
            experience=[{'role': 'Acme | Engineer', 'period': 'Mar 2019 – Present', 'bullets': []}]
        ))

        assert findings[0].field == 'experience[0].period'
        assert '2019' in findings[0].reason

    def test_an_invented_technology_is_caught(self, checker):
        findings = checker.check(content(
            skills=[{'label': 'Backend', 'technologies': 'Python (FastAPI), Kubernetes'}]
        ))

        assert [f.value for f in findings] == ['Kubernetes']

    def test_a_short_invented_name_does_not_hide_inside_a_real_one(self, checker):
        # By substring, "Go" matches "Django". Word-set matching is what stops
        # an invented language from sailing through.
        findings = checker.check(content(skills=[{'label': 'Backend', 'technologies': 'Go'}]))

        assert [f.value for f in findings] == ['Go']

    def test_an_unknown_project_is_caught(self, checker):
        findings = checker.check(content(
            projects=[{'name': 'Nebula | invented', 'period': 'Jun 2025', 'bullets': []}]
        ))

        assert findings[0].field == 'projects[0].name'

    def test_a_link_not_in_the_profile_is_caught(self, checker):
        findings = checker.check(content(
            projects=[{'name': 'Orbit | scheduling', 'period': 'Jun 2025',
                       'link': 'https://evil.example.com/x', 'bullets': []}]
        ))

        assert [f.field for f in findings] == ['projects[0].link']

    def test_education_promoted_into_experience_is_caught(self, checker):
        # The real regression: a model put a technical course in the experience
        # section, as if the school had employed the candidate.
        findings = checker.check(content(
            experience=[{'role': 'Test University | Bachelor’s in Software Engineering',
                         'period': 'Jan 2024', 'bullets': []}]
        ))

        assert findings and findings[0].field == 'experience[0].role'

    def test_an_unknown_skill_family_is_caught(self, checker):
        findings = checker.check(content(
            skills=[{'label': 'Quantum Computing', 'technologies': 'Python (FastAPI)'}]
        ))

        assert [f.field for f in findings] == ['skills[0].label']


class TestThePageMayNotClaimWhatTheAnswerCallsMissing:
    """The contradiction that was live on production.

    One generation reported "you are missing Kubernetes, here is why it is worth
    learning" and printed "with experience in Kubernetes" in the summary two
    inches away, on the same screen. The checks above could not see it: they
    compare names against the profile, and prose is deliberately exempt because
    rewriting prose is the job. `gaps` is what makes it checkable -- a list of
    named technologies, from a model that has just read both documents, so the
    match can be exact rather than clever.
    """

    def claiming(self, **overrides) -> ResumeContent:
        base = {
            'summary': 'Backend engineer with experience in Kubernetes and Python.',
            'gaps': [{'skill': 'Kubernetes', 'kind': 'skill'}],
        }
        base.update(overrides)

        return ResumeContent(**base)

    @staticmethod
    def contradictions(found):
        return [one for one in found if one.reason.startswith('the same answer')]

    def test_a_summary_claiming_a_gap_is_a_finding(self, checker):
        found = self.contradictions(checker.check(self.claiming()))

        assert [(one.field, one.value) for one in found] == [('summary', 'kubernetes')]

    def test_and_so_is_a_bullet(self, checker):
        found = checker.check(self.claiming(
            summary='Backend engineer.',
            experience=[{'role': 'Acme | Engineer', 'period': '2024',
                         'bullets': ['Deployed the platform onto Kubernetes']}],
        ))

        assert [one.field for one in self.contradictions(found)] == ['experience[0].bullets']

    def test_a_page_that_does_not_claim_it_is_clean(self, checker):
        found = checker.check(self.claiming(summary='Backend engineer with Docker and Python.'))

        assert self.contradictions(found) == []

    def test_the_word_has_to_stand_alone(self, checker):
        # Substring matching would flag "Terraformer" for a gap called
        # "Terraform", and every false positive costs a retry somebody paid for.
        found = checker.check(self.claiming(
            summary='Shipped a Terraformer tool.',
            gaps=[{'skill': 'Terraform', 'kind': 'skill'}],
        ))

        assert self.contradictions(found) == []

    def test_two_letter_names_are_left_alone(self, checker):
        """"Go" is a language and it is also a word, and a boundary cannot tell
        them apart. One missed finding beats a retry spent on a good sentence."""
        found = checker.check(self.claiming(
            summary='Go to production weekly.', gaps=[{'skill': 'Go', 'kind': 'skill'}],
        ))

        assert self.contradictions(found) == []

    def test_no_gaps_means_nothing_to_contradict(self, checker):
        assert self.contradictions(checker.check(self.claiming(gaps=[]))) == []


class TestASummaryMayNotClaimYearsNothingBacks:
    """The number a page opens with, checked against what can back it.

    Production wrote "com mais de 4 anos de experiencia" for a profile stating
    no span and carrying no entry older than March 2024, and printed it directly
    above that experience list. Nothing in the checks above looks at prose
    numbers, so it went out clean.
    """

    def summary(self, text: str) -> ResumeContent:
        return ResumeContent(summary=text)

    def years(self, found):
        return [one for one in found if one.field == 'summary' and 'years' in one.value]

    def test_a_span_the_profile_cannot_back_is_a_finding(self, checker):
        found = self.years(checker.check(self.summary('Engenheiro com 40 anos de experiencia')))

        assert len(found) == 1
        assert 'the profile supports' in found[0].reason

    def test_a_span_it_can_is_not(self, checker, profile_path):
        from app.domain.experience import claimable_years
        from app.infrastructure.profile.yaml_profile import YamlProfile

        profile = YamlProfile(profile_path)
        allowed = claimable_years(profile.header('en'), profile.raw().get('experience'))

        assert self.years(checker.check(self.summary(f'Engineer with {allowed} years'))) == []

    def test_a_year_of_rounding_is_allowed(self, checker, profile_path):
        """Two years and some months called three is a person rounding. Called
        four it is a claim, and the dates underneath disprove it."""
        from app.domain.experience import ROUNDING, claimable_years
        from app.infrastructure.profile.yaml_profile import YamlProfile

        profile = YamlProfile(profile_path)
        allowed = claimable_years(profile.header('en'), profile.raw().get('experience'))

        assert self.years(checker.check(self.summary(f'{allowed + ROUNDING} years'))) == []
        assert self.years(checker.check(self.summary(f'{allowed + ROUNDING + 1} years')))

    def test_naming_no_span_is_never_a_finding(self, checker):
        assert self.years(checker.check(self.summary('Engenheiro de software backend'))) == []

    def test_and_claiming_less_is_not_either(self, checker):
        # Somebody may describe the part of their career that counts. It is
        # their page and a resume is allowed to be modest.
        assert self.years(checker.check(self.summary('Um ano em pagamentos'))) == []


class TestAGapThatIsNotAGap:
    """The other direction: a page telling somebody to learn what they have.

    This is not hypothetical. The questions asked before a generation write a
    confirmed skill straight into the profile; on the very next call the model
    was given that profile, was asked to leave out what the material covers,
    and still returned the freshly written skill as missing — under a heading
    that reads "what the vacancy wants and you do not have yet", with a button
    offering to put it on a learning roadmap.
    """

    def test_a_skill_the_profile_lists_is_not_missing(self, checker):
        page = content(gaps=[
            {'skill': 'Redis', 'why': 'Would be worth learning.'},
            {'skill': 'Kubernetes', 'why': 'You already ship in Docker.'},
        ])

        dropped = checker.drop_covered_gaps(page)

        assert dropped == ['Redis']
        assert [gap['skill'] for gap in page.gaps] == ['Kubernetes']

    def test_and_neither_is_one_only_a_project_names(self, checker):
        # A person who tagged a project with something and never added it to a
        # skill family still has it. Reading their profile more narrowly than
        # they wrote it is how this bug happens twice.
        page = content(gaps=[{'skill': 'PostgreSQL', 'why': 'Databases matter.'}])

        assert checker.drop_covered_gaps(page) == ['PostgreSQL']
        assert page.gaps == []

    def test_a_near_miss_is_still_a_gap(self, checker):
        # "PHP puro" is not "PHP (Laravel)": the framework is the thing they
        # have, and dropping the gap would hide something real.
        page = content(gaps=[{'skill': 'PHP puro', 'why': 'Same language, no framework.'}])

        assert checker.drop_covered_gaps(page) == []
        assert [gap['skill'] for gap in page.gaps] == ['PHP puro']

    def test_an_empty_list_is_left_alone_without_reading_the_profile(self, checker):
        page = content(gaps=[])

        assert checker.drop_covered_gaps(page) == []
