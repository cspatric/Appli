"""Selling a plan, from the button to the credits.

Two halves that never meet in the same request.

**Starting** a purchase asks Appmax for a hosted checkout, records what is being
bought and hands back a URL. Nothing is granted here — the person has not paid.

**Settling** one happens when Appmax says an order was paid. The webhook payload
is unsigned, and the module that receives it says so plainly, so this does not
believe it: it re-reads the order through the API and grants credits only if
Appmax itself calls it paid. Anyone who learns the webhook URL can post
``order_paid`` to it; nobody can make the API agree.

Granting runs at most once per order. A webhook is retried, sometimes
enthusiastically, and handing out a plan twice for one payment is a bug found
only by whoever benefited from it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

from ..domain.errors import PaymentFailed
from ..domain.payments import PaymentGateway
from ..domain.plans import Plan
from ..infrastructure.payments.appmax import AppmaxClient
from ..infrastructure.persistence.postgres_purchases import PostgresPurchases
from .billing import Billing

log = logging.getLogger(__name__)

#: Order statuses Appmax reports for money that actually arrived.
PAID_STATUSES = frozenset({'aprovado', 'approved', 'paid', 'integrado', 'authorized'})


@dataclass(frozen=True)
class StartedPurchase:
    """What to tell the browser after a plan is chosen."""

    plan: str
    credits: int
    balance: int
    #: The same two words the API answers with, typed here so a new one has to
    #: be added in both places or neither.
    status: Literal['fulfilled', 'awaiting_payment']
    checkout_url: str = ''
    message: str = ''


class Purchases:
    """The credit side of buying a plan."""

    def __init__(
        self,
        billing: Billing,
        payments: AppmaxClient,
        store: PostgresPurchases,
        gateway: PaymentGateway | None = None,
    ) -> None:
        self._billing = billing
        self._payments = payments
        self._store = store
        # Whoever charges on this deployment, which is not necessarily Appmax.
        # Held only to answer "does this instance take money at all" -- see
        # `start`, where getting that question wrong gives the product away.
        self._gateway = gateway

    def start(self, *, owner: str, email: str, plan: Plan) -> StartedPurchase:
        """Send somebody to a hosted checkout, or hand the credits over in demo mode.

        The hosted link is Appmax's, and only Appmax's. Everything else about
        selling a plan moved to ``POST /api/checkout``, which charges in the
        page through whichever provider is configured; this endpoint is what is
        left of the older journey.

        **Which provider is asked whether this is a demo matters more than it
        looks.** It used to ask Appmax, and the answer decided whether to grant
        the plan for free. On a deployment charging through Mercado Pago --
        Appmax unconfigured, because its application is still under review --
        that made this a signed-in endpoint that handed out any plan to anybody
        who called it. So the question goes to the gateway: an instance that
        charges *at all* never gives credits away here, even when this
        particular journey cannot serve it.
        """
        charging = self._gateway.is_available() if self._gateway else self._payments.is_available()

        if not charging:
            # Nothing is configured anywhere: this is a demo, and it says so
            # rather than letting anyone believe a card was charged.
            balance = self._billing.fulfil(owner, plan)

            return StartedPurchase(
                plan=plan.code,
                credits=plan.credits,
                balance=balance,
                status='fulfilled',
                message='Credits released without charge: no payment method is configured.',
            )

        if not self._payments.is_available():
            # Something charges, but not through a hosted link. Refused rather
            # than fulfilled, and the message names the endpoint that works.
            raise PaymentFailed(
                'This deployment does not offer a hosted checkout. '
                'Open the payment with POST /api/checkout instead.'
            )

        try:
            link = self._payments.create_payment_link(
                name=f'{plan.name} — {plan.credits} créditos',
                description=plan.blurb,
                value=plan.price_cents,
            )
        except PaymentFailed as failure:
            log.warning('Appmax refused a payment link for %s: %s', plan.code, failure)
            raise

        # Appmax has called this field different things; take the first that
        # looks like a URL rather than guessing which version answered.
        checkout = next(
            (str(link[key]) for key in ('checkout_url', 'url', 'payment_link', 'link')
             if str(link.get(key) or '').startswith('http')),
            '',
        )

        self._store.start(
            owner=owner,
            email=email,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            checkout=checkout,
        )

        return StartedPurchase(
            plan=plan.code,
            credits=plan.credits,
            balance=self._billing.balance(owner) or 0,
            status='awaiting_payment',
            checkout_url=checkout,
            message='Open the checkout to pay. The credits arrive once the payment is confirmed.',
        )

    def settle(self, order_id: Any) -> bool:
        """Confirm an order with Appmax and grant what it bought.

        Returns whether this call was the one that granted. Everything else --
        an order that is not paid, one already settled, one nobody here is
        waiting for -- answers ``False`` without raising, because the caller is a
        webhook and its only job is to say 200.
        """
        if not order_id or self._store.already_settled(str(order_id)):
            return False

        try:
            order = self._payments.order(int(order_id))
        except (PaymentFailed, ValueError, TypeError) as failure:
            log.warning('Could not read Appmax order %s: %s', order_id, failure)

            return False

        if str(order.get('status') or '').lower() not in PAID_STATUSES:
            log.info('Appmax order %s is %r, not granting', order_id, order.get('status'))

            return False

        # An order we opened ourselves — a Pix — carries our own row. That is an
        # exact match, and it is tried before the guesswork below.
        pending = self._store.by_order(str(order_id))

        if pending is None:
            email = self._buyer_email(order)
            cents = self._total_cents(order)
            pending = self._store.awaiting(email=email, cents=cents) if email else None

        if pending is None:
            # Paid, and nothing here is waiting for it. Worth a loud log rather
            # than a guess: granting on a hunch is how somebody gets credits they
            # did not buy.
            log.error(
                'Appmax order %s was paid (%s cents) with no purchase awaiting it',
                order_id, self._total_cents(order),
            )

            return False

        if pending.is_settled:
            return False

        settled = (
            self._store.mark_paid(pending.id)
            if pending.order_id
            else self._store.settle(pending.id, str(order_id))
        )

        if not settled:
            return False

        from ..domain.plans import find_plan

        plan = find_plan(pending.plan)

        if plan is None:
            log.error('Purchase %s names plan %r, which no longer exists', pending.id, pending.plan)

            return False

        self._billing.fulfil(pending.owner, plan)
        log.info('Granted %s credits to %s for order %s', plan.credits, pending.owner, order_id)

        return True

    @staticmethod
    def _buyer_email(order: dict[str, Any]) -> str:
        customer = order.get('customer')
        nested = customer.get('email') if isinstance(customer, dict) else None

        return str(nested or order.get('email') or '').strip().lower()

    @staticmethod
    def _total_cents(order: dict[str, Any]) -> int:
        """Appmax reports totals in reais, as a number or a string."""
        for key in ('total', 'total_paid', 'value', 'amount'):
            raw = order.get(key)

            if raw in (None, ''):
                continue

            try:
                return round(float(str(raw).replace(',', '.')) * 100)
            except (TypeError, ValueError):
                continue

        return 0
