"""Taking money for a plan, two ways, from whichever provider is configured.

Both ways are charged here and neither sends the buyer anywhere else. **Pix**
answers with a QR code and settles later; **card** answers with an approval or a
refusal in the same request, from a token the browser produced. Nothing
sensitive passes through this server either way -- a Pix charge is a string and
an image, and a card is a token.

This module used to know how Appmax numbers its orders. It does not any more:
it talks to ``PaymentGateway``, and the provider's own steps live in the
adapter behind it. What is left is the part that is actually this
application's -- write the purchase down before charging for it, grant the
credits exactly once, and tell the page what the buyer has to do next.

**The row comes before the charge, always.** A payment that succeeds while
there is no record of it is money nobody can attribute to an account. It also
buys something the old ordering could not: the row's own id is what the
provider is told to quote back on the webhook, so a notification is matched
exactly rather than guessed at from a buyer and an amount.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any, Literal

from ..domain.errors import PaymentFailed
from ..domain.payments import Buyer, CardPayment, PaymentGateway
from ..domain.plans import Plan, find_plan
from ..infrastructure.persistence.postgres_purchases import PostgresPurchases
from .billing import Billing

log = logging.getLogger(__name__)

Method = Literal['pix', 'card']

#: Re-exported so the routes and the tests keep one import for the two things
#: they build. ``Card`` is the name this application has always used for the
#: tokenised half of a card payment; the domain calls it ``CardPayment``
#: because there it sits next to ``PixCharge`` and needed the longer noun.
Card = CardPayment

__all__ = ['Buyer', 'Card', 'Checkout', 'CheckoutService', 'Method']


@dataclass(frozen=True)
class Checkout:
    """What the page needs to collect the money."""

    #: What the page polls with. A UUID, like every id that crosses out.
    purchase_id: str
    plan: str
    credits: int
    cents: int
    method: Method
    #: ``paid`` is the card path settling in the page. There is no ``redirect``:
    #: the buyer no longer leaves for a hosted page, which is the whole point of
    #: tokenising in the browser.
    status: Literal['pix_pending', 'paid', 'refused', 'fulfilled']

    #: Pix: the image, the copy-and-paste string, and when it dies.
    pix_qrcode: str = ''
    pix_code: str = ''
    pix_expires_at: str = ''
    order_id: str = ''

    #: The provider's own word for how the charge ended -- ``accredited``,
    #: ``cc_rejected_insufficient_amount``. Carried for support, not for the
    #: buyer, who gets ``message``.
    order_status: str = ''

    message: str = ''


class CheckoutService:
    """Opens a payment and hands back whatever the buyer has to do next."""

    def __init__(
        self, billing: Billing, gateway: PaymentGateway, store: PostgresPurchases
    ) -> None:
        self._billing = billing
        self._gateway = gateway
        self._store = store

    def open(
        self, *, owner: str, plan: Plan, method: Method, buyer: Buyer, card: Card | None = None
    ) -> Checkout:
        # Before the demo branch, so an instance with no provider configured
        # holds the same line -- otherwise the one place where the rules are
        # easiest to test is the one place they are not applied.
        problems = buyer.problems()

        if problems:
            # The names of the fields, not their values. This message can end
            # up in a log, and the values are somebody's document and address.
            raise PaymentFailed(
                'These buyer details cannot be charged: ' + ', '.join(problems) + '.'
            )

        if not self._gateway.is_available():
            return self._demo(owner, plan, method)

        if method == 'pix':
            return self._pix(owner, plan, buyer)

        return self._card(owner, plan, buyer, card or Card(token=''))

    # -- Pix -----------------------------------------------------------------

    def _pix(self, owner: str, plan: Plan, buyer: Buyer) -> Checkout:
        purchase = self._store.start(
            owner=owner,
            email=buyer.email,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method='pix',
        )

        charge = self._gateway.charge_pix(
            buyer=buyer,
            cents=plan.price_cents,
            description=self._description(plan),
            reference=purchase.public_id,
        )

        self._store.reference(purchase.id, charge.reference)

        pix = charge.pix

        if pix is None:
            # The adapter promised a Pix and did not return one. Loud, because
            # the row is already written and the buyer is looking at a spinner.
            raise PaymentFailed('The payment provider opened a Pix with no QR code in it.')

        return Checkout(
            purchase_id=purchase.public_id,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method='pix',
            status='pix_pending',
            pix_qrcode=pix.qrcode_base64,
            pix_code=pix.emv,
            pix_expires_at=pix.expires_at,
            order_id=charge.reference,
            message='Pay the Pix to release the credits. This page updates on its own.',
        )

    # -- Card ----------------------------------------------------------------

    def _card(self, owner: str, plan: Plan, buyer: Buyer, card: Card) -> Checkout:
        """Charge in the page, from a token the browser produced.

        The answer arrives in this request, which is the whole difference from
        Pix: there is nothing to wait for and nothing to poll unless the
        provider says the charge is still being decided.
        """
        if not card.is_usable:
            raise PaymentFailed(
                'This card was not tokenised. The page has to run the provider SDK '
                'and send the token it produces; a card number is never accepted here.'
            )

        # A plan that delivers over a year is quoted as twelve instalments, so
        # it is charged in twelve -- whatever the client asked for. The number of
        # instalments is the buyer's choice on a plan bought outright and the
        # product's on this one: the page promised "12x de R$ 39,90", and a
        # request that said one would charge the year at once against a price
        # nobody was shown. Here rather than in the route, so it holds for every
        # caller.
        if plan.months > 1:
            card = replace(card, installments=plan.months)

        purchase = self._store.start(
            owner=owner,
            email=buyer.email,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method='card',
        )

        charge = self._gateway.charge_card(
            buyer=buyer,
            cents=plan.price_cents,
            description=self._description(plan),
            reference=purchase.public_id,
            card=card,
        )

        self._store.reference(purchase.id, charge.reference)

        paid = charge.settlement == 'paid'

        if paid:
            # `mark_paid` is the gate, not this branch: it is a conditional
            # UPDATE, so a webhook that arrived first has already granted and
            # this one does nothing.
            if self._store.mark_paid(purchase.id):
                self._billing.fulfil(owner, plan)
        elif charge.settlement == 'pending':
            log.info(
                'Card for purchase %s is still being decided (%s)',
                purchase.public_id, charge.detail or 'no detail',
            )

        return Checkout(
            purchase_id=purchase.public_id,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method='card',
            status='paid' if paid else 'refused',
            order_id=charge.reference,
            order_status=charge.detail,
            message=self._card_message(charge.settlement),
        )

    @staticmethod
    def _card_message(settlement: str) -> str:
        if settlement == 'paid':
            return 'Payment approved. The credits are on your account.'

        if settlement == 'pending':
            # Not a refusal, and saying so matters: the money may still arrive,
            # and telling somebody they were declined invites a second attempt
            # that gets them charged twice.
            return (
                'The card is still being reviewed by the issuer. This page updates '
                'on its own, and nothing else needs to be done.'
            )

        return 'The card was refused. Nothing was charged — try another card or pay by Pix.'

    # -- No provider configured ----------------------------------------------

    def _demo(self, owner: str, plan: Plan, method: Method) -> Checkout:
        """Nothing is charged, and the answer says so.

        Better than refusing: the whole flow can be exercised on a laptop, and
        nobody is left believing a card was charged.
        """
        self._billing.fulfil(owner, plan)

        purchase = self._store.start(
            owner=owner, email='', plan=plan.code, credits=plan.credits,
            cents=plan.price_cents, method=method,
        )
        self._store.mark_paid(purchase.id)

        return Checkout(
            purchase_id=purchase.public_id,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method=method,
            status='fulfilled',
            message='Credits released without charge: no payment method is configured.',
        )

    # -- Polling -------------------------------------------------------------

    def status(self, owner: str, public_id: str) -> dict[str, Any]:
        """Where a purchase stands, and grant its credits if it has been paid.

        The page polls this while a Pix is open. It is a second way in beside
        the webhook rather than a replacement: a webhook that never arrives is a
        customer who paid and got nothing, and polling costs one API call every
        few seconds for as long as somebody is actually watching.
        """
        purchase = self._store.find_public(public_id, owner)

        if purchase is None:
            return {'status': 'unknown'}

        if purchase.is_settled:
            return {'status': 'paid', 'balance': self._billing.balance(owner)}

        if purchase.order_id and self._confirm(purchase.order_id, purchase.id, owner, purchase.plan):
            return {'status': 'paid', 'balance': self._billing.balance(owner)}

        return {'status': purchase.status, 'balance': self._billing.balance(owner)}

    def abandon(self, owner: str, public_id: str) -> bool:
        """Call off a payment the buyer has walked away from.

        Two halves, and the order matters. The provider is told first, because
        that is the half that stops money arriving; the row is closed second,
        and only if it was still waiting. A Pix that has been paid in the
        seconds since is refused by the provider and stays paid here, which is
        the outcome anybody would want.

        Answers rather than raises. The caller is somebody switching from Pix
        to card, or closing a tab, and neither is a moment to fail a request
        over a payment that was going to expire anyway.
        """
        purchase = self._store.find_public(public_id, owner)

        if purchase is None or purchase.is_settled:
            return False

        if purchase.order_id:
            try:
                self._gateway.cancel(purchase.order_id)
            except PaymentFailed as failure:
                # Logged, and then the row is closed anyway: a charge this
                # application has stopped waiting for must not stay open here
                # because the provider had a bad minute.
                log.warning('Could not cancel payment %s: %s', purchase.order_id, failure)

        return self._store.abandon(purchase.id, owner)

    def settle(self, reference: str) -> bool:
        """Grant what a notified payment bought. Returns whether this call granted.

        The provider's notification is not believed -- it is a POST anyone who
        learns the URL can make, and the signature check in front of this only
        proves the body was not tampered with in flight. What is believed is
        this: the payment is re-read from the API, and the credits follow what
        the provider itself says.

        Everything that is not a grant answers ``False`` without raising: a
        payment that is not paid, one already settled, one nobody here is
        waiting for. The caller is a webhook and its only job is to say 200 --
        an exception there earns a retry of something that will fail again.
        """
        if not str(reference).strip():
            return False

        try:
            record = self._gateway.read(reference)
        except PaymentFailed as failure:
            log.warning('Could not read the notified payment %s: %s', reference, failure)

            return False

        if record.settlement != 'paid':
            log.info('Payment %s is %s, not granting', reference, record.settlement)

            return False

        # Exact first: the provider quoted back the uuid of the row that opened
        # the charge. The fallback is the provider's own id, which is on the row
        # too -- and is all there is when the notification beat the write of it,
        # or when the provider carries no reference of ours at all.
        purchase = (
            self._store.by_public(record.external) if record.external else None
        ) or self._store.by_order(str(record.reference or reference))

        if purchase is None:
            # Paid, and nothing here is waiting for it. Loud rather than a
            # guess: granting on a hunch is how somebody gets credits they did
            # not buy.
            log.error('Payment %s was paid with no purchase awaiting it', reference)

            return False

        if purchase.is_settled:
            return False

        settled = (
            self._store.mark_paid(purchase.id)
            if purchase.order_id
            else self._store.settle(purchase.id, str(record.reference or reference))
        )

        if not settled:
            return False

        plan = find_plan(purchase.plan)

        if plan is None:
            log.error('Purchase %s names plan %r, which no longer exists', purchase.id, purchase.plan)

            return False

        self._billing.fulfil(purchase.owner, plan)
        log.info(
            'Granted %s credits to %s for payment %s', plan.credits, purchase.owner, reference
        )

        return True

    def _confirm(self, reference: str, purchase_id: int, owner: str, plan_code: str) -> bool:
        """Ask the provider whether the money arrived, and grant once if it did."""
        try:
            record = self._gateway.read(reference)
        except PaymentFailed as failure:
            log.warning('Could not read payment %s: %s', reference, failure)

            return False

        if record.settlement != 'paid':
            return False

        # The UPDATE is the gate: whoever changes the row is the one that grants,
        # so a webhook and a poll arriving together cannot both pay out.
        if not self._store.mark_paid(purchase_id):
            return False

        plan = find_plan(plan_code)

        if plan is None:
            log.error('Purchase %s names plan %r, which no longer exists', purchase_id, plan_code)

            return False

        self._billing.fulfil(owner, plan)
        log.info('Payment confirmed: granted %s credits to %s', plan.credits, owner)

        return True

    @staticmethod
    def _description(plan: Plan) -> str:
        """What the buyer sees on a statement line and in a Pix app."""
        return f'{plan.name} — {plan.credits} créditos'
