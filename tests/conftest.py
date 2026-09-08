"""Shared fixtures.

Two rules hold across the whole suite.

**No test calls a language model.** Every generation path is exercised with a
stub selector, so the suite is free, fast and deterministic. What a real model
does is measured separately, by `evaluation/`, which is a measurement and not a
test.

**Each test gets its own database and output directory**, under tmp_path, so
nothing leaks between tests and a failing run leaves the developer's own data
alone.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from app import create_app
from app.config import Settings
from app.domain.models import ResumeContent
from app.infrastructure.latex.locator import CompilerLocator

from .oidc_provider import CLIENT_ID, CLIENT_SECRET, FakeIdentityProviderServer

FIXTURES = Path(__file__).parent / 'fixtures'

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

    def select(self, job_posting: str, language: str, notes: str | None = None) -> ResumeContent:
        self.calls.append((job_posting, language, notes))

        if self.error is not None:
            raise self.error

        return self.content


@pytest.fixture
def profile_path() -> Path:
    return FIXTURES / 'profile.yaml'


@pytest.fixture
def settings(tmp_path: Path, profile_path: Path) -> Settings:
    """Settings pointing at a throwaway database and output directory."""
    return Settings(
        profile=profile_path,
        database=tmp_path / 'resumes.sqlite',
        output=tmp_path / 'compilations',
        # Pointed at nothing on purpose: whether a developer happens to have run
        # `npm run build` must not change what the suite tests.
        frontend=tmp_path / 'no-build',
        secret_key='test-secret',
        background=False,
        oidc_provider_names=(),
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
    tmp_path: Path, profile_path: Path, identity_provider: FakeIdentityProviderServer, monkeypatch: Any
) -> Settings:
    """Settings with the fake provider configured, so sign-in is on."""
    monkeypatch.setenv('OIDC_FAKE_CLIENT_ID', CLIENT_ID)
    monkeypatch.setenv('OIDC_FAKE_CLIENT_SECRET', CLIENT_SECRET)
    monkeypatch.setenv('OIDC_FAKE_ISSUER', identity_provider.issuer)
    monkeypatch.setenv('OIDC_FAKE_LABEL', 'Fake IdP')

    return Settings(
        profile=profile_path,
        database=tmp_path / 'resumes.sqlite',
        output=tmp_path / 'compilations',
        frontend=tmp_path / 'no-build',
        secret_key='test-secret',
        background=False,
        oidc_provider_names=('fake',),
        oidc_redirect_base='http://localhost:5000',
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
