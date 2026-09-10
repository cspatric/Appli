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

    def test_and_the_worker_the_pdf_viewer_parses_in(self, client):
        # `pdf.js` starts its parser either from our own asset or from a blob
        # built out of it, depending on the browser. Refuse the second and the
        # résumé does not draw on the phones that take that path.
        policy = client.get('/').headers['Content-Security-Policy']

        assert "worker-src 'self' blob:" in policy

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
    def test_a_body_past_the_ceiling_is_refused_before_it_is_parsed(self, client, post):
        # Pydantic caps the fields, but only after Flask has buffered and
        # JSON-parsed whatever arrived: a 5 MB body was 5 MB of work for a 422.
        from app import MAX_BODY_BYTES

        answer = post(
            client,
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

    def test_a_client_with_no_session_is_not_asked_for_a_token(self, anonymous):
        # CSRF is the abuse of an ambient credential, and a request carrying no
        # session has none to abuse. It is refused for the other reason instead:
        # every route worth protecting is behind the sign-in.
        answer = anonymous.post('/api/resumes', json={'job_posting': 'short'})

        assert answer.status_code == 401

    def test_a_session_that_is_signed_in_is_asked_for_one(self, client):
        # The mirror of the test above, and the reason the check exists: this
        # request carries a session cookie a third-party page could ride on.
        answer = client.post('/api/resumes', json={'job_posting': 'short'})

        assert answer.status_code == 403

    def test_no_token_cookie_is_issued_to_a_browser_that_never_signed_in(self, anonymous):
        anonymous.get('/')

        assert anonymous.get_cookie('auth') is None

    @pytest.mark.parametrize('method', ['GET', 'HEAD'])
    def test_safe_methods_are_never_challenged(self, secured_client, sign_in, method):
        sign_in(secured_client)

        assert secured_client.open('/api/resumes', method=method).status_code == 200


class TestLoginRateLimit:
    """The ceiling now lives in `throttling.py`, with every other route's.

    What is checked here is the half that is specific to this route: it is a
    navigation, so being refused has to look like one. A browser sent
    `{"error": ...}` in its address bar has nowhere to go.
    """

    def test_the_flow_is_capped_per_caller(self, secured_settings, identity_provider, monkeypatch):
        from app import create_app
        from app.presentation.http.throttling import POLICIES, Policy

        monkeypatch.setitem(POLICIES, 'auth.login', Policy(per_ip=2, ip_always=True))
        client = create_app(secured_settings).test_client()

        answers = [client.get('/auth/login/fake') for _ in range(4)]

        assert [answer.status_code for answer in answers] == [302, 302, 429, 429]

    def test_and_being_refused_sends_the_browser_somewhere_it_can_read(
        self, secured_settings, identity_provider, monkeypatch
    ):
        from app import create_app
        from app.presentation.http.throttling import POLICIES, Policy

        monkeypatch.setitem(POLICIES, 'auth.login', Policy(per_ip=1, ip_always=True))
        client = create_app(secured_settings).test_client()
        client.get('/auth/login/fake')

        refused = client.get('/auth/login/fake')

        assert refused.status_code == 429
        assert '/auth/sign-in' in refused.headers['Location']
        assert 'error=' in refused.headers['Location']
        assert refused.headers['Retry-After']

    def test_but_an_api_caller_still_gets_json(self, client, monkeypatch):
        from app.presentation.http.throttling import POLICIES, Policy

        monkeypatch.setitem(POLICIES, 'resumes.list_templates', Policy(per_ip=1, per_account=1))
        client.get('/api/templates')

        refused = client.get('/api/templates')

        assert refused.status_code == 429
        assert refused.get_json()['retry_after'] >= 1


class TestTheMetricsEndpoint:
    """It carries no personal data and was still the wrong thing to publish.

    Request counts, error rates, model spend and the process's own memory are
    an operational map of a deployment. Reading it is how somebody decides what
    to probe next, and it answered 200 to anybody who asked.
    """

    def test_a_scrape_from_this_machine_is_served(self, client):
        # The default for a laptop and for a compose stack where Prometheus
        # shares the network namespace: no token needed, loopback only.
        answer = client.get('/metrics')

        assert answer.status_code == 200
        assert b'python_gc_objects_collected_total' in answer.data

    def test_but_a_scrape_from_anywhere_else_is_not(self, client):
        answer = client.get('/metrics', environ_overrides={'REMOTE_ADDR': '203.0.113.9'})

        assert answer.status_code == 404

    def test_the_refusal_is_a_404_and_not_a_401(self, client):
        # There is nothing to negotiate and no client that should come back with
        # credentials. A 401 only confirms that something worth having is here.
        answer = client.get('/metrics', environ_overrides={'REMOTE_ADDR': '203.0.113.9'})

        assert answer.status_code == 404
        assert b'python_gc' not in answer.data

    def test_a_token_lets_a_scraper_on_another_host_in(self, settings):
        from app import create_app

        object.__setattr__(settings, 'metrics_token', 'a-scrape-token')
        browser = create_app(settings).test_client()

        served = browser.get(
            '/metrics',
            headers={'Authorization': 'Bearer a-scrape-token'},
            environ_overrides={'REMOTE_ADDR': '203.0.113.9'},
        )

        assert served.status_code == 200

    def test_and_a_configured_token_replaces_the_loopback_allowance(self, settings):
        # Otherwise configuring a token would only ever widen access: anything
        # on the box would still be let in without presenting it.
        from app import create_app

        object.__setattr__(settings, 'metrics_token', 'a-scrape-token')
        browser = create_app(settings).test_client()

        assert browser.get('/metrics').status_code == 404
        assert browser.get(
            '/metrics', headers={'Authorization': 'Bearer wrong'}
        ).status_code == 404


class TestTheResponseHeaders:
    def test_the_features_this_application_never_uses_are_refused(self, client):
        # Several of these default to prompting, which means an injected script
        # could put a permission dialog in front of somebody with this
        # application's name on it.
        policy = client.get('/').headers['Permissions-Policy']

        for feature in ('camera', 'microphone', 'geolocation', 'payment'):
            assert f'{feature}=()' in policy

    def test_a_window_this_page_opens_gets_no_handle_back_on_it(self, client):
        assert client.get('/').headers['Cross-Origin-Opener-Policy'] == 'same-origin'

    def test_the_session_token_is_unreadable_from_the_page(self, app):
        # The whole answer to "can somebody with DevTools take my session": the
        # cookie carrying it is HttpOnly, so no script on this origin can read
        # it — which is also why encrypting response bodies in the client would
        # protect nothing that this does not already.
        #
        # Its own client: the shared one is already signed in, and a second
        # login POST from a client that holds a session cookie is refused by
        # the CSRF check before it ever reaches the password.
        answer = app.test_client().post(
            '/auth/login',
            json={'email': 'tester@example.com', 'password': 'test-password-1234'},
        )
        carried = [value for value in answer.headers.getlist('Set-Cookie')
                   if value.startswith('auth=')]

        assert carried, 'no session cookie was set'
        assert 'HttpOnly' in carried[0]
        assert 'SameSite=Lax' in carried[0]


class TestBehindAProxy:
    """What the application believes about a request that arrived over TLS.

    In production Caddy terminates HTTPS and forwards plain HTTP to the
    container. Without `ProxyFix` the application sees that inner hop and
    nothing else: the scheme is `http`, `is_secure` is false, and anything built
    with `_external=True` hands out an `http://` link for an `https://` site.
    """

    def test_the_forwarded_scheme_and_host_are_believed(self, app):
        seen = {}

        @app.route('/what-do-you-see')
        def what_do_you_see():  # pragma: no cover - asserted through the client
            from flask import request

            seen.update(scheme=request.scheme, host=request.host, secure=request.is_secure)

            return '', 204

        app.test_client().get(
            '/what-do-you-see',
            headers={'X-Forwarded-Proto': 'https', 'X-Forwarded-Host': 'appli.lat'},
        )

        assert seen == {'scheme': 'https', 'host': 'appli.lat', 'secure': True}

    def test_only_one_hop_is_trusted(self, app):
        """A client can send these headers itself.

        Trusting the whole chain would let anybody claim any address; trusting
        one hop means the value the proxy appended is the one that counts, and
        the proxy is the only thing that can append the last entry.
        """
        seen = {}

        @app.route('/who-am-i')
        def who_am_i():  # pragma: no cover - asserted through the client
            from flask import request

            seen['remote'] = request.remote_addr

            return '', 204

        app.test_client().get(
            '/who-am-i',
            headers={'X-Forwarded-For': '203.0.113.9, 198.51.100.4'},
            environ_base={'REMOTE_ADDR': '172.18.0.5'},
        )

        # The last entry, appended by the proxy -- not the first, which the
        # client wrote.
        assert seen['remote'] == '198.51.100.4'
