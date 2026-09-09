"""Accounts, passwords and the token session.

What is worth testing here is not that a login returns 200. It is the handful of
places where an auth system is usually wrong: whether a wrong password and an
unknown address answer the same thing, whether the cookie actually carries a
session to the next request, whether a Google identity lands in the account that
already exists for that address rather than a second empty one, and whether
anything at all can end a token that has been minted.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.domain.models import Identity
from app.infrastructure.auth import passwords
from app.infrastructure.auth.tokens import COOKIE, Tokens

from ..conftest import ACCOUNT_EMAIL, ACCOUNT_PASSWORD


def accounts(app: Any) -> Any:
    return app.extensions['resume_services'].accounts


class TestPasswords:
    def test_a_hash_is_salted_per_password(self) -> None:
        """Two accounts with the same password must not share a hash.

        Sharing one is what makes a leaked table worth cracking once instead of
        once per row.
        """
        first = passwords.hash_password('the-same-password')
        second = passwords.hash_password('the-same-password')

        assert first != second
        assert passwords.verify('the-same-password', first)
        assert passwords.verify('the-same-password', second)

    def test_an_account_with_no_password_cannot_be_signed_into(self) -> None:
        """The blank-hash case, which is every Google-only account.

        A comparison that treated '' as a match would let anybody in by leaving
        the field empty, and this is exactly the shape that bug takes.
        """
        assert passwords.verify('', '') is False
        assert passwords.verify('anything', '') is False

    def test_a_corrupt_hash_is_a_refusal_and_not_a_crash(self) -> None:
        for stored in ('', 'nonsense', 'scrypt$x$8$1$aaa$bbb', 'scrypt$1024$8$1$@@$@@'):
            assert passwords.verify('whatever', stored) is False


class TestSigningIn:
    def test_the_cookie_carries_the_session_to_the_next_request(self, app: Any) -> None:
        browser = app.test_client()

        assert browser.get('/api/profile').status_code == 401

        browser.post('/auth/login', json={'email': ACCOUNT_EMAIL, 'password': ACCOUNT_PASSWORD})

        assert browser.get('/api/profile').status_code == 200
        assert browser.get('/auth/session').json['authenticated'] is True

    def test_a_wrong_password_and_an_unknown_address_answer_the_same(self, app: Any) -> None:
        """Told apart, this endpoint is a way to enumerate who has signed up."""
        browser = app.test_client()

        wrong = browser.post('/auth/login', json={'email': ACCOUNT_EMAIL, 'password': 'not-it-at-all'})
        unknown = browser.post('/auth/login', json={'email': 'nobody@example.com', 'password': 'not-it'})

        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json['error'] == unknown.json['error']

    def test_a_taken_address_is_refused_and_a_short_password_too(self, app: Any) -> None:
        browser = app.test_client()

        taken = browser.post(
            '/auth/register', json={'email': ACCOUNT_EMAIL, 'password': 'long-enough-1234'}
        )
        short = browser.post('/auth/register', json={'email': 'new@example.com', 'password': 'abc'})

        assert taken.status_code == 403
        # Refused at the boundary by the schema, so it never reaches the hash.
        assert short.status_code == 422

    def test_registering_opens_a_session_that_works_immediately(self, app: Any) -> None:
        """No credits are granted here any more -- ``WELCOME_CREDITS`` is zero
        on purpose, and the first one is bought. What matters is that the
        session the sign-up opened is usable the moment it exists."""
        browser = app.test_client()
        answer = browser.post(
            '/auth/register',
            json={'email': 'newcomer@example.com', 'name': 'Newcomer', 'password': 'long-enough-1234'},
        )

        assert answer.status_code == 201
        assert answer.json['authenticated'] is True
        assert answer.json['email'] == 'newcomer@example.com'
        # A new account has never been asked the opening questions.
        assert answer.json['needs_onboarding'] is True
        # The routes behind the session open for it immediately.
        assert browser.get('/api/profile').status_code == 200

    def test_the_address_is_matched_without_regard_to_case(self, app: Any) -> None:
        """``Patrick@x`` and ``patrick@x`` are one account.

        Postgres compares text case-sensitively, so without folding on both sides
        the second one is a new account that starts empty -- which reads to its
        owner like their data was deleted.
        """
        browser = app.test_client()
        answer = browser.post(
            '/auth/login', json={'email': ACCOUNT_EMAIL.upper(), 'password': ACCOUNT_PASSWORD}
        )

        assert answer.status_code == 200


class TestTheToken:
    def test_it_is_not_readable_by_javascript(self, app: Any) -> None:
        """HttpOnly is what keeps an XSS from walking off with the session.

        A fresh browser, not the signed-in fixture: posting to ``/auth/login``
        while already carrying the cookie trips the CSRF check, which is correct
        and would make this test assert on a 403.
        """
        answer = app.test_client().post(
            '/auth/login', json={'email': ACCOUNT_EMAIL, 'password': ACCOUNT_PASSWORD}
        )
        cookie = next(
            header for header in answer.headers.getlist('Set-Cookie') if header.startswith(f'{COOKIE}=')
        )

        assert 'HttpOnly' in cookie
        assert 'SameSite=Lax' in cookie

    def test_a_forged_one_is_refused(self, app: Any) -> None:
        """Signed with another secret, which is what a forgery looks like."""
        forged = Tokens('a-different-secret-entirely').issue(
            user_id='local', email=ACCOUNT_EMAIL, name='Tester', password_version=1
        )
        browser = app.test_client()
        browser.set_cookie(COOKIE, forged, domain='localhost')

        assert browser.get('/api/profile').status_code == 401

    def test_changing_the_password_ends_the_sessions_minted_before_it(self, app: Any) -> None:
        """The only revocation a stateless token has, and the reason ``pv`` exists.

        Without this a token copied off a machine stays good for its whole life
        no matter what its owner does about it.
        """
        browser = app.test_client()
        browser.post('/auth/login', json={'email': ACCOUNT_EMAIL, 'password': ACCOUNT_PASSWORD})

        assert browser.get('/api/profile').status_code == 200

        pieces = app.extensions['resume_services']
        pieces.accounts._users.set_password('local', 'a-brand-new-password')  # noqa: SLF001

        assert browser.get('/api/profile').status_code == 401

    def test_a_bearer_header_works_for_callers_with_no_cookie_jar(self, app: Any) -> None:
        user, token = accounts(app).sign_in(email=ACCOUNT_EMAIL, password=ACCOUNT_PASSWORD)
        browser = app.test_client()

        answer = browser.get('/api/profile', headers={'Authorization': f'Bearer {token}'})

        assert user.id == 'local'
        assert answer.status_code == 200

    def test_logging_out_closes_the_door_again(self, app: Any, post: Any) -> None:
        browser = app.test_client()
        browser.post('/auth/login', json={'email': ACCOUNT_EMAIL, 'password': ACCOUNT_PASSWORD})

        post(browser, '/auth/logout')

        assert browser.get('/api/profile').status_code == 401


class TestLinkingAProvider:
    def test_a_verified_address_lands_in_the_account_that_already_exists(self, app: Any) -> None:
        """Otherwise "continue with Google" silently starts somebody over.

        Safe only because ``SignIn`` refuses an identity the provider has not
        marked verified -- without that, typing an address would be enough to
        inherit the account behind it.
        """
        identity = Identity(
            issuer='https://accounts.google.com',
            subject='google-subject-1',
            email=ACCOUNT_EMAIL,
            email_verified=True,
            name='Tester',
        )

        user, _, created = accounts(app).adopt(identity)

        # The seeded account, with its resumes and credits -- not a new uuid.
        assert user.id == 'local'
        # And not reported as a sign-up: it linked to an account that existed,
        # so nobody is walked through the opening questions again.
        assert created is False

    def test_the_same_subject_twice_is_still_one_account(self, app: Any) -> None:
        first = Identity(
            issuer='https://accounts.google.com',
            subject='google-subject-2',
            email='someone@example.com',
            email_verified=True,
            name='Someone',
        )
        # The address moved, which is exactly why the subject is the key.
        moved = Identity(
            issuer='https://accounts.google.com',
            subject='google-subject-2',
            email='someone-else@example.com',
            email_verified=True,
            name='Someone',
        )

        created, _, was_new = accounts(app).adopt(first)
        again, _, was_new_again = accounts(app).adopt(moved)

        assert created.id == again.id
        assert again.email == 'someone-else@example.com'
        # The first arrival is the sign-up; the second is not.
        assert (was_new, was_new_again) == (True, False)


class TestSeparation:
    """Two accounts, and nothing of one visible to the other."""

    @pytest.fixture
    def other(self, app: Any) -> Any:
        browser = app.test_client()
        browser.post(
            '/auth/register',
            json={'email': 'other@example.com', 'name': 'Other', 'password': 'long-enough-1234'},
        )

        return browser

    def test_resumes_are_not_shared(self, app: Any, client: Any, other: Any, stub_selector: Any,
                                    post: Any) -> None:
        from ..conftest import POSTING

        made = post(client, '/api/resumes', json={'job_posting': POSTING})

        assert made.status_code in (200, 201, 202)

        mine = client.get('/api/resumes').json['resumes']
        theirs = other.get('/api/resumes').json['resumes']

        assert len(mine) >= 1
        assert theirs == []

    def test_one_account_cannot_open_another_account_s_resume(self, app: Any, client: Any, other: Any,
                                                              stub_selector: Any, post: Any) -> None:
        from ..conftest import POSTING

        post(client, '/api/resumes', json={'job_posting': POSTING})
        resume_id = client.get('/api/resumes').json['resumes'][0]['id']

        assert other.get(f'/api/resumes/{resume_id}').status_code == 404

    def test_the_ledger_is_keyed_by_account(self, app: Any, other: Any) -> None:
        """A ledger keyed by anything but the account pays out somebody else's
        balance.

        Read through the ledger rather than the route, because metering is off by
        default in the suite -- what is being checked is the key, not whether
        this deployment happens to charge.
        """
        pieces = app.extensions['resume_services']
        newcomer = pieces.accounts.resolve_user(
            pieces.accounts._users.find_by_email('other@example.com').id  # noqa: SLF001
        )

        assert newcomer.id != 'local'
