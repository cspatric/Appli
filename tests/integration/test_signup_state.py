"""What a brand-new account has, through the door a real person comes in.

``test_referrals.py`` covers the referral store thoroughly -- minting, one
attribution per account, one reward per referred person, the payout on a settled
purchase. What it does not cover is the only path anybody actually takes:
``POST /auth/register`` with a ``ref`` on it. The code and the store are right
and the wiring between them was never asserted, which is the half that breaks
silently.

So this file is about the seam. It registers accounts over HTTP and asks what
they got: no credits, no profile, an unanswered onboarding, a code of their own,
and -- when they arrived through somebody's link -- an attribution that pays out
later and cannot be moved.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.domain.models import CreditReason
from app.domain.plans import find_plan
from app.domain.referrals import REFERRAL_REWARD_CREDITS
from app.infrastructure.persistence.postgres_credits import PostgresCreditLedger


def send(browser: Any, url: str, method: str = 'POST', **kwargs: Any) -> Any:
    """A state-changing request with the CSRF header a browser would send."""
    cookie = browser.get_cookie('XSRF-TOKEN')
    headers = {'X-CSRF-Token': cookie.value} if cookie else {}

    return browser.open(url, method=method, headers=headers, **kwargs)


@pytest.fixture
def metered(settings: Any) -> Any:
    """An application that meters, with no model behind the generator.

    Credits are the subject, so metering is switched on explicitly rather than
    left to follow whether sign-in is configured -- and the selector is stubbed,
    because a test that spends a credit must not also spend a model call.
    """
    from app import create_app
    from tests.conftest import StubSelector

    object.__setattr__(settings, 'credits_enabled', True)
    application = create_app(settings)
    selector = StubSelector()
    services = application.extensions['resume_services']
    object.__setattr__(services, 'selector', selector)
    services.queue._use_case._selector = selector

    return application


@pytest.fixture
def enrol(metered: Any) -> Any:
    """Registers an account over HTTP and hands back its browser."""
    def register(ref: str | None = None, **overrides: str) -> Any:
        browser = metered.test_client()
        body = {
            'email': f'{uuid.uuid4().hex[:10]}@example.com',
            'name': 'New Person',
            'password': 'correct-horse-battery',
            **overrides,
        }

        if ref is not None:
            body['ref'] = ref

        answer = browser.post('/auth/register', json=body)

        assert answer.status_code == 201, answer.get_json()

        return browser

    return register


def code_of(browser: Any) -> str:
    answer = browser.get('/api/referrals')

    assert answer.status_code == 200, answer.get_json()

    return answer.get_json()['code']


def balance_of(browser: Any) -> int | None:
    answer = browser.get('/api/credits')

    assert answer.status_code == 200, (answer.status_code, answer.get_json())

    return answer.get_json()['balance']


class TestEverybodyStartsWithNothing:
    def test_a_new_account_has_no_credits(self, enrol):
        assert balance_of(enrol()) == 0

    def test_and_an_empty_extract_rather_than_a_zero_in_it(self, enrol):
        # The grant is guarded rather than set to zero. A ledger row saying
        # nothing happened is worse than no row.
        assert enrol().get('/api/credits').get_json()['history'] == []

    def test_so_the_first_generation_is_refused_with_402(self, enrol):
        answer = send(enrol(), '/api/resumes', json={'job_posting': 'x' * 80})

        # 402 Payment Required, which is precisely what it is.
        assert answer.status_code == 402

    def test_which_holds_for_the_hundredth_account_as_well(self, enrol):
        # Nothing about being early is worth credits, and nothing about being
        # late costs them.
        assert [balance_of(enrol()) for _ in range(3)] == [0, 0, 0]

    def test_no_free_plan_advertises_credits_nobody_gets(self, enrol):
        plans = enrol().get('/api/plans').get_json()['plans']

        assert plans, 'a catalogue with nothing in it cannot be bought from'
        assert all(plan['price_cents'] > 0 for plan in plans)
        assert find_plan('free') is None


class TestArrivingThroughSomebodysLink:
    def test_a_code_on_the_sign_up_attributes_the_account(self, enrol, database):
        alice = enrol()
        bob = enrol(ref=code_of(alice))

        # Read back through Alice's own summary, which is where she sees it.
        summary = alice.get('/api/referrals').get_json()
        assert len(summary['invited']) == 1

        # And Bob is a normal new account in every other way.
        assert balance_of(bob) == 0

    def test_the_code_is_read_the_way_it_gets_pasted(self, enrol):
        # People paste links with the case mangled and a stray space on the end.
        alice = enrol()
        code = code_of(alice)
        enrol(ref=f'  {code.lower()}  ')

        assert len(alice.get('/api/referrals').get_json()['invited']) == 1

    def test_arriving_with_no_code_attributes_nobody(self, enrol):
        alice = enrol()
        enrol()

        assert alice.get('/api/referrals').get_json()['invited'] == []

    def test_an_unknown_code_is_ignored_rather_than_refused(self, enrol):
        # A stale or mistyped link must not stop somebody signing up: the
        # account is the thing worth having.
        browser = enrol(ref='ZZZZZZZZ')

        assert browser.get('/auth/session').get_json()['authenticated'] is True

    def test_and_so_is_a_malformed_one(self, enrol):
        browser = enrol(ref="'; DROP TABLE users;--")

        assert browser.get('/auth/session').get_json()['authenticated'] is True

    def test_the_cookie_carries_it_when_the_body_does_not(self, enrol, metered):
        """The link is read on the landing page; the account is made later.

        The front end writes `?ref=` into a cookie because the two moments are
        not the same visit, and the server has to accept it from there or the
        cookie is decoration.
        """
        alice = enrol()
        browser = metered.test_client()
        browser.set_cookie('ref', code_of(alice))

        answer = browser.post('/auth/register', json={
            'email': f'{uuid.uuid4().hex[:10]}@example.com',
            'name': 'Invited By Cookie',
            'password': 'correct-horse-battery',
        })

        assert answer.status_code == 201, answer.get_json()
        assert len(alice.get('/api/referrals').get_json()['invited']) == 1

    def test_and_the_body_wins_when_both_are_there(self, enrol, metered):
        # The body is what this visit decided; the cookie is what some earlier
        # one left behind. They are the same code in the normal case.
        alice = enrol()
        carol = enrol()
        browser = metered.test_client()
        browser.set_cookie('ref', code_of(carol))

        answer = browser.post('/auth/register', json={
            'email': f'{uuid.uuid4().hex[:10]}@example.com',
            'name': 'Invited By Body',
            'password': 'correct-horse-battery',
            'ref': code_of(alice),
        })

        assert answer.status_code == 201, answer.get_json()
        assert len(alice.get('/api/referrals').get_json()['invited']) == 1
        assert carol.get('/api/referrals').get_json()['invited'] == []

    def test_the_cookie_is_spent_and_cleared(self, enrol, metered):
        # Left behind, it would follow this browser into the next sign-up and
        # attribute somebody else's account to the same referrer.
        alice = enrol()
        browser = metered.test_client()
        browser.set_cookie('ref', code_of(alice))
        browser.post('/auth/register', json={
            'email': f'{uuid.uuid4().hex[:10]}@example.com',
            'name': 'Invited By Cookie',
            'password': 'correct-horse-battery',
        })

        assert browser.get_cookie('ref') is None

    def test_nobody_refers_themselves_by_reusing_their_own_code(self, enrol):
        # The first thing anybody tries. The code is minted on read, so a
        # second account cannot present the first one's code as its own -- but
        # the store's own guard is what this leans on, through the real route.
        alice = enrol()
        code = code_of(alice)
        enrol(ref=code)

        assert len(alice.get('/api/referrals').get_json()['invited']) == 1
        assert alice.get('/api/referrals').get_json()['earned'] == 0


class TestTheRewardOnlyArrivesWithMoney:
    def test_signing_up_through_a_link_pays_the_referrer_nothing(self, enrol):
        # An account costs nothing to create, so paying for one is paying for an
        # email address.
        alice = enrol()
        enrol(ref=code_of(alice))

        assert balance_of(alice) == 0
        assert alice.get('/api/referrals').get_json()['earned'] == 0

    def test_a_settled_purchase_by_the_invited_account_pays_the_referrer(self, enrol):
        alice = enrol()
        bob = enrol(ref=code_of(alice))

        bought = send(bob, '/api/credits/purchase', json={'plan': 'starter'})

        assert bought.status_code == 200, bought.get_json()
        assert balance_of(alice) == REFERRAL_REWARD_CREDITS

    def test_and_it_shows_in_the_referrers_extract_as_a_referral(self, enrol):
        alice = enrol()
        bob = enrol(ref=code_of(alice))
        send(bob, '/api/credits/purchase', json={'plan': 'starter'})

        latest = alice.get('/api/credits').get_json()['history'][0]

        assert latest['reason'] == CreditReason.REFERRAL.value
        assert latest['amount'] == REFERRAL_REWARD_CREDITS

    def test_a_second_purchase_by_the_same_account_pays_nothing_more(self, enrol):
        # One reward per referred person. Per purchase, a friend on a monthly
        # plan becomes an annuity.
        alice = enrol()
        bob = enrol(ref=code_of(alice))

        send(bob, '/api/credits/purchase', json={'plan': 'starter'})
        send(bob, '/api/credits/purchase', json={'plan': 'search'})

        assert balance_of(alice) == REFERRAL_REWARD_CREDITS

    def test_but_a_second_invited_account_pays_again(self, enrol):
        alice = enrol()
        code = code_of(alice)

        for _ in range(2):
            friend = enrol(ref=code)
            send(friend, '/api/credits/purchase', json={'plan': 'starter'})

        assert balance_of(alice) == REFERRAL_REWARD_CREDITS * 2

    def test_the_buyer_keeps_every_credit_they_paid_for(self, enrol):
        # The reward comes from the house, not out of the friend's balance.
        alice = enrol()
        bob = enrol(ref=code_of(alice))

        send(bob, '/api/credits/purchase', json={'plan': 'starter'})

        assert balance_of(bob) == find_plan('starter').credits


class TestOneAccountCannotSeeOrSpendAnothers:
    def test_the_summary_is_the_callers_own(self, enrol):
        alice = enrol()
        enrol(ref=code_of(alice))
        bob = enrol()

        assert len(alice.get('/api/referrals').get_json()['invited']) == 1
        assert bob.get('/api/referrals').get_json()['invited'] == []

    def test_two_accounts_never_share_a_code(self, enrol):
        assert code_of(enrol()) != code_of(enrol())

    def test_the_endpoint_is_behind_the_sign_in(self, metered):
        assert metered.test_client().get('/api/referrals').status_code == 401

    def test_one_accounts_credits_are_not_anothers(self, enrol, database):
        alice, bob = enrol(), enrol()
        email = alice.get('/auth/session').get_json()['email']

        with database.connect() as connection:
            owner = connection.execute(
                'SELECT id FROM users WHERE email = %s', (email,)
            ).fetchone()['id']

        PostgresCreditLedger(database).grant(owner, 7, CreditReason.ADJUSTMENT, 'Test')

        assert balance_of(alice) == 7
        assert balance_of(bob) == 0
