"""The use cases, with every collaborator stubbed."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.application.generate_resume import GenerateResume
from app.application.sign_in import SignIn
from app.domain.errors import AccessDenied, AuthenticationFailed, CompilationFailed
from app.domain.models import Identity, LoginAttempt, ResumeContent, ResumeStatus
from app.infrastructure.llm.chain import ChainAnswer
from app.infrastructure.persistence.postgres_repository import PostgresResumeRepository


class StubChain:
    def __init__(self, payload):
        self.payload, self.prompt, self.schema = payload, None, None

    def structure(self, prompt, schema, system=None):
        self.prompt, self.schema = prompt, schema

        return ChainAnswer(payload=self.payload, provider='stub')


class StubChecker:
    def __init__(self, findings=()):
        self.findings = list(findings)

    def check(self, content, owner=None):
        self.owner = owner

        return self.findings

    def drop_covered_gaps(self, content, owner=None):
        return []


class StubRenderer:
    def render(self, content, language, template=None, owner=None):
        # ``owner`` is taken and remembered rather than ignored: the renderer
        # reads the header out of that account's profile, and a double that
        # drops the argument is a double that would not notice it going away.
        self.owner = owner

        return f'%tex {language} {template or "classic"}'


class StubCompiler:
    def __init__(self, error=None):
        self.error = error

    def is_available(self):
        return True

    def compile(self, latex):
        if self.error:
            raise self.error

        return Path('/tmp/token-dir/resume.pdf')  # noqa: S108 - never written, only its parent name is read

    def find_pdf(self, token):
        return None


class TestGenerateResume:
    @pytest.fixture
    def repository(self, database):
        return PostgresResumeRepository(database, 660)

    class Selector:
        def __init__(self, content=None, error=None):
            self.content, self.error = content or ResumeContent(title='Chosen', summary='S'), error

        def select(self, posting, language, notes=None, owner=None, resume_id=None):
            if self.error:
                raise self.error

            return self.content

    def test_a_finished_generation_is_ready_and_titled_by_the_model(self, repository):
        resume_id = repository.create(title='placeholder', language='en',
                                      job_posting='x' * 60, notes=None).id
        GenerateResume(repository, self.Selector(), StubRenderer(), StubCompiler()).execute(resume_id)

        stored = repository.find(resume_id)
        assert stored.status is ResumeStatus.READY
        assert stored.title == 'Chosen'
        assert stored.token == 'token-dir'

    def test_a_model_failure_is_recorded_and_does_not_escape(self, repository):
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        selector = self.Selector(error=RuntimeError('quota exhausted'))

        GenerateResume(repository, selector, StubRenderer(), StubCompiler()).execute(resume_id)

        stored = repository.find(resume_id)
        assert stored.status is ResumeStatus.FAILED
        assert 'quota exhausted' in stored.error

    def test_the_tex_survives_a_compilation_failure(self, repository):
        # The model already answered and was paid for; that work is not thrown
        # away because LaTeX is missing.
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        compiler = StubCompiler(error=CompilationFailed('no compiler'))

        GenerateResume(repository, self.Selector(), StubRenderer(), compiler).execute(resume_id)

        stored = repository.find(resume_id)
        assert stored.status is ResumeStatus.FAILED
        assert stored.latex == '%tex en classic'

    def test_a_missing_resume_is_not_an_error(self, repository):
        GenerateResume(repository, self.Selector(), StubRenderer(), StubCompiler()).execute(999)


class TestSignIn:
    class Provider:
        name, label = 'fake', 'Fake'

        def __init__(self, identity=None):
            self.identity = identity or Identity(issuer='iss', subject='42', email='a@b.com',
                                                 email_verified=True, name='A')
            self.seen = None

        def is_available(self):
            return True

        def authorization_url(self, attempt):
            return f'https://provider.example/auth?state={attempt.state}'

        def exchange(self, code, attempt):
            self.seen = (code, attempt)

            return self.identity

    class Store:
        def __init__(self):
            self.issued = {}

        def issue(self, attempt, ttl_seconds):
            self.issued[attempt.state] = attempt

        def consume(self, state):
            return self.issued.pop(state, None)

    def build(self, provider=None, allowed=()):
        provider = provider or self.Provider()
        store = self.Store()

        return SignIn({'fake': provider}, store, allowed_emails=allowed, attempt_ttl=600), provider, store

    def test_starting_remembers_the_attempt(self):
        sign_in, _, store = self.build()

        url = sign_in.start('fake')

        assert len(store.issued) == 1
        assert list(store.issued)[0] in url

    def test_every_attempt_gets_its_own_secrets(self):
        sign_in, _, store = self.build()
        sign_in.start('fake')
        sign_in.start('fake')

        attempts = list(store.issued.values())
        assert attempts[0].nonce != attempts[1].nonce
        assert attempts[0].verifier != attempts[1].verifier

    def test_an_unknown_provider_is_refused(self):
        sign_in, _, _ = self.build()

        with pytest.raises(AuthenticationFailed):
            sign_in.start('microsoft')

    def test_a_state_that_did_not_start_here_is_refused(self):
        sign_in, _, _ = self.build()

        with pytest.raises(AuthenticationFailed, match='did not start here'):
            sign_in.complete('fake', code='c', state='invented')

    def test_a_state_belonging_to_another_provider_is_refused(self):
        sign_in, provider, store = self.build()
        sign_in.start('fake')
        state = list(store.issued)[0]
        store.issued[state] = LoginAttempt(state=state, provider='other', nonce='n',
                                           verifier='v', redirect_to='/')

        with pytest.raises(AuthenticationFailed, match='different provider'):
            sign_in.complete('fake', code='c', state=state)

    def test_an_unverified_address_cannot_sign_in(self):
        unverified = self.Provider(Identity(issuer='iss', subject='42', email='a@b.com',
                                            email_verified=False, name='A'))
        sign_in, _, store = self.build(unverified)
        sign_in.start('fake')

        with pytest.raises(AccessDenied, match='not verified'):
            sign_in.complete('fake', code='c', state=list(store.issued)[0])

    def test_an_address_off_the_allow_list_cannot_sign_in(self):
        sign_in, _, store = self.build(allowed=('someone@else.com',))
        sign_in.start('fake')

        with pytest.raises(AccessDenied, match='allow list'):
            sign_in.complete('fake', code='c', state=list(store.issued)[0])

    def test_the_landing_page_survives_the_round_trip(self):
        sign_in, _, store = self.build()
        sign_in.start('fake', redirect_to='/somewhere')

        _, target = sign_in.complete('fake', code='c', state=list(store.issued)[0])

        assert target == '/somewhere'


class TestIdempotency:
    """What makes at-least-once delivery affordable.

    With ``acks_late``, a broker reissues a task whose worker died. Without these
    guards, a crash between "the model answered" and "the message was
    acknowledged" buys the same resume twice.
    """

    @pytest.fixture
    def repository(self, database):
        return PostgresResumeRepository(database, 660)

    class CountingSelector:
        def __init__(self):
            self.calls = 0

        def select(self, posting, language, notes=None, owner=None, resume_id=None):
            self.calls += 1

            return ResumeContent(title='Chosen', summary='A summary.')

    class CountingCompiler:
        def __init__(self, existing: Path | None = None):
            self.calls = 0
            self.existing = existing

        def is_available(self):
            return True

        def compile(self, latex):
            self.calls += 1

            return Path('/tmp/token-dir/resume.pdf')  # noqa: S108 - never written

        def find_pdf(self, token):
            return self.existing

    def build(self, repository, selector=None, compiler=None):
        selector = selector or self.CountingSelector()
        compiler = compiler or self.CountingCompiler()

        return GenerateResume(repository, selector, StubRenderer(), compiler), selector, compiler

    def test_a_redelivered_task_does_not_call_the_model_twice(self, repository):
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        use_case, selector, _ = self.build(repository)

        assert use_case.choose_content(resume_id) is True
        assert use_case.choose_content(resume_id) is False
        assert selector.calls == 1

    def test_a_redelivered_task_does_not_recompile_a_pdf_that_exists(self, repository):
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        compiler = self.CountingCompiler(existing=Path('/tmp/token-dir/resume.pdf'))  # noqa: S108
        use_case, _, _ = self.build(repository, compiler=compiler)
        use_case.choose_content(resume_id)
        repository.update(resume_id, token='token-dir')

        assert use_case.compile(resume_id) is False
        assert compiler.calls == 0

    def test_but_it_does_recompile_one_that_aged_off_disk(self, repository):
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        use_case, _, compiler = self.build(repository)
        use_case.choose_content(resume_id)
        repository.update(resume_id, token='swept-away')

        assert use_case.compile(resume_id) is True
        assert compiler.calls == 1

    def test_a_retry_after_a_compilation_failure_reuses_the_paid_for_content(self, repository):
        # The exact case that justifies saving before compiling: the model
        # answered, LaTeX was missing, and the retry must not re-buy the answer.
        from app.domain.errors import CompilerMissing

        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        broken = self.CountingCompiler()
        broken.compile = lambda latex: (_ for _ in ()).throw(CompilerMissing('no compiler'))
        use_case, selector, _ = self.build(repository, compiler=broken)

        use_case.execute(resume_id)
        assert repository.find(resume_id).status is ResumeStatus.FAILED
        assert repository.find(resume_id).latex == '%tex en classic'

        use_case, _, _ = self.build(repository, selector=selector)
        use_case.execute(resume_id)

        assert selector.calls == 1
        assert repository.find(resume_id).status is ResumeStatus.READY

    def test_compiling_before_the_content_step_says_so(self, repository):
        from app.domain.errors import ResumeError

        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        use_case, _, _ = self.build(repository)

        with pytest.raises(ResumeError, match='content step has not run'):
            use_case.compile(resume_id)

    def test_a_failure_can_be_recorded_from_outside(self, repository):
        # A task that ran out of retries has nowhere else to write the outcome.
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        use_case, _, _ = self.build(repository)

        use_case.fail(resume_id, RuntimeError('gave up after 3 attempts'))

        assert repository.find(resume_id).status is ResumeStatus.FAILED
        assert 'gave up' in repository.find(resume_id).error


class TestTheJudgementSurvivesBeingStored:
    """The half of a generation that is about the candidate, not the page.

    This exists because it did not survive. `as_dict` — the one path to the
    database — listed the score, the summary and the coverage areas and quietly
    left out `strengths` and `gaps`. The model answered, the parser read it, and
    the write dropped it.

    What made that invisible for a day is the page above it: an absent list and
    an empty one look the same to a reader, so "nothing the vacancy asks for is
    missing from your profile" was printed over a field that had been thrown
    away. Every résumé in the database said it.
    """

    def test_every_judged_field_reaches_the_dictionary_that_is_stored(self):
        from app.domain.models import ResumeContent

        content = ResumeContent.from_model_output({
            'title': 'Engineer', 'summary': 'Sums up.',
            'match_score': 4,
            'match_summary': 'Half of it.',
            'strengths': ['FastAPI'],
            'gaps': [{'skill': 'Kafka', 'why': 'You already queue with Celery.'}],
            'coverage': [
                {'area': 'Backend', 'required': 9, 'covered': 8},
                {'area': 'Infra', 'required': 7, 'covered': 3},
                {'area': 'Data', 'required': 6, 'covered': 6},
            ],
        })

        stored = content.as_dict()

        assert stored['match_score'] == 4
        assert stored['match_summary'] == 'Half of it.'
        assert stored['strengths'] == ['FastAPI']
        # `kind` comes back on every gap, defaulted when the model did not say:
        # it is what decides whether a roadmap can honestly offer a step for it.
        assert stored['gaps'] == [
            {'skill': 'Kafka', 'why': 'You already queue with Celery.', 'kind': 'skill'},
        ]
        assert len(stored['coverage']) == 3

    def test_and_comes_back_out_of_it_unchanged(self):
        # A round trip, because the page reads what was stored and not what the
        # model said. The two were different for every résumé generated.
        from app.domain.models import ResumeContent

        content = ResumeContent.from_model_output({
            'title': 't', 'summary': 's', 'match_score': 7, 'match_summary': 'why',
            'strengths': ['One', 'Two'],
            'gaps': [{'skill': 'Terraform', 'why': 'Because.'}],
        })

        again = ResumeContent.from_dict(content.as_dict())

        assert again.strengths == ['One', 'Two']
        assert again.gaps == [{'skill': 'Terraform', 'why': 'Because.', 'kind': 'skill'}]
        assert again.match_score == 7

    def test_the_schema_will_not_accept_silence_about_either_list(self):
        """An empty list is an answer; a missing one is a model that skipped it.

        Required is what makes the difference legible. Without it, the honest
        "nothing is missing" and the failure that produced this bug are the same
        response.
        """
        from app.domain.resume_schema import resume_schema

        required = set(resume_schema()['required'])

        assert {'gaps', 'strengths', 'match_score', 'match_summary'} <= required

    def test_the_prompt_asks_for_them_and_not_only_the_schema(self):
        """A small model skims a field description and follows the prompt.

        The lesson is already written into `read_posting.py`, where leaving the
        instruction only in the schema brought every gap back as "the posting
        requires X and the profile does not have it". Here the prompt described
        the résumé and nothing else, so the judgement rode entirely on field
        descriptions.
        """
        import inspect

        from app.application import selection_graph

        source = inspect.getsource(selection_graph)

        for asked in ('match_score', 'strengths', '`gaps`', 'coverage', '`odds`', '`tips`'):
            assert asked in source, f'the prompt never mentions {asked}'


class TestWhatIsPrintedOverThePage:
    """The two answers that are read before the résumé itself.

    `odds` is a number over somebody's application and `tips` is the advice
    under it, so both are parsed defensively: a model that answers 950, or a
    question with no answer, must not reach the page.
    """

    def test_the_chance_is_clamped_to_something_that_can_be_printed(self):
        from app.domain.models import ResumeContent

        assert ResumeContent.from_model_output({'odds': 950}).odds == 100
        assert ResumeContent.from_model_output({'odds': -4}).odds == 0
        # Not a number at all: the page says nothing rather than "NaN%".
        assert ResumeContent.from_model_output({'odds': 'high'}).odds == 0
        assert ResumeContent.from_model_output({'odds': 63}).odds == 63

    def test_a_question_with_no_answer_is_not_a_card(self):
        # A heading with nothing under it reads as a card that failed to load,
        # which is worse than one fewer card.
        from app.domain.models import ResumeContent

        content = ResumeContent.from_model_output({
            'tips': [
                {'question': 'What do I write in the message?', 'answer': 'Lead with the Celery work.'},
                {'question': 'And this one?', 'answer': '   '},
                {'answer': 'An answer to nothing.'},
            ],
        })

        assert content.tips == [
            {'question': 'What do I write in the message?', 'answer': 'Lead with the Celery work.'},
        ]

    def test_no_more_than_the_six_the_page_has_room_for(self):
        from app.domain.models import ResumeContent

        many = [{'question': f'Q{index}?', 'answer': 'A.'} for index in range(12)]

        assert len(ResumeContent.from_model_output({'tips': many}).tips) == 6

    def test_both_survive_the_trip_to_the_database_and_back(self):
        # The bug this class of test exists for: `as_dict` is the one path to
        # storage, and a field left off it is answered by the model, parsed,
        # and then thrown away.
        from app.domain.models import ResumeContent

        content = ResumeContent.from_model_output({
            'odds': 42,
            'tips': [{'question': 'Worth applying?', 'answer': 'Yes, with the gap named.'}],
        })

        again = ResumeContent.from_dict(content.as_dict())

        assert again.odds == 42
        assert again.tips == [{'question': 'Worth applying?', 'answer': 'Yes, with the gap named.'}]

    def test_the_schema_asks_for_both_rather_than_hoping(self):
        from app.domain.resume_schema import resume_schema

        assert {'odds', 'tips'} <= set(resume_schema()['required'])
