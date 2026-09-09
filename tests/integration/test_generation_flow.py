"""The generation path, end to end, with the model stubbed out.

Everything else is real: the routes, Pydantic validation, SQLite, the Jinja
template and -- where the machine has a compiler -- pdflatex itself. The model is
the one part replaced, because it costs money and answers differently every time.
"""

from __future__ import annotations

import pytest

from tests.conftest import POSTING, sign_in_as


class TestValidation:
    def test_a_posting_too_short_is_refused_with_a_readable_message(self, client, post):
        answer = post(client, '/api/resumes', json={'job_posting': 'too short'})

        assert answer.status_code == 422
        assert 'at least 40 characters' in answer.get_json()['error']

    def test_an_unknown_language_is_refused(self, client, post):
        answer = post(client, '/api/resumes', json={'job_posting': POSTING, 'language': 'de'})

        assert answer.status_code == 422
        assert 'language' in answer.get_json()['error']

    def test_a_form_encoded_body_is_refused(self, client, post):
        # A cross-site HTML form can post url-encoded fields with no preflight;
        # it cannot post application/json.
        answer = post(client, '/api/resumes', data={'job_posting': POSTING, 'language': 'en'})

        assert answer.status_code == 422

    def test_notes_are_optional(self, client, post, stub_selector):
        assert post(client, '/api/resumes', json={'job_posting': POSTING}).status_code == 200


class TestSynchronousGeneration:
    def test_a_resume_is_produced_and_stored(self, client, post, stub_selector):
        answer = post(client, '/api/resumes', json={'job_posting': POSTING, 'language': 'en'}).get_json()

        assert answer['status'] == 'ready'

        detail = client.get(f"/api/resumes/{answer['id']}").get_json()
        assert detail['content']['title'] == 'Backend Engineer | Python'
        assert detail['job_posting'] == POSTING
        assert detail['latex'].startswith('\\documentclass')

    def test_the_posting_reaches_the_selector_unchanged(self, client, post, stub_selector):
        post(client, '/api/resumes', json={'job_posting': POSTING, 'language': 'pt', 'notes': 'Focus'})

        assert stub_selector.calls == [(POSTING, 'pt', 'Focus')]

    def test_a_model_failure_lands_in_the_response_and_the_record(self, client, post, app):
        from tests.conftest import StubSelector

        services = app.extensions['resume_services']
        broken = StubSelector(error=RuntimeError('every provider is down'))
        object.__setattr__(services, 'selector', broken)
        services.queue._use_case._selector = broken

        answer = post(client, '/api/resumes', json={'job_posting': POSTING})

        assert answer.status_code == 500
        assert 'every provider is down' in answer.get_json()['error']

    def test_state_reports_the_outcome(self, client, post, stub_selector):
        resume_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        state = client.get(f'/api/resumes/{resume_id}/state').get_json()

        assert state['status'] == 'ready'
        assert state['content']['findings'] == []

    def test_the_history_lists_what_was_generated(self, client, post, stub_selector):
        post(client, '/api/resumes', json={'job_posting': POSTING})

        listing = client.get('/api/resumes').get_json()

        assert listing['count'] == 1
        assert listing['resumes'][0]['status'] == 'ready'

    def test_an_unknown_resume_is_a_404_everywhere(self, client):
        for url in ('/api/resumes/999', '/api/resumes/999/state', '/api/resumes/999.pdf'):
            assert client.get(url).status_code == 404


class TestBackgroundGeneration:
    def test_the_request_returns_before_the_work_is_done(self, settings, post, stub_selector, monkeypatch):
        # The queue is what the page polls against; this proves the request does
        # not wait for the model.
        from app import create_app

        object.__setattr__(settings, 'background', True)
        application = create_app(settings)
        # Its own application, so its own browser -- and one that has to sign in
        # like any other, now that no route worth polling is open.
        client = sign_in_as(application.test_client())
        services = application.extensions['resume_services']
        services.queue._use_case._selector = stub_selector

        answer = post(client, '/api/resumes', json={'job_posting': POSTING})

        assert answer.get_json()['status'] == 'running'


@pytest.mark.latex
class TestRealCompilation:
    def test_the_pdf_is_produced_and_served(self, client, post, stub_selector):
        resume_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        answer = client.get(f'/api/resumes/{resume_id}.pdf')

        assert answer.status_code == 200
        assert answer.headers['Content-Type'] == 'application/pdf'
        assert answer.data.startswith(b'%PDF')

    def test_the_filename_is_derived_from_the_title(self, client, post, stub_selector):
        resume_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        disposition = client.get(f'/api/resumes/{resume_id}.pdf').headers['Content-Disposition']

        assert 'backend-engineer-python.pdf' in disposition

    def test_a_swept_pdf_is_recompiled_from_the_stored_tex(self, client, post, stub_selector, app):
        # No model call: the LaTeX is on record, and the model was never part of
        # this step.
        import shutil

        resume_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']
        services = app.extensions['resume_services']
        shutil.rmtree(services.settings.output)
        stub_selector.calls.clear()

        assert client.get(f'/api/resumes/{resume_id}.pdf').status_code == 200
        assert stub_selector.calls == []
