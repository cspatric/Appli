"""Credits: what a generation costs, and what happens when it fails.

**Every account starts empty.** ``WELCOME_CREDITS`` is zero -- see
``Billing.welcome``, which keeps the mechanism because the amount is a product
lever and returns early rather than writing a ledger row saying nothing
happened. So a test that wants to spend a credit has to buy one first, which is
what ``TOP_UP`` and the ``buyer`` fixture are for.

This file used to lean on the welcome grant for that, and when the grant went to
zero eleven tests here started asserting against an account with nothing in it.
They were stale rather than wrong about anything real: the behaviour they
describe is still the behaviour, it just needs the credits put there on purpose
now.
"""

from __future__ import annotations

import pytest

from app.domain.plans import PLANS, WELCOME_CREDITS, find_plan
from tests.conftest import ACCOUNT_EMAIL, ACCOUNT_PASSWORD, POSTING, StubSelector

#: The plan the tests buy when they need something to spend.
#:
#: Named rather than a literal, and its size read from the catalogue rather than
#: repeated here: a plan repriced in `domain/plans.py` should not send anybody
#: hunting through this file for the number that no longer matches.
TOP_UP = 'starter'
TOP_UP_CREDITS = find_plan(TOP_UP).credits


@pytest.fixture
def metered(secured_settings, identity_provider, stub_selector):
    """An application that meters, with a signed-in client that has been welcomed."""
    from app import create_app

    object.__setattr__(secured_settings, 'credits_enabled', True)
    application = create_app(secured_settings)
    selector = StubSelector()
    object.__setattr__(application.extensions['resume_services'], 'selector', selector)
    application.extensions['resume_services'].queue._use_case._selector = selector

    return application


@pytest.fixture
def buyer(metered, sign_in):
    """Signed in, able to generate, and with credits to spend.

    The credits are bought rather than granted directly: with no merchant
    credentials the purchase endpoint fulfils on the spot, so this is the same
    path a customer takes and it keeps the ledger honest -- the top-up shows as
    a purchase, which is what the refund and history tests then read around.
    """
    client = metered.test_client()
    sign_in(client)
    with_material(client)
    top_up(client)

    return client


def top_up(client) -> None:
    """Put `TOP_UP_CREDITS` in the account, through the API."""
    cookie = client.get_cookie('XSRF-TOKEN')
    answer = client.post(
        '/api/credits/purchase',
        json={'plan': TOP_UP},
        headers={'X-CSRF-Token': cookie.value} if cookie else {},
    )

    assert answer.status_code == 200, answer.get_json()


def with_material(client) -> None:
    """Give the signed-in account something to build a resume from.

    Generating is refused outright on an empty profile, before the credit moves
    — see `domain/readiness.py`. These tests are about what the credit does, so
    they need an account that can get past that: one skill is enough, and it
    goes in through the API because whose rows these are is decided by the
    request.

    The CSRF header is built here rather than borrowing the `post` fixture:
    that fixture takes the *other* application fixture with it, and two apps on
    one test schema is a different test than the one being written.
    """
    cookie = client.get_cookie('XSRF-TOKEN')
    client.put(
        '/api/profile/skills',
        json={'skills': [{'label': 'Backend', 'technologies': 'Python'}]},
        headers={'X-CSRF-Token': cookie.value} if cookie else {},
    )


def balance(client) -> int:
    return client.get('/api/credits').get_json()['balance']


def charged_resume(application, charge: dict) -> str:
    """The public id of the résumé a ledger entry was filed against.

    Asked in this direction on purpose. The API hands out an opaque UUID and the
    ledger files its rows against the integer primary key, so the two cannot be
    compared without crossing that boundary -- and crossing it from the row key
    outward needs no owner, which is what makes this usable from a test that
    only ever saw the public id.

    Worth saying plainly, because it reads as a mismatch and half of it is one:
    `CreditEntryModel.resume_id` is the internal integer, which is the one field
    in a public response that is not opaque. Nothing reads it today -- no client
    links a charge to a résumé -- so it is a wart rather than a break, and
    correcting it would mean changing a published schema rather than a test.
    """
    resume = application.extensions['resume_services'].repository.find(charge['resume_id'])

    assert resume is not None, f"no résumé behind ledger row {charge['resume_id']}"

    return resume.public_id


class TestTheCatalogue:
    def test_the_plans_are_public(self, client):
        # Somebody deciding whether to sign up has to see the price first.
        body = client.get('/api/plans').get_json()

        assert len(body['plans']) == len(PLANS)
        assert body['credits_per_resume'] == 1

    def test_every_paid_plan_costs_more_than_the_resumes_it_buys(self):
        from app.domain.plans import COST_PER_RESUME_CENTS

        for plan in PLANS:
            if plan.price_cents == 0:
                continue

            assert plan.price_cents > plan.credits * COST_PER_RESUME_CENTS, plan.code

    def test_the_margin_never_drops_below_half(self):
        # The floor a price is allowed to reach before it stops being a business.
        for plan in (plan for plan in PLANS if plan.price_cents):
            assert plan.margin >= 0.5, f'{plan.code} at {plan.margin:.0%}'

    def test_buying_more_costs_less_per_resume(self):
        paid = [plan for plan in PLANS if plan.price_cents and not plan.recurring]
        per_resume = [plan.price_per_resume_cents for plan in sorted(paid, key=lambda p: p.credits)]

        assert per_resume == sorted(per_resume, reverse=True)

    def test_exactly_one_plan_is_pointed_at(self):
        assert sum(plan.highlighted for plan in PLANS) == 1


