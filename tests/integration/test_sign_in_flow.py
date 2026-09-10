"""The whole OIDC flow, against a real provider on localhost.

Discovery, the token exchange and the signature check all run for real. What is
fake is the provider's identity, not the protocol.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

# Where the callback sends an account it just created. Imported rather than
# written out, so a change to the route cannot leave this file quietly asserting
# the old destination.
from app.domain.models import CreditReason
from app.presentation.http.auth_routes import ONBOARDING_PATH

#: A syntactically valid id that no row has.
ABSENT = '00000000-0000-4000-8000-000000000000'


def query_of(response) -> dict[str, str]:
    return {key: value[0] for key, value in parse_qs(urlparse(response.headers['Location']).query).items()}


class TestClosedRoutes:
    def test_the_shell_is_public_because_it_holds_no_data(self, secured_client):
        # The React bundle is served to anyone; it carries no resume and no
        # profile. It asks /auth/session on boot and draws the sign-in gate
        # itself. What stays closed is every endpoint that returns data.
        assert secured_client.get('/').status_code == 200

    def test_the_guard_answers_401_and_does_not_redirect_by_URL_shape(self, secured_app):
        # It used to redirect anything outside `/api/` to the sign-in screen, on
        # the reading that a browser is better served by a page than by JSON.
        # The test that asserted it said so itself: "there is no such page today
        # -- the SPA replaced them -- but the guard keeps both behaviours."
        #
        # A rule with no cases on one side has one wrong answer on the other.
        # `GET /auth/password` is a JSON endpoint that lives outside `/api/`, so
        # the guard sent a 302 to a `fetch` that had asked for an object, and it
        # got the HTML of a login page. Every route wearing this decorator is a
        # JSON endpoint; the sign-in page checks the session itself.
        #
        # If a guarded *page* ever appears it should redirect because it says so,
        # not because of the prefix it happens to sit under.
        from app.presentation.http.security import login_required

        @secured_app.get('/some-page')
        @login_required
        def page():
            return 'private'

        answer = secured_app.test_client().get('/some-page')

        assert answer.status_code == 401
        assert answer.get_json()['error']

    def test_and_that_is_what_the_json_auth_endpoints_needed(self, secured_client):
        # The case the prefix rule got wrong, asserted directly.
        answer = secured_client.get('/auth/password')

        assert answer.status_code == 401
        assert answer.headers['Content-Type'].startswith('application/json')

    @pytest.mark.parametrize('url', [
        '/api/profile',
        '/api/resumes',
        # A well-formed UUID that matches nothing. The point is which answer an
        # unauthenticated call gets, so the id has to reach the route rather
        # than being refused by the converter -- `/api/resumes/1` is now a 404
        # from the router and would test nothing.
        f'/api/resumes/{ABSENT}',
        f'/api/resumes/{ABSENT}/state',
        f'/api/resumes/{ABSENT}.pdf',
    ])
    def test_the_api_answers_401_rather_than_redirecting(self, secured_client, url):
        # A client reading JSON should get JSON, not the HTML of a login page.
        answer = secured_client.get(url)

        assert answer.status_code == 401
        assert answer.get_json()['error']

    def test_the_providers_endpoint_is_open_because_the_page_needs_it(self, secured_client):
        body = secured_client.get('/auth/providers').get_json()

        assert body['enabled'] is True
        assert body['providers'][0]['name'] == 'fake'


class TestAuthorizationRequest:
    def test_it_redirects_to_the_provider_with_everything_the_flow_needs(self, secured_client):
        query = query_of(secured_client.get('/auth/login/fake'))

        assert query['response_type'] == 'code'
        assert query['scope'] == 'openid email profile'
        assert query['code_challenge_method'] == 'S256'
        assert query['state'] and query['nonce'] and query['code_challenge']

    def test_the_client_secret_never_reaches_the_browser(self, secured_client):
        from tests.oidc_provider import CLIENT_SECRET

        assert CLIENT_SECRET not in secured_client.get('/auth/login/fake').headers['Location']

    def test_only_the_configured_scopes_are_asked_for(self, secured_client):
        # No Drive, no calendar, no offline access.
        assert 'offline' not in query_of(secured_client.get('/auth/login/fake'))['scope']


class TestCallback:
    def test_a_good_callback_opens_a_session(self, secured_client, sign_in):
        answer = sign_in(secured_client)

        assert answer.status_code == 302
        session = secured_client.get('/auth/session').get_json()
        assert session['authenticated'] is True
        assert session['email'] == 'person@example.com'

    def test_the_protected_routes_open_with_it(self, secured_client, sign_in):
        sign_in(secured_client)

        assert secured_client.get('/').status_code == 200
        assert secured_client.get('/api/resumes').status_code == 200

    def test_pkce_actually_travelled(self, secured_client, sign_in, identity_provider):
        sign_in(secured_client)

        assert identity_provider.recipe.last_verifier

    def test_a_replayed_state_is_refused(self, secured_client, sign_in, identity_provider):
        start = secured_client.get('/auth/login/fake')
        query = query_of(start)
        code = identity_provider.authorize(query)
        url = f"/auth/callback/fake?code={code}&state={query['state']}"

        # The first arrival creates the account, so it lands on the opening
        # questions rather than on the target -- a first sign-in through a
        # provider is a sign-up. The replay is what this test is about, and it
        # is refused.
        assert secured_client.get(url).headers['Location'] == ONBOARDING_PATH
        assert 'error=' in secured_client.get(url).headers['Location']

    def test_a_state_this_server_never_issued_is_refused(self, secured_client):
        answer = secured_client.get('/auth/callback/fake?code=x&state=invented')

        assert 'error=' in answer.headers['Location']

    def test_a_token_carrying_another_sign_ins_nonce_is_refused(self, secured_client, sign_in):
        answer = sign_in(secured_client, nonce_override='some-other-sign-in')

        assert 'does+not+belong' in answer.headers['Location'].replace('%20', '+')
        assert secured_client.get('/auth/session').get_json()['authenticated'] is False

    def test_a_token_signed_by_an_unpublished_key_is_refused(self, secured_client, sign_in):
        answer = sign_in(secured_client, wrong_key=True)

        assert 'did+not+check+out' in answer.headers['Location'].replace('%20', '+')

    def test_an_unverified_address_is_refused(self, secured_client, sign_in):
        answer = sign_in(secured_client, email_verified=False)

        assert 'not+verified' in answer.headers['Location'].replace('%20', '+')
        assert secured_client.get('/auth/session').get_json()['authenticated'] is False

    def test_a_declined_consent_is_not_reported_as_broken(self, secured_client):
        answer = secured_client.get('/auth/callback/fake?error=access_denied')

        assert 'cancelada' in answer.headers['Location']

    def test_the_open_redirect_is_closed(self, secured_client):
        # A sign-in that lands wherever the query string says is a laundering
        # service for someone else's phishing page.
        answer = secured_client.get('/auth/login/fake?next=https://evil.example.com')
        state = query_of(answer)['state']

        from app.presentation.http.auth_routes import _safe_target
        assert _safe_target('https://evil.example.com') == '/'
        assert _safe_target('//evil.example.com') == '/'
        assert _safe_target('/resumes') == '/resumes'
        assert state

    @pytest.mark.parametrize('target', [
        # A special-scheme URL treats `\` exactly as `/`, so a browser reads
        # `/\evil.example.com` as another origin while a check for `//` sees a
        # path. This was the way through.
        '/\\evil.example.com',
        '/\\/evil.example.com',
        # Browsers strip these before parsing, which puts `//` back after any
        # check has already passed.
        '/\tevil.example.com',
        '/\nevil.example.com',
        '/\r/evil.example.com',
    ])
    def test_nor_the_ways_around_it(self, target):
        from app.presentation.http.auth_routes import _safe_target

        assert _safe_target(target) == '/'

    def test_and_a_real_path_still_survives(self):
        from app.presentation.http.auth_routes import _safe_target

        # The guard is not allowed to cost the feature it protects: a query
        # string, a fragment and a percent-escape all belong in a landing spot.
        assert _safe_target('/vagas?limit=5#top') == '/vagas?limit=5#top'
        assert _safe_target('/%5Cnot-a-separator') == '/%5Cnot-a-separator'


class TestArrivingThroughSomebodysLink:
    """The referral, on the door that has no form to put it in.

    The password sign-up posts the code in its body. This one cannot: the
    browser leaves this origin for the provider and comes back through a
    redirect, and there is no JavaScript on that request to attach anything to
    it. The cookie is the only thing that makes the trip, which is why it is a
    cookie and not `sessionStorage`. Without this the majority of invited people
    -- everybody who accepts an invitation and then signs up with Google -- were
    attributed to nobody, and the referrer was never paid.
    """

    def test_a_google_sign_up_is_attributed_to_the_cookie(
        self, secured_client, secured_app, sign_in, database
    ):
        with database.connect() as connection:
            connection.execute(
                'INSERT INTO users (id, email, name, referral_code) VALUES (%s, %s, %s, %s)',
                ('alice', 'alice@example.com', 'Alice', 'ABCD2345'),
            )

        secured_client.set_cookie('ref', 'ABCD2345')

        assert sign_in(secured_client).headers['Location'] == ONBOARDING_PATH

        with database.connect() as connection:
            row = connection.execute(
                'SELECT referrer_id FROM referrals WHERE referrer_id = %s', ('alice',)
            ).fetchone()

        assert row is not None, 'the referrer was never credited with the sign-up'

    def test_and_the_cookie_is_spent(self, secured_client, sign_in, database):
        # Left behind, it follows this browser into whatever it does next.
        with database.connect() as connection:
            connection.execute(
                'INSERT INTO users (id, email, name, referral_code) VALUES (%s, %s, %s, %s)',
                ('alice', 'alice@example.com', 'Alice', 'ABCD2345'),
            )

        secured_client.set_cookie('ref', 'ABCD2345')
        sign_in(secured_client)

        assert secured_client.get_cookie('ref') is None

    def test_an_unknown_code_does_not_stop_the_sign_in(self, secured_client, sign_in):
        # A stale link must never cost somebody the account they came for.
        secured_client.set_cookie('ref', 'ZZZZZZZZ')

        assert sign_in(secured_client).headers['Location'] == ONBOARDING_PATH

    def test_signing_in_again_later_attributes_nothing(
        self, secured_client, sign_in, database
    ):
        """Attribution happens at account creation and never moves.

        Somebody who already has an account and then clicks a friend's link has
        a code in their cookie on the next sign-in. Reading it there would let a
        referrer collect on people who were never theirs.
        """
        with database.connect() as connection:
            connection.execute(
                'INSERT INTO users (id, email, name, referral_code) VALUES (%s, %s, %s, %s)',
                ('alice', 'alice@example.com', 'Alice', 'ABCD2345'),
            )

        sign_in(secured_client)
        secured_client.set_cookie('ref', 'ABCD2345')
        sign_in(secured_client)

        with database.connect() as connection:
            rows = connection.execute(
                'SELECT referrer_id FROM referrals WHERE referrer_id = %s', ('alice',)
            ).fetchall()

        assert rows == []


class TestAllowList:
    def test_an_address_off_the_list_cannot_sign_in(self, secured_settings, identity_provider, sign_in):
        from app import create_app

        object.__setattr__(secured_settings, 'allowed_emails', ('someone@else.com',))
        client = create_app(secured_settings).test_client()

        answer = sign_in(client)

        assert 'allow+list' in answer.headers['Location'].replace('%20', '+')

    def test_a_listed_address_can(self, secured_settings, identity_provider, sign_in):
        from app import create_app

        object.__setattr__(secured_settings, 'allowed_emails', ('person@example.com',))
        client = create_app(secured_settings).test_client()

        # A listed address gets in. Where it lands says which it was: this
        # account did not exist before, so the opening questions come first.
        assert sign_in(client).headers['Location'] == ONBOARDING_PATH


class TestSessionLifecycle:
    def test_signing_out_closes_the_api_again(self, secured_client, sign_in, post):
        sign_in(secured_client)

        assert post(secured_client, '/auth/logout').status_code == 200
        assert secured_client.get('/api/resumes').status_code == 401

    def test_signing_in_starts_from_a_clean_session(self, secured_client, sign_in):
        # Session fixation: whatever was in the cookie before does not survive.
        with secured_client.session_transaction() as session:
            session['planted'] = 'value'

        sign_in(secured_client)

        with secured_client.session_transaction() as session:
            assert 'planted' not in session


class TestOwnership:
    def test_a_resume_belongs_to_whoever_generated_it(self, secured_app, secured_client, sign_in, post):
        from tests.conftest import POSTING, StubSelector

        services = secured_app.extensions['resume_services']
        selector = StubSelector()
        object.__setattr__(services, 'selector', selector)
        services.queue._use_case._selector = selector

        sign_in(secured_client, subject='sub-mine', email='person@example.com')

        # A generation costs a credit, and an account no longer arrives with
        # any: `WELCOME_CREDITS` is zero, deliberately, so the first one is
        # bought. This test is about who owns a resume, not about how it was
        # paid for, so it pays.
        mine_owner = secured_app.extensions['resume_services'].accounts._users.find_by_email(  # noqa: SLF001
            'person@example.com'
        )
        secured_app.extensions['resume_services'].billing._ledger.grant(  # noqa: SLF001
            mine_owner.id, 1, CreditReason.ADJUSTMENT, 'Crédito para o teste'
        )

        # And something to build from: generating is refused outright on an
        # empty profile, before the credit moves — see `domain/readiness.py`.
        # This test is about who owns a resume, so it gives the account a line.
        post(secured_client, '/api/profile/skills', method='PUT', json={
            'skills': [{'label': 'Backend', 'technologies': 'Python'}],
        })

        mine = post(secured_client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        other = secured_app.test_client()
        sign_in(other, subject='sub-theirs', email='other@example.com')

        assert other.get(f'/api/resumes/{mine}').status_code == 404
        assert other.get(f'/api/resumes/{mine}/state').status_code == 404
        assert other.get(f'/api/resumes/{mine}.pdf').status_code == 404
        assert other.get('/api/resumes').get_json()['count'] == 0
        assert secured_client.get(f'/api/resumes/{mine}').status_code == 200
