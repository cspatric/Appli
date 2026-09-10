"""The plan that is bought once and delivered over a year.

Twelve card instalments, one sale, and forty credits a month for twelve months.
The interesting half is the delivery: nothing runs monthly, so the months are
handed over the next time somebody looks at their balance, and the thing being
tested is that a month cannot be handed over twice.
"""

from __future__ import annotations

import pytest

from app.application.billing import Billing
from app.domain.models import CreditReason
from app.domain.plans import find_plan
from app.infrastructure.persistence.postgres_credits import PostgresCreditLedger
from app.infrastructure.persistence.postgres_grants import PostgresGrants


class TestThePlan:
    def test_it_is_a_year_in_twelve_instalments(self):
        annual = find_plan('monthly')

        assert annual.months == 12
        assert annual.price_cents == 47880
        assert round(annual.instalment_cents) == 3990

    def test_the_price_per_resume_counts_the_whole_year(self):
        # 480 résumés for R$ 478,80. Dividing by one month's forty would have
        # printed "R$ 1,00 each" for the wrong reason and "R$ 12,00" on the day
        # somebody changed the price.
        annual = find_plan('monthly')

        assert annual.total_credits == 480
        assert round(annual.price_per_resume_cents) == 100

    def test_a_one_off_plan_owes_nothing_over_time(self):
        assert find_plan('starter').months == 1
        assert not find_plan('starter').recurring


class TestHowItIsCharged:
    """One sale, twelve instalments -- and the twelve are not the buyer's to pick."""

    @staticmethod
    def _charge(plan_code: str, asked_for: int) -> int:
        """Run one card checkout and report what the gateway was asked to split it into."""
        from app.application.checkout import CheckoutService
        from app.domain.payments import Buyer, CardPayment, Charge

        seen: list[int] = []

        class Gateway:
            name = 'stub'

            def is_available(self) -> bool:
                return True

            def charge_card(self, *, buyer, cents, description, reference, card):
                seen.append(card.installments)

                return Charge(reference='ref', settlement='paid')

        service = CheckoutService(_NullBilling(), Gateway(), _NullPurchases())
        service._card(  # noqa: SLF001
            'buyer',
            find_plan(plan_code),
            Buyer(name='Ana', email='ana@example.com', document='39053344705'),
            CardPayment(token='tok', installments=asked_for),
        )

        return seen[0]

    def test_the_annual_plan_is_charged_in_twelve_whatever_was_asked_for(self):
        # The page quoted "12x de R$ 39,90". A request saying one instalment
        # would charge the whole year at once against a price nobody was shown.
        assert self._charge('monthly', asked_for=1) == 12

    def test_and_a_plan_bought_outright_keeps_the_buyer_s_choice(self):
        # How many instalments is the buyer's business on a plan sold outright.
        assert self._charge('season', asked_for=3) == 3


class _NullPurchases:
    """Enough purchase store to get through one charge."""

    def start(self, **fields):
        from types import SimpleNamespace

        return SimpleNamespace(id=1, public_id='p')

    def reference(self, purchase_id, order_id):
        return True

    def settle(self, *args, **kwargs):
        return True

    def mark_paid(self, *args, **kwargs):
        return True

    def mark_failed(self, *args, **kwargs):
        return True


class _NullBilling:
    def fulfil(self, owner, plan):
        return 0

    def balance(self, owner):
        return 0


@pytest.fixture
def account(database):
    """An account row, so the schedule's foreign key has something to point at."""
    def build(name: str = 'buyer') -> str:
        with database.connect() as connection:
            connection.execute(
                'INSERT INTO users (id, email, name) VALUES (%s, %s, %s)',
                (name, f'{name}@example.com', name.title()),
            )

        return name

    return build


@pytest.fixture
def billing(database):
    return Billing(
        PostgresCreditLedger(database), None, PostgresGrants(database), enabled=True
    )


def move_due(database, owner: str, months: int) -> None:
    """Pretend the calendar advanced. Cheaper and steadier than sleeping."""
    with database.connect() as connection:
        connection.execute(
            "UPDATE credit_grants SET next_grant_at = next_grant_at - make_interval(months => %s) "
            'WHERE owner = %s',
            (months, owner),
        )


