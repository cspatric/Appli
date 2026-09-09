"""The password routes, against a real database and a real session cookie.

Three things can only be checked here, and each of them is a hole somebody
could otherwise walk through:

**A reset link works once.** The store spends it in one statement, and the only
way to prove that is to present the same token twice to a database that is
really enforcing the unique index.

**A password change ends the other sessions.** Sessions are stateless JWTs, so
there is no revocation table to inspect; the proof is that a cookie minted
before the change stops being accepted after it.

**Nobody can find out who has an account here.** The forgot endpoint answers 202
for an address that exists and one that does not, and the test asserts the
bodies are identical rather than merely both successful.

The mailer is a stub that keeps what it was handed. Nothing in the suite talks
to Resend — a test that sent real email would be a test that costs money and
needs an inbox.
"""

from __future__ import annotations

import pytest

from tests.conftest import ACCOUNT_EMAIL, ACCOUNT_PASSWORD, sign_in_as


class CapturedMail:
    """A ``Mailer`` that remembers instead of sending."""

    def __init__(self, *, available: bool = True, accepts: bool = True) -> None:
        self.available = available
        self.accepts = accepts
        self.sent: list[dict[str, str]] = []

    def is_available(self) -> bool:
        return self.available

    def send(self, *, to: str, subject: str, html: str, text: str) -> bool:
        self.sent.append({'to': to, 'subject': subject, 'html': html, 'text': text})

        return self.accepts


@pytest.fixture
def mail(app) -> CapturedMail:
    """Swap the real mailer for one that keeps the message."""
    captured = CapturedMail()
    # The seam, not the behaviour: everything above it still runs.
    app.extensions['resume_services'].passwords._mailer = captured  # noqa: SLF001

    return captured


def token_of(mail: CapturedMail) -> str:
    return mail.sent[-1]['text'].split('token=')[1].split()[0]


def send(client, post, url: str, body: dict, method: str = 'POST'):
    return post(client, url, method=method, json=body)


class TestWhichFormToDraw:
    def test_a_password_account_is_told_it_has_one(self, client):
        found = client.get('/auth/password').get_json()

        assert found['has_password'] is True

    def test_and_whether_this_deployment_can_send_email_at_all(self, client, mail):
        # About the installation, not the account: with no provider there is no
        # recovery, and the page should not offer a link that goes nowhere.
        assert client.get('/auth/password').get_json()['can_email'] is True

        mail.available = False
        assert client.get('/auth/password').get_json()['can_email'] is False

    def test_an_anonymous_caller_is_told_nothing(self, anonymous):
        assert anonymous.get('/auth/password').status_code == 401


class TestChangingIt:
    def test_the_new_password_is_the_one_that_works(self, app, client, post):
        answer = send(client, post, '/auth/password', {
            'current': ACCOUNT_PASSWORD, 'password': 'a-brand-new-password',
        })

        assert answer.status_code == 200, answer.get_json()

        # A client each. The first login sets a session cookie, and a second
        # POST from the same client is then a state-changing request carrying an
        # ambient credential — which the CSRF check refuses with 403, telling us
        # nothing about the password.
        assert app.test_client().post('/auth/login', json={
            'email': ACCOUNT_EMAIL, 'password': 'a-brand-new-password',
        }).status_code == 200
        assert app.test_client().post('/auth/login', json={
            'email': ACCOUNT_EMAIL, 'password': ACCOUNT_PASSWORD,
        }).status_code == 401

    def test_a_wrong_current_password_changes_nothing(self, client, post):
        answer = send(client, post, '/auth/password', {
            'current': 'not-it-at-all', 'password': 'a-brand-new-password',
        })

        assert answer.status_code == 401
        assert client.get('/auth/password').get_json()['has_password'] is True

    def test_the_caller_keeps_working_afterwards(self, client, post):
        # Its own cookie carries the old password version, so without a fresh
        # token the person who just changed their password would be signed out
        # by their own change.
        send(client, post, '/auth/password', {
            'current': ACCOUNT_PASSWORD, 'password': 'a-brand-new-password',
        })

        assert client.get('/api/resumes').status_code == 200

    def test_but_a_session_opened_earlier_stops_working(self, app, client, post):
        # This is the answer to "somebody else has my cookie", and the reason a
        # password change is worth offering at all.
        stolen = sign_in_as(app.test_client())
        assert stolen.get('/api/resumes').status_code == 200

        send(client, post, '/auth/password', {
            'current': ACCOUNT_PASSWORD, 'password': 'a-brand-new-password',
        })

        assert stolen.get('/api/resumes').status_code == 401

    def test_a_short_password_is_refused_by_the_schema(self, client, post):
        answer = send(client, post, '/auth/password', {
            'current': ACCOUNT_PASSWORD, 'password': 'short',
        })

        assert answer.status_code == 422


