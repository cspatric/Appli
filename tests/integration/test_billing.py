"""Credits: what a generation costs, and what happens when it fails."""

from __future__ import annotations

import pytest

from app.domain.plans import PLANS, WELCOME_CREDITS
from tests.conftest import POSTING, StubSelector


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
    client = metered.test_client()
    sign_in(client)
    with_material(client)

    return client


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
    def test_a_new_account_is_welcomed_once(self, metered, sign_in):
        client = metered.test_client()
        sign_in(client)

        assert balance(client) == WELCOME_CREDITS

    def test_signing_in_again_does_not_top_it_up(self, metered, sign_in, post):
        client = metered.test_client()
        sign_in(client)
        post(client, '/auth/logout')
        sign_in(client)

        assert balance(client) == WELCOME_CREDITS


class TestPaying:
    def test_a_generation_costs_a_credit(self, buyer, post):
        post(buyer, '/api/resumes', json={'job_posting': POSTING})

        assert balance(buyer) == WELCOME_CREDITS - 1

    def test_the_ledger_says_what_it_was_for(self, buyer, post):
        resume_id = post(buyer, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        latest = buyer.get('/api/credits').get_json()['history'][0]
        assert latest['reason'] == 'generation'
        assert latest['amount'] == -1
        assert latest['resume_id'] == resume_id

    def test_an_empty_account_is_refused_with_402(self, buyer, post):
        for _ in range(WELCOME_CREDITS):
            post(buyer, '/api/resumes', json={'job_posting': POSTING})

        answer = post(buyer, '/api/resumes', json={'job_posting': POSTING})

        # 402 Payment Required, which is exactly what this is.
        assert answer.status_code == 402
        assert 'Sem créditos' in answer.get_json()['error']

    def test_and_nothing_is_left_behind_by_the_refusal(self, buyer, post):
        before = buyer.get('/api/resumes').get_json()['count']

        for _ in range(WELCOME_CREDITS + 1):
            post(buyer, '/api/resumes', json={'job_posting': POSTING})

        assert buyer.get('/api/resumes').get_json()['count'] == before + WELCOME_CREDITS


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
        post(client, '/api/resumes', json={'job_posting': POSTING})

        assert balance(client) == WELCOME_CREDITS

    def test_the_refund_shows_in_the_ledger(self, metered, sign_in, post):
        services = metered.extensions['resume_services']
        broken = StubSelector(error=RuntimeError('down'))
        object.__setattr__(services, 'selector', broken)
        services.queue._use_case._selector = broken

        client = metered.test_client()
        sign_in(client)
        with_material(client)
        post(client, '/api/resumes', json={'job_posting': POSTING})

        reasons = [entry['reason'] for entry in client.get('/api/credits').get_json()['history']]
        assert reasons[:2] == ['refund', 'generation']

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
        resume_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        services.billing.refund(f'{services.settings.oidc_redirect_base}#x', resume_id)
        services.queue.run_now(resume_id)

        assert balance(client) == WELCOME_CREDITS


class TestBuying:
    def test_a_plan_adds_its_credits(self, buyer, post):
        answer = post(buyer, '/api/credits/purchase', json={'plan': 'search'})

        assert answer.status_code == 200
        assert answer.get_json()['balance'] == WELCOME_CREDITS + 50

    def test_it_says_no_payment_was_taken(self, buyer, post):
        # With no merchant credentials this is a demo, and the answer says so
        # rather than letting somebody believe a card was charged.
        body = post(buyer, '/api/credits/purchase', json={'plan': 'starter'}).get_json()

        assert body['status'] == 'fulfilled'
        assert 'sem cobrança' in body['message']
        assert body['checkout_url'] == ''

    def test_the_free_plan_cannot_be_bought(self, buyer, post):
        assert post(buyer, '/api/credits/purchase', json={'plan': 'free'}).status_code == 404

    def test_nor_a_plan_that_does_not_exist(self, buyer, post):
        assert post(buyer, '/api/credits/purchase', json={'plan': 'gold'}).status_code == 404

    def test_a_purchase_shows_in_the_ledger(self, buyer, post):
        post(buyer, '/api/credits/purchase', json={'plan': 'starter'})

        latest = buyer.get('/api/credits').get_json()['history'][0]
        assert latest['reason'] == 'purchase'
        assert latest['amount'] == 15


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
    """``CREDITS_ENABLED`` on an instance nobody signs in to.

    The flag used to promise metering it could not deliver: with no accounts
    every ledger call short-circuited on ``owner is None``, so the balance read
    zero forever while generations stayed free. There is one account now.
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

    def test_the_local_account_starts_with_the_welcome_credits(self, open_and_metered):
        application, _ = open_and_metered
        body = application.test_client().get('/api/credits').get_json()

        assert body['enabled'] is True
        assert body['balance'] == WELCOME_CREDITS

    def test_the_welcome_is_granted_once_however_often_the_app_is_built(
        self, open_and_metered, settings,
    ):
        from app import create_app

        # Every boot and every Celery worker builds a container; none of them may
        # top the account up again.
        create_app(settings)
        create_app(settings)

        application, _ = open_and_metered
        body = application.test_client().get('/api/credits').get_json()

        assert body['balance'] == WELCOME_CREDITS
        assert [entry['reason'] for entry in body['history']] == ['welcome']

    def test_a_generation_is_charged_to_the_same_owner_as_its_resume(
        self, open_and_metered, post,
    ):
        application, owner = open_and_metered
        client = application.test_client()

        resume_id = post(client, '/api/resumes', json={'job_posting': POSTING}).get_json()['id']

        # The charge and the resume row have to share a key. Filed apart, a
        # failure refunds nothing: ``refund_on_failure`` looks the owner up on
        # the resume.
        charge = next(
            entry for entry in client.get('/api/credits').get_json()['history']
            if entry['reason'] == 'generation'
        )
        assert charge['resume_id'] == resume_id
        assert application.extensions['resume_services'].repository.find(
            resume_id, owner=owner,
        ) is not None

    def test_running_out_refuses_the_next_one(self, open_and_metered, post):
        application, _ = open_and_metered
        client = application.test_client()

        for _ in range(WELCOME_CREDITS):
            post(client, '/api/resumes', json={'job_posting': POSTING})

        refused = post(client, '/api/resumes', json={'job_posting': POSTING})

        assert refused.status_code == 402
        assert 'Sem créditos' in refused.get_json()['error']
