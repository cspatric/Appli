"""Inviting a friend, and every way somebody would be paid for nothing.

Most of this file is abuse. The happy path is three lines and the rules that
protect the pay-out are the rest, because a referral scheme is an endpoint that
mints credits and the interesting question is never whether it works — it is
what it does when somebody is trying.
"""

from __future__ import annotations

import pytest

from app.domain.plans import find_plan
from app.domain.referrals import (
    ALPHABET,
    CODE_LENGTH,
    REFERRAL_REWARD_CREDITS,
    link_for,
    make_code,
    normalise,
)
from app.infrastructure.persistence.postgres_referrals import PostgresReferrals


class TestTheCode:
    def test_it_avoids_the_glyphs_that_are_read_wrong(self):
        # These are typed off one screen into another, and read down a phone.
        for confusable in '0O1IL':
            assert confusable not in ALPHABET

    def test_it_is_the_declared_length(self):
        assert len(make_code()) == CODE_LENGTH

    def test_two_codes_are_not_the_same(self):
        assert len({make_code() for _ in range(200)}) == 200

    @pytest.mark.parametrize(('raw', 'expected'), [
        ('ABCD2345', 'ABCD2345'),
        ('  abcd2345  ', 'ABCD2345'),
        ('abcd2345', 'ABCD2345'),
    ])
    def test_it_is_read_the_way_it_gets_pasted(self, raw, expected):
        # Out of a chat with whitespace, or typed by somebody not holding shift.
        assert normalise(raw) == expected

    @pytest.mark.parametrize('rubbish', [
        '', None, 'SHORT', 'WAYTOOLONGFORTHIS', "'; DROP TABLE users;--", 'ABCD0000',
    ])
    def test_anything_that_is_not_a_code_becomes_nothing(self, rubbish):
        # So it never reaches the database as a query. An invalid code in a URL
        # is a visitor with no referrer, not an error page.
        assert normalise(rubbish) == ''

    def test_the_link_is_a_query_on_the_root(self):
        assert link_for('ABCD2345', 'https://appli.example.com/') == (
            'https://appli.example.com/?ref=ABCD2345'
        )


@pytest.fixture
def referrals(database):
    return PostgresReferrals(database)


@pytest.fixture
def account(database):
    """Makes accounts directly, without going through registration."""
    made = 0

    def build(name: str) -> str:
        nonlocal made
        made += 1
        user_id = f'{name}-{made}'

        with database.connect() as connection:
            connection.execute(
                'INSERT INTO users (id, email, name) VALUES (%s, %s, %s)',
                (user_id, f'{user_id}@example.com', name.title()),
            )

        return user_id

    return build


class TestMintingACode:
    def test_an_account_gets_one_on_first_read(self, referrals, account):
        assert normalise(referrals.code_for(account('alice'))) != ''

    def test_and_the_same_one_every_time(self, referrals, account):
        # It is in whatever the person already copied and shared.
        alice = account('alice')

        assert referrals.code_for(alice) == referrals.code_for(alice)

    def test_a_code_belongs_to_exactly_one_account(self, referrals, account):
        alice, bob = account('alice'), account('bob')

        assert referrals.owner_of(referrals.code_for(alice)) == alice
        assert referrals.owner_of(referrals.code_for(bob)) == bob

    def test_an_account_that_does_not_exist_has_no_code(self, referrals):
        assert referrals.code_for('nobody') == ''

    def test_an_unknown_code_belongs_to_nobody(self, referrals):
        assert referrals.owner_of('ZZZZZZZZ') is None

    def test_and_a_malformed_one_never_becomes_a_query(self, referrals):
        assert referrals.owner_of("'; DROP TABLE users;--") is None
        assert referrals.owner_of('') is None