class TestSettingTheFirstOne:
    def test_an_account_with_a_password_may_not_skip_the_current_one(self, client, post):
        # `define` is the path that asks for nothing, so an account that has a
        # password must not be able to reach it — otherwise the check on the
        # other path is decorative.
        answer = send(client, post, '/auth/password', {'password': 'a-brand-new-password'})

        assert answer.status_code in (401, 403)


class TestForgetting:
    def test_an_address_with_an_account_gets_a_message(self, client, post, mail):
        answer = send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})

        assert answer.status_code == 202
        assert len(mail.sent) == 1
        assert mail.sent[0]['to'] == ACCOUNT_EMAIL

    def test_and_an_address_with_none_gets_the_same_answer(self, client, post, mail):
        mine = send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})
        theirs = send(client, post, '/auth/password/forgot', {'email': 'nobody@example.com'})

        assert theirs.status_code == mine.status_code
        assert theirs.get_json() == mine.get_json(), 'the bodies must not tell them apart'
        assert len(mail.sent) == 1, 'and only one message actually went'

    def test_a_deployment_that_cannot_send_says_so(self, client, post, mail):
        mail.available = False

        answer = send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})

        assert answer.status_code == 503
        # Asserted on the English, because that is what this layer speaks now:
        # the architecture rule is that only the interface decides what language
        # its reader gets, and these messages were moved out of Portuguese to
        # obey it. The status is what the client branches on either way.
        assert 'send email' in answer.get_json()['error']

    def test_a_provider_that_refuses_the_message_is_a_502_and_not_a_202(self, client, post, mail):
        # This is the failure the feature actually has in the field — an
        # unverified sending domain — and the 202 hid it behind "the link is on
        # its way", in front of somebody who would then watch an empty inbox.
        mail.accepts = False

        answer = send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})

        assert answer.status_code == 502
        assert 'refused' in answer.get_json()['error']

    def test_and_an_unknown_address_is_still_a_202_when_the_provider_is_broken(
        self, client, post, mail,
    ):
        # Otherwise the 502 is the enumeration oracle the 202 exists to avoid.
        mail.accepts = False

        answer = send(client, post, '/auth/password/forgot', {'email': 'nobody@example.com'})

        assert answer.status_code == 202

    def test_asking_twice_leaves_only_the_newest_link_working(self, client, post, mail):
        # The older message is the one most likely to be forwarded, screenshotted
        # or read by whoever had the mailbox before.
        send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})
        first = token_of(mail)
        send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})
        second = token_of(mail)

        assert first != second
        assert send(client, post, '/auth/password/reset', {
            'token': first, 'password': 'from-the-old-link',
        }).status_code == 401
        assert send(client, post, '/auth/password/reset', {
            'token': second, 'password': 'from-the-new-link',
        }).status_code == 200


class TestResetting:
    def test_the_link_sets_the_password_and_signs_the_person_in(self, app, client, post, mail):
        send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})
        browser = app.test_client()

        answer = send(browser, post, '/auth/password/reset', {
            'token': token_of(mail), 'password': 'recovered-password',
        })

        assert answer.status_code == 200, answer.get_json()
        assert answer.get_json()['authenticated'] is True
        # Landed inside, rather than back on a form typing what was just chosen.
        assert browser.get('/api/resumes').status_code == 200

    def test_the_same_link_twice_is_refused(self, client, post, mail):
        send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})
        token = token_of(mail)

        assert send(client, post, '/auth/password/reset', {
            'token': token, 'password': 'recovered-password',
        }).status_code == 200
        assert send(client, post, '/auth/password/reset', {
            'token': token, 'password': 'again-please-now',
        }).status_code == 401

    def test_a_token_nobody_minted_is_refused(self, client, post):
        answer = send(client, post, '/auth/password/reset', {
            'token': 'a' * 40, 'password': 'recovered-password',
        })

        assert answer.status_code == 401

    def test_an_expired_link_is_refused(self, app, client, post, mail):
        object.__setattr__(app.extensions['resume_services'].settings, 'password_reset_ttl', -1)
        send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})

        answer = send(client, post, '/auth/password/reset', {
            'token': token_of(mail), 'password': 'recovered-password',
        })

        assert answer.status_code == 401


class TestClosingAnAccount:
    def test_an_unspent_link_stops_working(self, client, post, mail):
        # The `users` row survives a closure, so the tokens that cascade off it
        # would too: a live way into an account whose data is gone.
        send(client, post, '/auth/password/forgot', {'email': ACCOUNT_EMAIL})
        token = token_of(mail)

        assert post(client, '/api/account', method='DELETE').status_code == 200

        assert send(client, post, '/auth/password/reset', {
            'token': token, 'password': 'recovered-password',
        }).status_code == 401
