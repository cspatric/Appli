"""Shared fixtures.

Two rules hold across the whole suite.

**No test calls a language model, and that now includes embeddings.** Every
generation path is exercised with a stub selector, so the suite is free, fast and
deterministic. What a real model does is measured separately, by `evaluation/`,
which is a measurement and not a test.

The provider keys are pinned empty in the settings fixtures, and they have to be:
the fields read the environment by default, so a developer with a real key in
`.env` had `build_services` embedding the whole profile on startup -- once per
test that builds an application. The suite went from 49 seconds to 402 and every
second of that was a billable call. A pinned empty key makes the rule the
docstring claims structurally true rather than a convention.

**Each test gets its own database and output directory.** The output directory
is under tmp_path; the database is a Postgres schema of its own, created and
dropped around the test.

A schema rather than a database because ``CREATE DATABASE`` cannot run inside a
transaction and takes about a second each time, which across this suite is
minutes of waiting for isolation that a ``search_path`` already provides.
Postgres puts every unqualified name in the first schema on that path, so a test
that talks to ``resumes`` talks to *its* ``resumes`` and cannot see anybody
else's -- and the teardown is one ``DROP SCHEMA CASCADE``.

The suite therefore needs a Postgres to talk to: ``docker compose up -d
postgres``, or ``DATABASE_URL`` pointing anywhere else. It fails loudly at
collection rather than one confusing error at a time if there is none.
"""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import psycopg
import pytest

from app import create_app
from app.config import Settings
from app.domain.models import ResumeContent
from app.infrastructure.latex.locator import CompilerLocator
from app.infrastructure.persistence.postgres import Database

from .oidc_provider import CLIENT_ID, CLIENT_SECRET, FakeIdentityProviderServer

FIXTURES = Path(__file__).parent / 'fixtures'

#: Where the suite looks for Postgres. The compose file publishes exactly this.
BASE_DSN = os.environ.get('TEST_DATABASE_URL') or os.environ.get(
    'DATABASE_URL', 'postgresql://resume:resume@localhost:5432/resume'
)


@pytest.fixture(scope='session')
def postgres() -> str:
    """The base connection, checked once.

    Skipping rather than erroring when there is nothing there: a contributor who
    has not started the compose stack should be told what to start, not handed a
    connection error per test.
    """
    try:
        with psycopg.connect(BASE_DSN, connect_timeout=5) as connection:
            connection.execute('SELECT 1')
    except psycopg.Error as unreachable:  # pragma: no cover - environment, not logic
        pytest.skip(f'No Postgres at {BASE_DSN}: {unreachable}. Try `docker compose up -d postgres`.')

    return BASE_DSN


@pytest.fixture
def database_url(postgres: str) -> Iterator[str]:
    """A schema of this test's own, on the shared server."""
    name = f'test_{uuid.uuid4().hex[:16]}'

    with psycopg.connect(postgres, autocommit=True) as connection:
        connection.execute(f'CREATE SCHEMA "{name}"')

    # `-c` and the setting with no space between them: this goes into a URI, and
    # a space would have to be encoded to survive the round trip.
    separator = '&' if '?' in postgres else '?'
    yield f'{postgres}{separator}options={quote(f"-csearch_path={name}")}'

    with psycopg.connect(postgres, autocommit=True) as connection:
        connection.execute(f'DROP SCHEMA "{name}" CASCADE')


@pytest.fixture
def database(database_url: str) -> Iterator[Database]:
    """A started pool on this test's schema, for a store built directly."""
    opened = Database(database_url, maximum=3)
    opened.start()

    yield opened

    opened.close()


#: What the stub selector returns: consistent with the fixture profile, so the
#: fidelity check finds nothing to complain about unless a test asks it to.
SAMPLE_CONTENT = ResumeContent(
    title='Backend Engineer | Python',
    summary='Backend engineer with production Python experience.',
    skills=[{'label': 'Backend', 'technologies': 'Python (FastAPI)'}],
    experience=[{
        'role': 'Acme | Back-End Engineer',
        'period': 'Mar 2025 – Present',
        'bullets': ['Built services in Python, cutting response times.'],
    }],
    projects=[{
        'name': 'Orbit | scheduling',
        'period': 'Jun 2025',
        'link': 'https://github.com/test/orbit',
        'bullets': ['Multi-tenant scheduling on PostgreSQL.'],
    }],
    education=[{
        'course': 'Bachelor’s in Software Engineering',
        'institution': 'Test University',
        'period': 'Jan 2024 – Present',
    }],
    certificates=[{'name': 'Meta Back-End Developer', 'institution': 'Meta', 'period': '2025'}],
    rationale='Prioritised the Python work.',
)

POSTING = (
    'Backend Engineer (Python) - Remote. Build services with FastAPI, model data in '
    'PostgreSQL, deploy with Docker. Observability and CI/CD expected.'
)


class StubSelector:
    """A ``ContentSelector`` that answers instantly and never spends money."""

    def __init__(self, content: ResumeContent | None = None, error: Exception | None = None) -> None:
        self.content = content or SAMPLE_CONTENT
        self.error = error
        self.calls: list[tuple[str, str, str | None]] = []
        self.attributed: list[tuple[str | None, int | None]] = []

    def select(
        self,
        job_posting: str,
        language: str,
        notes: str | None = None,
        owner: str | None = None,
        resume_id: int | None = None,
    ) -> ResumeContent:
        self.calls.append((job_posting, language, notes))
        # Recorded separately: nothing about the selection depends on these, and
        # a test asserting on `calls` should not have to know they exist.
        self.attributed.append((owner, resume_id))

        if self.error is not None:
            raise self.error

        return self.content