class TestAttribution:
    def test_somebody_arriving_with_a_code_is_attributed(self, referrals, account):
        alice, bob = account('alice'), account('bob')

        assert referrals.attribute(referred_id=bob, code=referrals.code_for(alice)) == alice

    def test_nobody_refers_themselves(self, referrals, account):
        # The first thing anybody tries.
        alice = account('alice')

        assert referrals.attribute(referred_id=alice, code=referrals.code_for(alice)) is None

    def test_an_account_is_attributed_once_and_never_moved(self, referrals, account):
        # Otherwise the last link somebody clicked before buying wins, and that
        # is a thing a referrer can arrange.
        alice, eve, bob = account('alice'), account('eve'), account('bob')
        referrals.attribute(referred_id=bob, code=referrals.code_for(alice))

        assert referrals.attribute(referred_id=bob, code=referrals.code_for(eve)) is None
        assert referrals.summary(alice).invited != []
        assert referrals.summary(eve).invited == []

    def test_an_unknown_code_attributes_nobody(self, referrals, account):
        assert referrals.attribute(referred_id=account('bob'), code='ZZZZZZZZ') is None

    def test_and_so_does_a_malformed_one(self, referrals, account):
        assert referrals.attribute(referred_id=account('bob'), code='not-a-code') is None


class TestTheRewardIsClaimedOnce:
    def test_the_first_claim_names_the_referrer(self, referrals, account):
        alice, bob = account('alice'), account('bob')
        referrals.attribute(referred_id=bob, code=referrals.code_for(alice))

        assert referrals.claim_reward(bob) == alice

    def test_and_every_later_one_names_nobody(self, referrals, account):
        # The payment poll and the webhook both reach this for one purchase, by
        # design. This is the whole idempotency of minting credits.
        alice, bob = account('alice'), account('bob')
        referrals.attribute(referred_id=bob, code=referrals.code_for(alice))
        referrals.claim_reward(bob)

        assert referrals.claim_reward(bob) is None
        assert referrals.claim_reward(bob) is None

    def test_an_account_nobody_referred_claims_nothing(self, referrals, account):
        assert referrals.claim_reward(account('bob')) is None


class TestTheSummary:
    def test_it_separates_who_bought_from_who_only_signed_up(self, referrals, account):
        # Two different problems: nobody clicking, and everybody clicking and
        # nobody buying. One total hides both.
        alice = account('alice')
        code = referrals.code_for(alice)
        bought, browsing = account('bob'), account('carol')
        referrals.attribute(referred_id=bought, code=code)
        referrals.attribute(referred_id=browsing, code=code)
        referrals.claim_reward(bought)

        summary = referrals.summary(alice)

        assert (summary.rewarded, summary.pending) == (1, 1)
        assert summary.earned == REFERRAL_REWARD_CREDITS

    def test_it_never_shows_a_whole_email_address(self, referrals, database, account):
        # This is a list of other people, shown to somebody who only knows they
        # clicked a link. Their inbox is not part of the deal.
        alice, bob = account('alice'), account('bob')

        with database.connect() as connection:
            connection.execute("UPDATE users SET name = '' WHERE id = %s", (bob,))

        referrals.attribute(referred_id=bob, code=referrals.code_for(alice))

        shown = referrals.summary(alice).invited[0].name

        assert '@' not in shown
        assert shown

    def test_an_account_with_no_invites_has_a_code_and_nothing_else(self, referrals, account):
        summary = referrals.summary(account('alice'))

        assert summary.code
        assert (summary.invited, summary.rewarded, summary.pending, summary.earned) == ([], 0, 0, 0)


