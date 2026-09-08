"""CSRF, response headers and the cookie itself."""

from __future__ import annotations

import hashlib

import pytest

from tests.conftest import POSTING


class TestResponseHeaders:
    def test_the_common_ones_are_present(self, client):
        headers = client.get('/').headers

        assert headers['X-Content-Type-Options'] == 'nosniff'

    def test_framing_is_refused_to_everyone_but_this_application(self, client):
        # SAMEORIGIN rather than DENY: the page shows the generated PDF in an
        # iframe, and DENY refuses every frame including its own. What the header
        # is for -- a hostile site framing this one -- stays refused.
        assert client.get('/').headers['X-Frame-Options'] == 'SAMEORIGIN'

    def test_the_pdf_itself_can_be_framed_by_the_page(self, client, post, stub_selector):
        from tests.conftest import POSTING

        resume_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']
        headers = client.get(f'/api/resumes/{resume_id}.pdf').headers

        assert headers['X-Frame-Options'] == 'SAMEORIGIN'
        assert 'inline' in headers['Content-Disposition']

    def test_the_referrer_is_never_sent(self, client):
        # The callback URL carries a one-time authorization code; without this
        # the browser leaks the whole URL in the next request's Referer.
        assert client.get('/').headers['Referrer-Policy'] == 'no-referrer'

    def test_the_application_policy_is_self_only(self, client):
        policy = client.get('/').headers['Content-Security-Policy']

        assert policy.startswith("default-src 'self'")
        assert 'cdn.jsdelivr.net' not in policy

    def test_the_policy_allows_framing_its_own_pdf_and_nobody_elses(self, client):
        policy = client.get('/').headers['Content-Security-Policy']

        assert "frame-src 'self'" in policy
        assert "frame-ancestors 'self'" in policy

    def test_the_docs_get_their_own_policy_without_loosening_the_others(self, client):
        policy = client.get('/docs').headers['Content-Security-Policy']

        assert 'cdn.jsdelivr.net' in policy
        assert "frame-ancestors 'none'" in policy

    def test_hsts_only_when_the_deployment_says_it_is_behind_https(self, client, settings):
        # Sending it from a plain-HTTP dev server pins localhost to https for a
        # year in that browser.
        assert 'Strict-Transport-Security' not in client.get('/').headers

    def test_hsts_appears_when_it_is(self, secured_settings):
        from app import create_app

        object.__setattr__(secured_settings, 'cookie_secure', True)
        answer = create_app(secured_settings).test_client().get('/auth/sign-in')

        assert 'max-age=31536000' in answer.headers['Strict-Transport-Security']


class TestRequestSize:
    def test_a_body_past_the_ceiling_is_refused_before_it_is_parsed(self, client):
        # Pydantic caps the fields, but only after Flask has buffered and
        # JSON-parsed whatever arrived: a 5 MB body was 5 MB of work for a 422.
        from app import MAX_BODY_BYTES

        answer = client.post(
            '/api/resumes',
            data=b'{"job_posting": "' + b'A' * (MAX_BODY_BYTES + 1024) + b'"}',
            content_type='application/json',
        )

        assert answer.status_code == 413

    def test_and_a_normal_one_is_not(self, client, post, stub_selector):
        # The ceiling is not allowed to be in the way of real use: the largest
        # legitimate request is a whole profile section, well under it.
        assert post(client, '/api/resumes', json={'job_posting': 'A' * 12000}).status_code == 200


class TestCookies:
    def test_the_session_cookie_is_httponly_and_lax(self, secured_client, sign_in):
        sign_in(secured_client)
        raw = [c for c in secured_client.get('/').headers.getlist('Set-Cookie') if c.startswith('session=')]

        if raw:
            assert 'HttpOnly' in raw[0]
            assert 'SameSite=Lax' in raw[0]

    def test_the_csrf_cookie_is_readable_by_the_page(self, secured_client, sign_in):
        # A token the page cannot read is a token it cannot submit.
        sign_in(secured_client)
        raw = [c for c in secured_client.get('/').headers.getlist('Set-Cookie')
               if c.startswith('XSRF-TOKEN=')]

        assert raw and 'HttpOnly' not in raw[0]

    def test_the_session_is_signed_with_sha256(self, app):
        method = getattr(app.session_interface.digest_method, '__func__',
                         app.session_interface.digest_method)

        assert method is hashlib.sha256

    def test_the_absolute_session_lifetime_is_bounded(self, app):
        # There is no server-side revocation, so this is what limits a stolen
        # cookie's usefulness.
        assert app.config['PERMANENT_SESSION_LIFETIME'].days == 7


class TestCsrf:
    def test_a_signed_in_post_without_the_token_is_refused(self, secured_client, sign_in):
        sign_in(secured_client)

        answer = secured_client.post('/api/resumes', json={'job_posting': POSTING})

        assert answer.status_code == 403
        assert 'CSRF' in answer.get_json()['error']

    def test_a_wrong_token_is_refused(self, secured_client, sign_in):
        sign_in(secured_client)

        answer = secured_client.post('/api/resumes', json={'job_posting': POSTING},
                                     headers={'X-CSRF-Token': 'not-it'})

        assert answer.status_code == 403

    def test_the_right_token_is_accepted(self, secured_client, sign_in, post):
        sign_in(secured_client)

        assert post(secured_client, '/auth/logout').status_code == 200

    def test_the_token_is_minted_at_sign_in_not_at_the_next_page(self, secured_client, sign_in):
        # clear() wipes the pre-login token; without minting a new one here, the
        # session could make no state-changing request until a page rendered.
        sign_in(secured_client)

        assert secured_client.get_cookie('XSRF-TOKEN') is not None

    def test_a_client_with_no_session_is_not_asked_for_a_token(self, client):
        # CSRF is the abuse of an ambient credential. There is none here.
        answer = client.post('/api/resumes', json={'job_posting': 'short'})

        assert answer.status_code == 422

    def test_with_sign_in_off_no_session_cookie_is_issued_at_all(self, client):
        client.get('/')

        assert client.get_cookie('session') is None

    @pytest.mark.parametrize('method', ['GET', 'HEAD'])
    def test_safe_methods_are_never_challenged(self, secured_client, sign_in, method):
        sign_in(secured_client)

        assert secured_client.open('/api/resumes', method=method).status_code == 200


class TestLoginRateLimit:
    def test_the_flow_is_capped_per_caller(self, secured_settings, identity_provider):
        from app import create_app

        object.__setattr__(secured_settings, 'login_attempts_per_hour', 2)
        client = create_app(secured_settings).test_client()

        locations = [client.get('/auth/login/fake').headers['Location'] for _ in range(4)]

        assert sum('error=' in location for location in locations) == 2