@pytest.fixture
def profile_path() -> Path:
    return FIXTURES / 'profile.yaml'


@pytest.fixture
def settings(tmp_path: Path, profile_path: Path, database_url: str) -> Settings:
    """Settings pointing at a throwaway schema and output directory."""
    return Settings(
        profile=profile_path,
        database_url=database_url,
        output=tmp_path / 'compilations',
        # Pointed at nothing on purpose: whether a developer happens to have run
        # `npm run build` must not change what the suite tests.
        frontend=tmp_path / 'no-build',
        secret_key='test-secret',
        background=False,
        oidc_provider_names=(),
        # Pinned for the same reason as the frontend path: a developer with
        # CREDITS_ENABLED in their .env must not change what the suite tests.
        credits_enabled=None,
        # No model, of any kind, from the suite. See the docstring.
        bedrock_api_key='',
        gemini_api_key='',
        pinecone_api_key='',
        # And no collector. Pinned for the same reason as the keys, and it is
        # the third time this class of leak has bitten: a field that reads the
        # environment by default makes the suite depend on whatever is in the
        # developer's own `.env`, so a test can pass in CI and fail on the
        # machine that wrote it.
        otlp_endpoint='',
    )


@pytest.fixture
def app(settings: Settings) -> Any:
    """The application with no sign-in configured: every route open."""
    application = create_app(settings)
    application.config['TESTING'] = True

    return application


@pytest.fixture
def client(app: Any) -> Any:
    return app.test_client()


@pytest.fixture
def stub_selector(app: Any) -> StubSelector:
    """Swap the real selector for the stub, everywhere it is reachable.

    Both the container and the already-built use case hold a reference, so both
    are replaced -- otherwise the route would use the stub and the queue would
    still call a model.
    """
    selector = StubSelector()
    services = app.extensions['resume_services']
    object.__setattr__(services, 'selector', selector)
    services.queue._use_case._selector = selector  # noqa: SLF001 - wiring, not behaviour

    return selector


@pytest.fixture
def identity_provider() -> Iterator[FakeIdentityProviderServer]:
    provider = FakeIdentityProviderServer()

    yield provider

    provider.stop()


@pytest.fixture
def secured_settings(
    tmp_path: Path,
    profile_path: Path,
    identity_provider: FakeIdentityProviderServer,
    monkeypatch: Any,
    database_url: str,
) -> Settings:
    """Settings with the fake provider configured, so sign-in is on."""
    monkeypatch.setenv('OIDC_FAKE_CLIENT_ID', CLIENT_ID)
    monkeypatch.setenv('OIDC_FAKE_CLIENT_SECRET', CLIENT_SECRET)
    monkeypatch.setenv('OIDC_FAKE_ISSUER', identity_provider.issuer)
    monkeypatch.setenv('OIDC_FAKE_LABEL', 'Fake IdP')

    return Settings(
        profile=profile_path,
        database_url=database_url,
        output=tmp_path / 'compilations',
        frontend=tmp_path / 'no-build',
        secret_key='test-secret',
        background=False,
        oidc_provider_names=('fake',),
        oidc_redirect_base='http://localhost:5000',
        credits_enabled=None,
        # No model, of any kind, from the suite. See the docstring.
        bedrock_api_key='',
        gemini_api_key='',
        pinecone_api_key='',
        # And no collector. Pinned for the same reason as the keys, and it is
        # the third time this class of leak has bitten: a field that reads the
        # environment by default makes the suite depend on whatever is in the
        # developer's own `.env`, so a test can pass in CI and fail on the
        # machine that wrote it.
        otlp_endpoint='',
    )


@pytest.fixture
def secured_app(secured_settings: Settings) -> Any:
    application = create_app(secured_settings)
    application.config['TESTING'] = True

    return application


@pytest.fixture
def secured_client(secured_app: Any) -> Any:
    return secured_app.test_client()


@pytest.fixture
def sign_in(identity_provider: FakeIdentityProviderServer) -> Any:
    """Drive a whole sign-in for a client, the way a browser would."""
    def run(client: Any, **recipe: Any) -> Any:
        for field_name, value in recipe.items():
            setattr(identity_provider.recipe, field_name, value)

        start = client.get('/auth/login/fake')
        query = {key: value[0] for key, value in parse_qs(urlparse(start.headers['Location']).query).items()}
        code = identity_provider.authorize(query)

        return client.get(f"/auth/callback/fake?code={code}&state={query['state']}")

    return run


@pytest.fixture
def post(client: Any) -> Any:
    """A state-changing request with the CSRF header a browser would send."""
    def run(target: Any, url: str, method: str = 'POST', **kwargs: Any) -> Any:
        cookie = target.get_cookie('XSRF-TOKEN')
        headers = {'X-CSRF-Token': cookie.value} if cookie else {}
        headers.update(kwargs.pop('headers', {}))

        return target.open(url, method=method, headers=headers, **kwargs)

    return run


@pytest.fixture(scope='session')
def has_latex() -> bool:
    return CompilerLocator().find() is not None


@pytest.fixture(autouse=True)
def _skip_without_latex(request: Any) -> None:
    """A machine with no TeX skips those tests rather than failing them."""
    if request.node.get_closest_marker('latex') and CompilerLocator().find() is None:
        pytest.skip('no LaTeX compiler on this machine')


@pytest.fixture
def clean_output(settings: Settings) -> Iterator[Path]:
    settings.output.mkdir(parents=True, exist_ok=True)

    yield settings.output

    shutil.rmtree(settings.output, ignore_errors=True)