class TestThePayOut:
    """Through `Billing.fulfil`, which is where the reward is actually wired."""

    @pytest.fixture
    def paid(self, database):
        from app.application.billing import Billing
        from app.infrastructure.persistence.postgres_credits import PostgresCreditLedger

        store = PostgresReferrals(database)

        return Billing(PostgresCreditLedger(database), store, enabled=True), store

    def test_a_purchase_pays_whoever_invited_the_buyer(self, paid, account):
        billing, store = paid
        alice, bob = account('alice'), account('bob')
        store.attribute(referred_id=bob, code=store.code_for(alice))

        billing.fulfil(bob, find_plan('starter'))

        assert billing.balance(alice) == REFERRAL_REWARD_CREDITS

    def test_a_second_purchase_by_the_same_friend_pays_nothing(self, paid, account):
        # Per purchase, one friend on a monthly plan is an annuity.
        billing, store = paid
        alice, bob = account('alice'), account('bob')
        store.attribute(referred_id=bob, code=store.code_for(alice))
        plan = find_plan('starter')

        billing.fulfil(bob, plan)
        billing.fulfil(bob, plan)
        billing.fulfil(bob, plan)

        assert billing.balance(alice) == REFERRAL_REWARD_CREDITS

    def test_signing_up_alone_pays_nothing(self, paid, account):
        # An account costs nothing to make, so paying for one is paying for an
        # email address.
        billing, store = paid
        alice, bob = account('alice'), account('bob')
        store.attribute(referred_id=bob, code=store.code_for(alice))

        assert billing.balance(alice) == 0

    def test_the_buyer_still_gets_their_own_plan(self, paid, account):
        billing, store = paid
        alice, bob = account('alice'), account('bob')
        store.attribute(referred_id=bob, code=store.code_for(alice))
        plan = find_plan('starter')

        billing.fulfil(bob, plan)

        assert billing.balance(bob) == plan.credits

    def test_a_purchase_by_somebody_nobody_invited_pays_nobody(self, paid, account):
        billing, _ = paid
        alone = account('alone')

        billing.fulfil(alone, find_plan('starter'))

        assert billing.balance(alone) == find_plan('starter').credits

    def test_the_reward_shows_in_the_referrers_ledger_as_a_referral(self, paid, account):
        # Six months after a complaint, "where did these credits come from" has
        # to be answerable from the ledger alone.
        from app.domain.models import CreditReason

        billing, store = paid
        alice, bob = account('alice'), account('bob')
        store.attribute(referred_id=bob, code=store.code_for(alice))

        billing.fulfil(bob, find_plan('starter'))

        assert [one.reason for one in billing.history(alice)] == [CreditReason.REFERRAL]

    def test_a_referral_store_having_a_bad_minute_does_not_fail_the_purchase(self, database,
                                                                             account):
        # The customer's credits are already in the ledger by the time the
        # reward runs. Raising here turns a successful payment into something
        # somebody reconciles by hand.
        from app.application.billing import Billing
        from app.infrastructure.persistence.postgres_credits import PostgresCreditLedger

        class Broken:
            def claim_reward(self, referred_id):
                raise RuntimeError('the referral store is down')

        billing = Billing(PostgresCreditLedger(database), Broken(), enabled=True)
        bob = account('bob')
        plan = find_plan('starter')

        billing.fulfil(bob, plan)

        assert billing.balance(bob) == plan.credits

    def test_billing_works_with_no_referral_store_at_all(self, database, account):
        from app.application.billing import Billing
        from app.infrastructure.persistence.postgres_credits import PostgresCreditLedger

        billing = Billing(PostgresCreditLedger(database), enabled=True)
        bob = account('bob')

        billing.fulfil(bob, find_plan('starter'))

        assert billing.balance(bob) == find_plan('starter').credits


class TestTheEndpoint:
    def test_it_answers_with_a_link_built_from_the_configured_origin(self, secured_client, sign_in):
        # Not from the Host header: this link is meant to be copied and shared,
        # and one built from a forged header points wherever the forger likes.
        sign_in(secured_client)

        body = secured_client.get('/api/referrals').get_json()

        assert body['link'].endswith(f'/?ref={body["code"]}')
        assert body['link'].startswith('http://localhost:5000')

    def test_it_reports_the_reward_so_the_page_does_not_hardcode_it(self, secured_client, sign_in):
        sign_in(secured_client)

        assert secured_client.get('/api/referrals').get_json()['reward'] == REFERRAL_REWARD_CREDITS

    def test_and_the_reward_is_ten_because_that_is_what_the_advert_promises(self, secured_client, sign_in):
        # The flyer that opens on every visit says "ganhe 10 análises grátis"
        # and reads the number from this field, so the two cannot drift. What
        # this test holds shut is the other direction: lowering the constant
        # would quietly lower the promise on a page nobody re-read.
        sign_in(secured_client)

        assert secured_client.get('/api/referrals').get_json()['reward'] == 10

    def test_a_fresh_account_has_a_code_and_nobody_invited(self, secured_client, sign_in):
        sign_in(secured_client)

        body = secured_client.get('/api/referrals').get_json()

        assert normalise(body['code']) == body['code']
        assert (body['invited'], body['rewarded'], body['pending'], body['earned']) == ([], 0, 0, 0)

    def test_it_is_behind_the_sign_in(self, secured_client):
        assert secured_client.get('/api/referrals').status_code == 401
