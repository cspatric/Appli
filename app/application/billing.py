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
from ..domain.ports import CreditLedger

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

    def __init__(self, ledger: CreditLedger, *, enabled: bool) -> None:
        self._ledger = ledger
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

        return self._ledger.balance(owner)

    def welcome(self, owner: str) -> None:
        """Give the sign-up credits, once per account."""
        if not self._enabled or self._ledger.has_been_welcomed(owner):
            return

        self._ledger.grant(owner, WELCOME_CREDITS, CreditReason.WELCOME, 'Créditos de boas-vindas')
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

    def can_afford(self, owner: str | None) -> bool:
        if not self._enabled or owner is None:
            return True

        return self._ledger.balance(owner) >= CREDITS_PER_RESUME

    def require_credit(self, owner: str | None) -> None:
        """Refuse early, before a record exists to be cleaned up."""
        if not self._enabled or owner is None:
            return

        balance = self._ledger.balance(owner)

        if balance < CREDITS_PER_RESUME:
            raise InsufficientCredits(balance=balance, needed=CREDITS_PER_RESUME)

    def fulfil(self, owner: str, plan: Plan) -> int:
        """Put a bought plan's credits in the account.

        Called after a payment is settled. There is no payment provider wired in
        yet, so what settles a purchase today is an operator — see the purchase
        endpoint, which says so plainly rather than pretending.
        """
        return self._ledger.grant(
            owner, plan.credits, CreditReason.PURCHASE, f'Plano {plan.name}'
        )

    def history(self, owner: str | None, limit: int = 50) -> list:
        if not self._enabled or owner is None:
            return []

        return self._ledger.history(owner, limit)