class TestBuyingIt:
    def test_the_first_month_arrives_at_the_till(self, billing, account):
        buyer = account()

        billing.fulfil(buyer, find_plan('monthly'))

        assert billing.balance(buyer) == 40

    def test_and_the_other_eleven_are_owed(self, billing, database, account):
        buyer = account()

        billing.fulfil(buyer, find_plan('monthly'))

        assert PostgresGrants(database).pending(buyer) == 11

    def test_nothing_is_owed_by_a_plan_bought_once(self, billing, database, account):
        buyer = account()

        billing.fulfil(buyer, find_plan('starter'))

        assert PostgresGrants(database).pending(buyer) == 0
        assert billing.balance(buyer) == find_plan('starter').credits


class TestTheMonthsArriving:
    def test_a_month_that_has_come_due_lands_on_the_next_look(self, billing, database, account):
        buyer = account()
        billing.fulfil(buyer, find_plan('monthly'))
        move_due(database, buyer, 1)

        assert billing.balance(buyer) == 80

    def test_and_reading_it_again_does_not_pay_twice(self, billing, database, account):
        # The whole point of the conditional UPDATE. A balance is read on every
        # page; if reading it granted, the annual plan would be infinite.
        buyer = account()
        billing.fulfil(buyer, find_plan('monthly'))
        move_due(database, buyer, 1)

        billing.balance(buyer)

        assert billing.balance(buyer) == 80

    def test_three_months_away_is_three_months_waiting(self, billing, database, account):
        buyer = account()
        billing.fulfil(buyer, find_plan('monthly'))
        move_due(database, buyer, 3)

        assert billing.balance(buyer) == 40 + 120

    def test_the_year_stops_when_the_year_is_over(self, billing, database, account):
        # Eleven owed, and not a month more however long somebody stays away.
        buyer = account()
        billing.fulfil(buyer, find_plan('monthly'))
        move_due(database, buyer, 60)

        assert billing.balance(buyer) == 480
        assert PostgresGrants(database).pending(buyer) == 0

    def test_a_released_month_says_what_it_was_in_the_ledger(self, billing, database, account):
        # Not another `purchase`: nothing was bought in month seven.
        buyer = account()
        billing.fulfil(buyer, find_plan('monthly'))
        move_due(database, buyer, 1)
        billing.balance(buyer)

        assert billing.history(buyer)[0].reason is CreditReason.INSTALMENT

    def test_asking_to_spend_releases_first(self, billing, database, account):
        # Telling somebody to buy more while holding a month that came due this
        # morning is the worst version of this feature.
        from app.domain.errors import InsufficientCredits

        buyer = account()
        billing.fulfil(buyer, find_plan('monthly'))
        for _ in range(40):
            billing.charge(buyer, None)

        move_due(database, buyer, 1)
        billing.require_credit(buyer)  # does not raise

        with pytest.raises(InsufficientCredits):
            Billing(PostgresCreditLedger(database), None, None, enabled=True).require_credit('nobody')

    def test_one_account_never_takes_another_s_month(self, billing, database, account):
        mine, theirs = account('mine'), account('theirs')
        billing.fulfil(mine, find_plan('monthly'))
        move_due(database, mine, 1)

        assert billing.balance(theirs) == 0
        assert billing.balance(mine) == 80


class TestWhenItCannotBeRead:
    def test_a_broken_schedule_does_not_break_the_balance(self, database, account):
        class Broken:
            def open(self, owner, plan, credits, months):
                raise RuntimeError('down')

            def claim_due(self, owner):
                raise RuntimeError('down')

        buyer = account()
        billing = Billing(PostgresCreditLedger(database), None, Broken(), enabled=True)
        billing._ledger.grant(buyer, 5, CreditReason.ADJUSTMENT, 'seed')  # noqa: SLF001

        assert billing.balance(buyer) == 5

    def test_and_billing_works_with_no_schedule_at_all(self, database, account):
        buyer = account()
        billing = Billing(PostgresCreditLedger(database), enabled=True)

        billing.fulfil(buyer, find_plan('monthly'))

        assert billing.balance(buyer) == 40
