"""Taking money for a plan, two ways.

**Pix** is opened here: a customer, an order, and a QR code, all through the
API. Nothing sensitive passes through this server — a Pix charge is a string and
an image — so there is no reason to send somebody elsewhere for it, and every
reason not to: the buyer stays on the page and the credits land while they are
still looking at it.

**Card** goes to Appmax's hosted checkout, and that is deliberate. Taking a card
number here would put this server in PCI scope to sell a PDF. The payment module
says so at the top of the file and this respects it: the card is entered on
Appmax's page, and what comes back is a paid order.

The two settle differently, and that asymmetry is the reason this module is not
shorter. A Pix order is ours from the first call, so its id is written down
before the buyer has paid and matching the payment later is exact. A hosted link
creates the order on Appmax's side only when somebody pays, so there is nothing
to write down and the payment is matched afterwards, by buyer and amount. When a
choice exists, the exact one is offered first.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Literal

from ..domain.errors import PaymentFailed
from ..domain.plans import Plan
from ..infrastructure.payments.appmax import AppmaxClient, PixCharge
from ..infrastructure.persistence.postgres_purchases import PostgresPurchases
from .billing import Billing

log = logging.getLogger(__name__)

Method = Literal['pix', 'card']

#: What Appmax needs a phone to look like. A buyer types it however they like.
DIGITS = re.compile(r'\D+')


@dataclass(frozen=True)
class Buyer:
    """Who is paying. Appmax scores this, so it is not decoration.

    ``ip`` is the buyer's and not this server's: it feeds the anti-fraud score,
    and sending the host's address makes every order in the country look like it
    came from one machine.
    """

    name: str
    email: str
    phone: str
    document: str
    ip: str

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name.split() else self.name

    @property
    def last_name(self) -> str:
        parts = self.name.split()

        return ' '.join(parts[1:]) if len(parts) > 1 else parts[0] if parts else ''

    @property
    def digits_phone(self) -> str:
        return DIGITS.sub('', self.phone)

    @property
    def digits_document(self) -> str:
        return DIGITS.sub('', self.document)


@dataclass(frozen=True)
class Checkout:
    """What the page needs to collect the money."""

    purchase_id: int
    plan: str
    credits: int
    cents: int
    method: Method
    status: Literal['pix_pending', 'redirect', 'fulfilled']

    #: Pix: the image, the copy-and-paste string, and when it dies.
    pix_qrcode: str = ''
    pix_code: str = ''
    pix_expires_at: str = ''
    order_id: str = ''

    #: Card: where to send the browser.
    checkout_url: str = ''

    message: str = ''


class CheckoutService:
    """Opens a payment and hands back whatever the buyer has to do next."""

    def __init__(self, billing: Billing, payments: AppmaxClient, store: PostgresPurchases) -> None:
        self._billing = billing
        self._payments = payments
        self._store = store

    def open(self, *, owner: str, plan: Plan, method: Method, buyer: Buyer) -> Checkout:
        if not self._payments.is_available():
            return self._demo(owner, plan, method)

        if method == 'pix':
            return self._pix(owner, plan, buyer)

        return self._card(owner, plan, buyer)

    # -- Pix -----------------------------------------------------------------

    def _pix(self, owner: str, plan: Plan, buyer: Buyer) -> Checkout:
        customer_id = self._payments.create_customer(
            first_name=buyer.first_name,
            last_name=buyer.last_name,
            email=buyer.email,
            phone=buyer.digits_phone,
            ip=buyer.ip,
            document_number=buyer.digits_document or None,
            products=[self._product(plan)],
        )

        order_id = self._payments.create_order(
            customer_id=customer_id,
            products=[self._product(plan)],
            products_value=plan.price_cents,
        )

        # Written down before the charge is asked for. If the Pix call fails
        # after the order exists, the record is what lets somebody find the
        # orphan instead of it becoming a payment nobody can attribute.
        purchase_id = self._store.start(
            owner=owner,
            email=buyer.email,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method='pix',
            order_id=str(order_id),
        )

        charge: PixCharge = self._payments.pay_with_pix(
            order_id, document_number=buyer.digits_document or None
        )

        return Checkout(
            purchase_id=purchase_id,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method='pix',
            status='pix_pending',
            pix_qrcode=charge.qrcode_base64,
            pix_code=charge.emv,
            pix_expires_at=charge.expires_at,
            order_id=str(order_id),
            message='Pague o Pix para liberar os créditos. A tela avisa sozinha.',
        )

    # -- Card ----------------------------------------------------------------

    def _card(self, owner: str, plan: Plan, buyer: Buyer) -> Checkout:
        link = self._payments.create_payment_link(
            name=f'{plan.name} — {plan.credits} créditos',
            description=plan.blurb,
            value=plan.price_cents,
            # Boleto rides along: it costs nothing to offer and some buyers only
            # have that. Pix is absent here because it has its own path above,
            # where the buyer never leaves the page.
            payments=('credit-card', 'boleto'),
        )

        checkout_url = next(
            (str(link[key]) for key in ('checkout_url', 'url', 'payment_link', 'link')
             if str(link.get(key) or '').startswith('http')),
            '',
        )

        purchase_id = self._store.start(
            owner=owner,
            email=buyer.email,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            checkout=checkout_url,
            method='card',
        )

        return Checkout(
            purchase_id=purchase_id,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method='card',
            status='redirect',
            checkout_url=checkout_url,
            message='Você vai pagar na página segura da Appmax. O cartão não passa por aqui.',
        )

    # -- No merchant credentials ---------------------------------------------

    def _demo(self, owner: str, plan: Plan, method: Method) -> Checkout:
        """Nothing is charged, and the answer says so.

        Better than refusing: the whole flow can be exercised on a laptop, and
        nobody is left believing a card was charged.
        """
        self._billing.fulfil(owner, plan)

        purchase_id = self._store.start(
            owner=owner, email='', plan=plan.code, credits=plan.credits,
            cents=plan.price_cents, method=method,
        )
        self._store.mark_paid(purchase_id)

        return Checkout(
            purchase_id=purchase_id,
            plan=plan.code,
            credits=plan.credits,
            cents=plan.price_cents,
            method=method,
            status='fulfilled',
            message='Créditos liberados sem cobrança: nenhum meio de pagamento configurado.',
        )

    # -- Polling -------------------------------------------------------------

    def status(self, owner: str, purchase_id: int) -> dict[str, Any]:
        """Where a purchase stands, and grant its credits if it has been paid.

        The page polls this while a Pix is open. It is a second way in beside the
        webhook rather than a replacement: a webhook that never arrives is a
        customer who paid and got nothing, and polling costs one API call every
        few seconds for as long as somebody is actually watching.
        """
        purchase = self._store.find(purchase_id, owner)

        if purchase is None:
            return {'status': 'unknown'}

        if purchase.is_settled:
            return {'status': 'paid', 'balance': self._billing.balance(owner)}

        if purchase.order_id and self._confirm(purchase.order_id, purchase.id, owner, purchase.plan):
            return {'status': 'paid', 'balance': self._billing.balance(owner)}

        return {'status': purchase.status, 'balance': self._billing.balance(owner)}

    def _confirm(self, order_id: str, purchase_id: int, owner: str, plan_code: str) -> bool:
        """Ask Appmax whether the money arrived, and grant once if it did."""
        from ..domain.plans import find_plan

        try:
            order = self._payments.order(int(order_id))
        except (PaymentFailed, ValueError, TypeError) as failure:
            log.warning('Could not read Appmax order %s: %s', order_id, failure)

            return False

        from .purchases import PAID_STATUSES

        if str(order.get('status') or '').lower() not in PAID_STATUSES:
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
        log.info('Pix confirmed: granted %s credits to %s', plan.credits, owner)

        return True

    @staticmethod
    def _product(plan: Plan) -> dict[str, Any]:
        return {
            'sku': f'credits-{plan.code}',
            'name': f'{plan.name} — {plan.credits} créditos',
            'qty': 1,
            'digital_product': 1,
            'unit_value': plan.price_cents,
        }