class TestSigningUp:
    def test_a_new_account_starts_empty(self, metered, sign_in):
        client = metered.test_client()
        sign_in(client)

        assert balance(client) == WELCOME_CREDITS == 0

    def test_and_the_ledger_says_nothing_rather_than_saying_zero(self, metered, sign_in):
        # `Billing.welcome` returns before granting when the amount is zero, on
        # the grounds that a row recording that nothing happened is worse than
        # no row. This is that promise, from the outside.
        client = metered.test_client()
        sign_in(client)

        assert client.get('/api/credits').get_json()['history'] == []

    def test_signing_in_again_does_not_top_it_up(self, metered, sign_in, post):
        client = metered.test_client()
        sign_in(client)
        post(client, '/auth/logout')
        sign_in(client)

        assert balance(client) == WELCOME_CREDITS


class TestPaying:
    def test_a_generation_costs_a_credit(self, buyer, post):
        post(buyer, '/api/resumes', json={'job_posting': POSTING})

        assert balance(buyer) == TOP_UP_CREDITS - 1

    def test_the_ledger_says_what_it_was_for(self, metered, buyer, post):
        public_id = post(buyer, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        latest = buyer.get('/api/credits').get_json()['history'][0]
        assert latest['reason'] == 'generation'
        assert latest['amount'] == -1
        # The charge points at the résumé that was just created. Read through
        # the row key rather than compared to it: see `charged_resume`.
        assert charged_resume(metered, latest) == public_id

    def test_an_empty_account_is_refused_with_402(self, buyer, post):
        for _ in range(TOP_UP_CREDITS):
            post(buyer, '/api/resumes', json={'job_posting': POSTING})

        answer = post(buyer, '/api/resumes', json={'job_posting': POSTING})

        # 402 Payment Required, which is exactly what this is.
        assert answer.status_code == 402
        assert 'Out of credits' in answer.get_json()['error']

    def test_and_nothing_is_left_behind_by_the_refusal(self, buyer, post):
        before = buyer.get('/api/resumes').get_json()['count']

        for _ in range(TOP_UP_CREDITS + 1):
            post(buyer, '/api/resumes', json={'job_posting': POSTING})

        # The one that was refused left no row: the charge is taken before the
        # record exists, so a refusal has nothing to clean up.
        assert buyer.get('/api/resumes').get_json()['count'] == before + TOP_UP_CREDITS


class TestRefunds:
    def test_a_failed_generation_gives_the_credit_back(self, metered, sign_in, post):
        # A model that never answered is not a resume, and nobody pays for one.
        services = metered.extensions['resume_services']
        broken = StubSelector(error=RuntimeError('every provider is down'))
        object.__setattr__(services, 'selector', broken)
        services.queue._use_case._selector = broken

        client = metered.test_client()
        sign_in(client)
        with_material(client)
        top_up(client)
        post(client, '/api/resumes', json={'job_posting': POSTING})

        # Charged and paid back, so the balance is where it started.
        assert balance(client) == TOP_UP_CREDITS

    def test_the_refund_shows_in_the_ledger(self, metered, sign_in, post):
        services = metered.extensions['resume_services']
        broken = StubSelector(error=RuntimeError('down'))
        object.__setattr__(services, 'selector', broken)
        services.queue._use_case._selector = broken

        client = metered.test_client()
        sign_in(client)
        with_material(client)
        top_up(client)
        post(client, '/api/resumes', json={'job_posting': POSTING})

        reasons = [entry['reason'] for entry in client.get('/api/credits').get_json()['history']]
        # Newest first, and the purchase that funded it underneath.
        assert reasons[:3] == ['refund', 'generation', 'purchase']

    def test_nobody_is_paid_back_twice(self, metered, sign_in, post):
        # A retried task can reach the failure path again; paying twice is the
        # same bug as charging twice, in reverse.
        services = metered.extensions['resume_services']
        broken = StubSelector(error=RuntimeError('down'))
        object.__setattr__(services, 'selector', broken)
        services.queue._use_case._selector = broken

        client = metered.test_client()
        sign_in(client)
        with_material(client)
        top_up(client)
        post(client, '/api/resumes', json={'job_posting': POSTING})

        # The row key, because `refund` and `run_now` are domain calls and the
        # domain has never seen the public id. Taken from the charge the
        # generation just wrote, which is where the ledger keeps it.
        charge = next(
            entry for entry in client.get('/api/credits').get_json()['history']
            if entry['reason'] == 'generation'
        )
        row = charge['resume_id']

        services.billing.refund(f'{services.settings.oidc_redirect_base}#x', row)
        services.queue.run_now(row)

        assert balance(client) == TOP_UP_CREDITS


class TestBuying:
    def test_a_plan_adds_its_credits(self, buyer, post):
        answer = post(buyer, '/api/credits/purchase', json={'plan': 'search'})

        assert answer.status_code == 200
        assert answer.get_json()['balance'] == TOP_UP_CREDITS + find_plan('search').credits

    def test_it_says_no_payment_was_taken(self, buyer, post):
        # With no merchant credentials this is a demo, and the answer says so
        # rather than letting somebody believe a card was charged.
        body = post(buyer, '/api/credits/purchase', json={'plan': 'starter'}).get_json()

        assert body['status'] == 'fulfilled'
        assert 'without charge' in body['message']
        assert body['checkout_url'] == ''

    def test_the_free_plan_cannot_be_bought(self, buyer, post):
        assert post(buyer, '/api/credits/purchase', json={'plan': 'free'}).status_code == 404

    def test_nor_a_plan_that_does_not_exist(self, buyer, post):
        assert post(buyer, '/api/credits/purchase', json={'plan': 'gold'}).status_code == 404

    def test_a_purchase_shows_in_the_ledger(self, buyer, post):
        post(buyer, '/api/credits/purchase', json={'plan': 'starter'})

        latest = buyer.get('/api/credits').get_json()['history'][0]
        assert latest['reason'] == 'purchase'
        assert latest['amount'] == TOP_UP_CREDITS


class TestWhenNobodySignsIn:
    def test_generations_are_not_metered(self, client, post, stub_selector):
        # No authentication means no customer — there is the person who started
        # the server, and metering them is theatre.
        body = client.get('/api/credits').get_json()

        assert body['enabled'] is False
        assert body['balance'] is None

    def test_and_they_still_work(self, client, post, stub_selector):
        answer = post(client, '/api/resumes', json={'job_posting': POSTING})

        assert answer.status_code == 200


class TestMeteringWithoutSignIn:
    """``CREDITS_ENABLED`` on an instance with no identity provider.

    "Without sign-in" means without OIDC, not without authentication. It used to
    mean both, and the flag promised metering it could not deliver: with no
    accounts every ledger call short-circuited on ``owner is None``, so the
    balance read zero forever while generations stayed free.

    Password accounts closed that door -- there is a seeded account now, and
    every metered route is behind ``login_required`` like any other. So the
    client here signs in the way the `client` fixture does, with the seeded
    credentials rather than through a provider that is not configured.
    """

    @pytest.fixture
    def open_and_metered(self, settings, stub_selector):
        from app import create_app
        from app.application.billing import LOCAL_OWNER

        object.__setattr__(settings, 'credits_enabled', True)
        application = create_app(settings)
        selector = StubSelector()
        object.__setattr__(application.extensions['resume_services'], 'selector', selector)
        application.extensions['resume_services'].queue._use_case._selector = selector

        return application, LOCAL_OWNER

    @staticmethod
    def _signed_in(application):
        browser = application.test_client()
        answer = browser.post(
            '/auth/login', json={'email': ACCOUNT_EMAIL, 'password': ACCOUNT_PASSWORD}
        )

        assert answer.status_code == 200, answer.get_json()

        return browser

    def test_the_local_account_is_metered_and_starts_empty(self, open_and_metered):
        application, _ = open_and_metered
        body = self._signed_in(application).get('/api/credits').get_json()

        assert body['enabled'] is True
        assert body['balance'] == WELCOME_CREDITS == 0

    def test_and_no_welcome_row_however_often_the_app_is_built(
        self, open_and_metered, settings,
    ):
        from app import create_app

        # Every boot and every Celery worker builds a container; none of them may
        # top the account up. With the grant at zero that means no row at all.
        create_app(settings)
        create_app(settings)

        application, _ = open_and_metered
        body = self._signed_in(application).get('/api/credits').get_json()

        assert body['balance'] == WELCOME_CREDITS
        assert [entry['reason'] for entry in body['history']] == []

    def test_a_generation_is_charged_to_the_same_owner_as_its_resume(
        self, open_and_metered, post,
    ):
        application, owner = open_and_metered
        client = self._signed_in(application)
        with_material(client)
        top_up(client)

        public_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        # The charge and the resume row have to share a key. Filed apart, a
        # failure refunds nothing: ``refund_on_failure`` looks the owner up on
        # the resume.
        charge = next(
            entry for entry in client.get('/api/credits').get_json()['history']
            if entry['reason'] == 'generation'
        )
        assert charged_resume(application, charge) == public_id
        # And that résumé is filed under the same account the credit came from.
        assert application.extensions['resume_services'].repository.find_public(
            public_id, owner=owner,
        ) is not None

    def test_running_out_refuses_the_next_one(self, open_and_metered, post):
        application, _ = open_and_metered
        client = self._signed_in(application)
        with_material(client)

        # Nothing bought, so the very first one is the one that is refused.
        refused = post(client, '/api/resumes', json={'job_posting': POSTING})

        assert refused.status_code == 402
        assert 'Out of credits' in refused.get_json()['error']
