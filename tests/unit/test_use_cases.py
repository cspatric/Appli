"""The use cases, with every collaborator stubbed."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.application.content_selector import LlmContentSelector
from app.application.generate_resume import GenerateResume
from app.application.sign_in import SignIn
from app.domain.errors import AccessDenied, AuthenticationFailed, CompilationFailed, MalformedContent
from app.domain.models import Identity, LoginAttempt, ResumeContent, ResumeStatus
from app.infrastructure.llm.chain import ChainAnswer
from app.infrastructure.persistence.postgres_repository import PostgresResumeRepository
from app.infrastructure.profile.yaml_profile import YamlProfile


class StubChain:
    def __init__(self, payload):
        self.payload, self.prompt, self.schema = payload, None, None

    def structure(self, prompt, schema, system=None):
        self.prompt, self.schema = prompt, schema

        return ChainAnswer(payload=self.payload, provider='stub')


class StubChecker:
    def __init__(self, findings=()):
        self.findings = list(findings)

    def check(self, content):
        return self.findings


class StubRenderer:
    def render(self, content, language):
        return f'%tex {language}'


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


class TestContentSelector:
    @pytest.fixture
    def profile(self, profile_path):
        return YamlProfile(profile_path)

    def payload(self, **overrides):
        base = {'title': 'T', 'summary': 'A summary.', 'skills': [], 'experience': [], 'rationale': 'R'}
        base.update(overrides)

        return base

    def test_the_prompt_carries_the_material_and_the_posting(self, profile):
        chain = StubChain(self.payload())
        LlmContentSelector(profile, chain, StubChecker()).select('POSTING TEXT', 'en')

        assert 'POSTING TEXT' in chain.prompt
        assert 'Acme' in chain.prompt          # the material
        assert 'Python (FastAPI)' in chain.prompt  # the skills

    def test_the_shape_travels_as_a_schema_not_as_prose(self, profile):
        chain = StubChain(self.payload())
        LlmContentSelector(profile, chain, StubChecker()).select('posting', 'en')

        assert chain.schema['properties']['experience']['maxItems'] == 4

    def test_the_requested_language_is_named_in_the_prompt(self, profile):
        chain = StubChain(self.payload())
        LlmContentSelector(profile, chain, StubChecker()).select('posting', 'pt')

        assert 'Write everything in Portuguese' in chain.prompt

    def test_extra_instructions_reach_the_model(self, profile):
        chain = StubChain(self.payload())
        LlmContentSelector(profile, chain, StubChecker()).select('posting', 'en', 'Lean on RAG.')

        assert 'Lean on RAG.' in chain.prompt

    def test_an_answer_with_no_summary_is_rejected(self, profile):
        chain = StubChain(self.payload(summary=''))

        with pytest.raises(MalformedContent):
            LlmContentSelector(profile, chain, StubChecker()).select('posting', 'en')

    def test_the_fidelity_findings_travel_with_the_content(self, profile):
        from app.domain.models import FidelityFinding

        finding = FidelityFinding(field='skills[0]', value='Kubernetes', reason='invented')
        content = LlmContentSelector(profile, StubChain(self.payload()),
                                     StubChecker([finding])).select('posting', 'en')

        assert content.findings == [finding]
        assert content.provider == 'stub'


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
                                      job_posting='x' * 60, notes=None)
        GenerateResume(repository, self.Selector(), StubRenderer(), StubCompiler()).execute(resume_id)

        stored = repository.find(resume_id)
        assert stored.status is ResumeStatus.READY
        assert stored.title == 'Chosen'
        assert stored.token == 'token-dir'

    def test_a_model_failure_is_recorded_and_does_not_escape(self, repository):
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        selector = self.Selector(error=RuntimeError('quota exhausted'))

        GenerateResume(repository, selector, StubRenderer(), StubCompiler()).execute(resume_id)

        stored = repository.find(resume_id)
        assert stored.status is ResumeStatus.FAILED
        assert 'quota exhausted' in stored.error

    def test_the_tex_survives_a_compilation_failure(self, repository):
        # The model already answered and was paid for; that work is not thrown
        # away because LaTeX is missing.
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        compiler = StubCompiler(error=CompilationFailed('no compiler'))

        GenerateResume(repository, self.Selector(), StubRenderer(), compiler).execute(resume_id)

        stored = repository.find(resume_id)
        assert stored.status is ResumeStatus.FAILED
        assert stored.latex == '%tex en'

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
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        use_case, selector, _ = self.build(repository)

        assert use_case.choose_content(resume_id) is True
        assert use_case.choose_content(resume_id) is False
        assert selector.calls == 1

    def test_a_redelivered_task_does_not_recompile_a_pdf_that_exists(self, repository):
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        compiler = self.CountingCompiler(existing=Path('/tmp/token-dir/resume.pdf'))  # noqa: S108
        use_case, _, _ = self.build(repository, compiler=compiler)
        use_case.choose_content(resume_id)
        repository.update(resume_id, token='token-dir')

        assert use_case.compile(resume_id) is False
        assert compiler.calls == 0

    def test_but_it_does_recompile_one_that_aged_off_disk(self, repository):
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        use_case, _, compiler = self.build(repository)
        use_case.choose_content(resume_id)
        repository.update(resume_id, token='swept-away')

        assert use_case.compile(resume_id) is True
        assert compiler.calls == 1

    def test_a_retry_after_a_compilation_failure_reuses_the_paid_for_content(self, repository):
        # The exact case that justifies saving before compiling: the model
        # answered, LaTeX was missing, and the retry must not re-buy the answer.
        from app.domain.errors import CompilerMissing

        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        broken = self.CountingCompiler()
        broken.compile = lambda latex: (_ for _ in ()).throw(CompilerMissing('no compiler'))
        use_case, selector, _ = self.build(repository, compiler=broken)

        use_case.execute(resume_id)
        assert repository.find(resume_id).status is ResumeStatus.FAILED
        assert repository.find(resume_id).latex == '%tex en'

        use_case, _, _ = self.build(repository, selector=selector)
        use_case.execute(resume_id)

        assert selector.calls == 1
        assert repository.find(resume_id).status is ResumeStatus.READY

    def test_compiling_before_the_content_step_says_so(self, repository):
        from app.domain.errors import ResumeError

        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        use_case, _, _ = self.build(repository)

        with pytest.raises(ResumeError, match='content step has not run'):
            use_case.compile(resume_id)

    def test_a_failure_can_be_recorded_from_outside(self, repository):
        # A task that ran out of retries has nowhere else to write the outcome.
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        use_case, _, _ = self.build(repository)

        use_case.fail(resume_id, RuntimeError('gave up after 3 attempts'))

        assert repository.find(resume_id).status is ResumeStatus.FAILED
        assert 'gave up' in repository.find(resume_id).error
