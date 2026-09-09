"""Error responses, and the MCP surface."""

from __future__ import annotations

import pytest

from tests.conftest import POSTING


class TestErrorResponses:
    """Signed out on purpose, which is also what makes these tests run.

    They register a route on the application and then call it, and a Flask
    application refuses new routes once it has handled a request. The shared
    ``client`` fixture signs in — a real POST — before the test body starts, so
    every one of these died on the decorator rather than on its assertion. None
    of them is about a session: an error handler answers the same to anybody,
    and ``anonymous`` is a client that has not spoken yet.
    """

    def test_an_unexpected_failure_on_the_api_answers_json(self, app, anonymous):
        # The document promises ErrorResponse everywhere; HTML at the moment
        # something breaks is a contract broken when it matters most.
        @app.get('/api/boom')
        def boom():
            raise RuntimeError('internal detail nobody outside should read')

        answer = anonymous.get('/api/boom')

        assert answer.status_code == 500
        assert answer.headers['Content-Type'].startswith('application/json')

    def test_and_it_does_not_leak_the_detail(self, app, anonymous):
        @app.get('/api/boom2')
        def boom():
            raise RuntimeError('/home/someone/secret/path.sqlite')

        assert 'secret' not in answer_text(anonymous, '/api/boom2')

    def test_a_named_domain_failure_keeps_its_message(self, app, anonymous):
        from app.domain.errors import CompilerMissing

        @app.get('/api/missing-latex')
        def missing():
            raise CompilerMissing('No LaTeX compiler found. Install tectonic or pdflatex.')

        answer = anonymous.get('/api/missing-latex')

        assert answer.status_code == 500
        assert 'Install tectonic' in answer.get_json()['error']

    def test_a_404_on_the_api_is_json_too(self, client):
        answer = client.get('/api/nothing-here')

        assert answer.status_code == 404
        assert answer.get_json()['error']

    def test_a_refused_identity_is_a_403_with_its_reason(self, app, anonymous):
        from app.domain.errors import AccessDenied

        @app.get('/api/denied')
        def denied():
            raise AccessDenied('stranger@example.com is not on the allow list.')

        answer = anonymous.get('/api/denied')

        assert answer.status_code == 403
        assert 'allow list' in answer.get_json()['error']

    def test_a_sign_in_that_did_not_check_out_is_a_401(self, app, anonymous):
        from app.domain.errors import AuthenticationFailed

        @app.get('/api/bad-sign-in')
        def bad():
            raise AuthenticationFailed('This sign-in did not start here.')

        answer = anonymous.get('/api/bad-sign-in')

        assert answer.status_code == 401
        assert 'did not start here' in answer.get_json()['error']

    def test_an_unexpected_failure_on_a_page_keeps_flasks_html(self, app):
        # A person looking at a browser is better served by it than by JSON.
        @app.get('/a-page')
        def page():
            raise RuntimeError('boom')

        app.config['PROPAGATE_EXCEPTIONS'] = False
        answer = app.test_client().get('/a-page')

        assert answer.status_code == 500
        assert answer.headers['Content-Type'].startswith('text/html')

    def test_an_unknown_page_path_is_the_application(self, client):
        # Not a 404 any more, and that is the point of the catch-all in
        # `spa.py`: the front end's routes are real paths now, so `/not-a-page`
        # is indistinguishable from `/generate/4` to this server and both have
        # to be answered with the same document. The application decides what
        # `/not-a-page` means once it is running.
        answer = client.get('/not-a-page')

        assert answer.status_code == 200
        assert answer.headers['Content-Type'].startswith('text/html')

    def test_but_an_unknown_api_path_is_still_a_404_in_json(self, client):
        # The half the catch-all must not swallow. A mistyped endpoint answered
        # with a page of HTML and a 200 leaves the caller unable to tell a wrong
        # URL from a wrong answer.
        answer = client.get('/api/not-a-route')

        assert answer.status_code == 404
        assert answer.headers['Content-Type'].startswith('application/json')


def answer_text(client, url: str) -> str:
    return client.get(url).get_data(as_text=True)


class TestMcpSurface:
    """The MCP tools, called as an assistant would call them."""

    @pytest.fixture
    def mcp(self, settings, monkeypatch, stub_selector):
        import importlib

        from app.application.container import build_services

        mcp_server = importlib.import_module('app.presentation.mcp.server')

        services = build_services(settings)
        object.__setattr__(services, 'selector', stub_selector)
        services.queue._use_case._selector = stub_selector
        monkeypatch.setattr(mcp_server, '_services', services)

        return mcp_server

    def test_the_material_tool_reports_what_exists(self, mcp):
        material = mcp.profile_material(language='en')

        assert 'Acme — Back-End Engineer (Mar 2025 – Present)' in material['experience']
        assert 'Backend' in material['skills']

    def test_an_unknown_language_falls_back_rather_than_failing(self, mcp):
        assert mcp.profile_material(language='klingon')['header']['name'] == 'Test Person'

    def test_a_posting_too_short_is_refused_with_a_reason(self, mcp):
        answer = mcp.build_resume(job_posting='too short')

        assert answer['ok'] is False
        assert 'at least 40 characters' in answer['error']

    def test_building_returns_the_choices_and_what_does_not_check_out(self, mcp):
        answer = mcp.build_resume(job_posting=POSTING, language='en')

        assert answer['ok'] is True
        assert answer['title'] == 'Backend Engineer | Python'
        assert answer['unsupported_claims'] == []
        assert 'Acme | Back-End Engineer' in answer['experience']

    def test_the_listing_is_an_object_not_a_bare_list(self, mcp):
        # A client that reads only the first content block would otherwise see
        # one resume and believe it was the only one.
        mcp.build_resume(job_posting=POSTING)

        listing = mcp.list_resumes(how_many=5)

        assert listing['count'] == 1
        assert isinstance(listing['resumes'], list)

    def test_the_listing_size_is_bounded(self, mcp):
        assert mcp.list_resumes(how_many=10_000)['count'] <= 50
