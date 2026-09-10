"""Who pays for a generation, and what happens when it fails.

This is the only place that knows a resume costs a credit. ``GenerateResume``
does not: it is told, through a callback, that a generation failed, and what that
means for somebody's balance is decided here. Threading the ledger into the use
case would have made every test of resume generation a test of billing too.

Two rules, and the second is the one that matters.

**Charge on request, not on delivery.** The credit is taken when the generation
is asked for, because that is the moment the queue accepts work and the model
call becomes inevitable. Charging on success would let a hundred requests be
queued on an empty account.

**Refund anything that failed.** A model that never answered is not a resume, and
nobody should pay for one. The refund runs at most once per resume — the ledger
enforces that — because paying somebody back twice is the same bug as charging
them twice.
"""

from __future__ import annotations

import logging

from ..domain.errors import InsufficientCredits
from ..domain.models import CreditReason
from ..domain.plans import WELCOME_CREDITS, Plan
from ..domain.ports import CreditLedger, GrantStore, ReferralStore
from ..domain.referrals import REFERRAL_REWARD_CREDITS

log = logging.getLogger(__name__)

CREDITS_PER_RESUME = 1

#: The account credits belong to when nobody signs in.
#:
#: A balance has to belong to somebody, and an instance with no OAuth client has
#: no accounts at all. Without this, enabling credits on a laptop produced a
#: counter that read zero forever while every generation stayed free: each ledger
#: call short-circuits on ``owner is None``. One account, this one, so the
#: metering can actually be exercised.
LOCAL_OWNER = 'local'


class Billing:
    """The credit side of asking for a resume."""

    def __init__(
        self,
        ledger: CreditLedger,
        referrals: ReferralStore | None = None,
        grants: GrantStore | None = None,
        *,
        enabled: bool,
    ) -> None:
        self._ledger = ledger
        # Optional, so the paths with no database behind them -- the evaluation
        # suite, most unit tests -- do not have to carry a referral store to
        # grant a credit.
        self._referrals = referrals
        self._grants = grants
        self._enabled = enabled

    @property
    def is_enabled(self) -> bool:
        """Off when nobody signs in.

        Without authentication there is no customer — there is the person who
        started the server, and metering them is theatre.
        """
        return self._enabled

    def balance(self, owner: str | None) -> int | None:
        if not self._enabled or owner is None:
            return None

        self.release_due(owner)

        return self._ledger.balance(owner)

    def welcome(self, owner: str) -> None:
        """Give the sign-up credits, once per account. There are none.

        ``WELCOME_CREDITS`` is zero: every account starts empty and buys its
        first credit. The mechanism is kept rather than deleted because the
        amount is a product lever -- a promotion, a launch week -- and one
        constant is a cheaper way to pull it than reinstating the call sites,
        the once-only guard and the ledger reason.

        The guard is what keeps the ledger honest in the meantime. Granting zero
        would write a row saying nothing happened, and an extract full of those
        is an extract nobody reads.
        """
        if not self._enabled or WELCOME_CREDITS <= 0:
            return

        if self._ledger.has_been_welcomed(owner):
            return

        self._ledger.grant(owner, WELCOME_CREDITS, CreditReason.WELCOME, 'Welcome credits')
        log.info('Granted %s welcome credits to %s', WELCOME_CREDITS, owner)

    def charge(self, owner: str | None, resume_id: int) -> None:
        """Take the credit for a generation, or refuse it."""
        if not self._enabled or owner is None:
            return

        self._ledger.spend(owner, resume_id, CREDITS_PER_RESUME)

    def refund(self, owner: str | None, resume_id: int, note: str = '') -> None:
        if not self._enabled or owner is None:
            return

        self._ledger.refund(owner, resume_id, note)

    def require_credit(self, owner: str | None) -> None:
        """Refuse early, before a record exists to be cleaned up."""
        if not self._enabled or owner is None:
            return

        # Before the refusal, not after: a month that came due this morning is
        # a credit this person has, and telling them to buy more while holding
        # it would be the worst version of this feature.
        self.release_due(owner)

        balance = self._ledger.balance(owner)

        if balance < CREDITS_PER_RESUME:
            raise InsufficientCredits(balance=balance, needed=CREDITS_PER_RESUME)

    def fulfil(self, owner: str, plan: Plan) -> int:
        """Put a bought plan's credits in the account, and pay whoever invited them.

        Called after a payment is settled, from four places -- the immediate
        path, the Pix poll, the hosted-checkout settle and the webhook. That is
        exactly why the referral reward is *here* and not at those call sites: a
        fifth one will be added some day, and it will get this for free instead
        of being the one that forgot.
        """
        balance = self._ledger.grant(
            owner, plan.credits, CreditReason.PURCHASE, f'Plano {plan.name}'
        )

        # A plan that delivers over a year hands over the first month at the
        # till and promises the rest. `months - 1`, because the one just granted
        # is one of the twelve -- and nothing is written for a plan that owes
        # nothing, so a one-off purchase leaves no schedule behind.
        if self._grants is not None and plan.months > 1:
            self._grants.open(owner, plan.code, plan.credits, plan.months - 1)

        self._reward_referrer(owner)

        return balance

    def release_due(self, owner: str | None) -> None:
        """Hand over every month this account has come due for.

        Called before a balance is read rather than by a scheduler. Nothing runs
        monthly: a cron would have to be deployed and running, and it would
        credit somebody who is not there to spend it. This grants the moment the
        number is looked at, which is the only moment it matters -- and somebody
        who comes back after three months finds three months waiting.

        Swallows its own failures for the same reason the referral reward does:
        a schedule that cannot be read must not turn "how many credits do I
        have" into an error page. The months stay owed and are handed over on
        the next look.
        """
        if not self._enabled or owner is None or self._grants is None:
            return

        try:
            for plan, credits in self._grants.claim_due(owner):
                self._ledger.grant(
                    owner, credits, CreditReason.INSTALMENT, f'Plano {plan}: mês liberado'
                )
        except Exception:  # noqa: BLE001 - a balance that cannot be topped up is still a balance
            log.exception('Could not release the scheduled credits of %s', owner)

    def _reward_referrer(self, buyer: str) -> None:
        """Five credits to whoever invited this buyer, on their first purchase.

        Swallows its own failures, and only its own. A referral that cannot be
        paid must not fail a purchase that already went through: the customer's
        credits are in the ledger by the time this runs, and raising here would
        turn a successful payment into an error somebody has to reconcile by
        hand. It is logged at warning, which is where to look for a reward that
        did not arrive.
        """
        if self._referrals is None:
            return

        try:
            # Claiming and granting are two steps and the order matters: the
            # claim is what makes this idempotent, so it has to be the one that
            # commits first. Granting first and claiming after would pay twice
            # for a purchase whose confirmation arrives twice.
            referrer = self._referrals.claim_reward(buyer)

            if referrer is None:
                return

            self._ledger.grant(
                referrer,
                REFERRAL_REWARD_CREDITS,
                CreditReason.REFERRAL,
                'Indicação de amigo',
            )
            log.info('Paid %s %s credits for inviting %s', referrer, REFERRAL_REWARD_CREDITS, buyer)
        except Exception:  # noqa: BLE001 - a reward is never worth a paid-for purchase
            log.exception('Could not pay the referrer of %s', buyer)

    def history(self, owner: str | None, limit: int = 50) -> list:
        if not self._enabled or owner is None:
            return []

        return self._ledger.history(owner, limit)
