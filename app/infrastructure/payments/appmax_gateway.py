"""Appmax behind the same port Mercado Pago sits behind.

A thin thing on purpose. ``AppmaxClient`` already speaks Appmax well; what it
does not do is look like the other provider, because Appmax charges in three
steps -- a customer, an order, then a payment against that order -- and Mercado
Pago charges in one. This is where those three steps are hidden.

The step that cannot be hidden is what a *reference* means. For Mercado Pago it
is the payment; here it is the order, because that is the object Appmax reports
a status on. Both are opaque strings to everything above this file, which is the
only reason the difference does not leak.

**Appmax does not take an external reference.** Mercado Pago is told this
application's own purchase id and hands it back on the webhook; Appmax is not
asked for one and so cannot. That is why ``purchases.py`` still matches an
Appmax webhook by buyer and amount and does not have to for Mercado Pago -- a
real difference in what the two providers can promise, not an inconsistency.
"""

from __future__ import annotations

from typing import Any

from ...domain.payments import (
    Buyer,
    CardPayment,
    Charge,
    PaymentRecord,
    PixCharge,
    Settlement,
)
from .appmax import AppmaxClient

#: Appmax order statuses that mean the money arrived. ``autorizado`` is
#: deliberately absent, for the reason given in ``domain/payments.py``.
PAID_STATUSES = frozenset({'aprovado', 'approved', 'paid', 'integrado'})

#: And the ones that mean it never will.
REFUSED_STATUSES = frozenset({
    'reprovado', 'refused', 'cancelado', 'cancelled', 'estornado', 'refunded', 'chargeback',
})

#: What shows on the buyer's statement.
SOFT_DESCRIPTOR = 'APPLI'


class AppmaxGateway:
    """``PaymentGateway`` over ``AppmaxClient``."""

    name = 'appmax'

    def __init__(self, client: AppmaxClient) -> None:
        self._client = client

    def is_available(self) -> bool:
        return self._client.is_available()

    def browser_config(self) -> dict[str, str]:
        """Nothing. Appmax JS is loaded from a fixed URL and takes no key here.

        Empty rather than a guess: the page reads this to decide whether it can
        offer a card at all, and inventing a key it cannot use would let it
        offer one that always fails.
        """
        return {}

    def charge_pix(self, *, buyer: Buyer, cents: int, description: str, reference: str) -> Charge:
        customer, order = self._open(buyer, cents, description)
        charge = self._client.pay_with_pix(order, document_number=buyer.digits_document or None)

        del customer  # Only the order is needed once the Pix exists.

        return Charge(
            reference=str(order),
            settlement='pending',
            pix=PixCharge(
                qrcode_base64=charge.qrcode_base64,
                emv=charge.emv,
                expires_at=charge.expires_at,
            ),
        )

    def charge_card(
        self, *, buyer: Buyer, cents: int, description: str, reference: str, card: CardPayment
    ) -> Charge:
        customer, order = self._open(buyer, cents, description)

        self._client.pay_with_card(
            order_id=order,
            customer_id=customer,
            token=card.token,
            holder_name=buyer.name,
            holder_document=buyer.digits_document,
            installments=card.installments,
            soft_descriptor=SOFT_DESCRIPTOR,
        )

        # Read back rather than believed. A 201 from the payment endpoint means
        # the request was accepted, and "authorised" is not "captured" -- the
        # order is what says which happened.
        record = self.read(str(order))

        return Charge(
            reference=str(order),
            settlement=record.settlement,
            detail=record.detail,
        )

    def cancel(self, reference: str) -> bool:
        """Not offered. Appmax has no cancel on an unpaid order in this client.

        False rather than a raise, and rather than a lie: the caller is
        tidying up, and it treats "could not" as an ordinary answer. An
        abandoned Appmax Pix expires on its own schedule, as it did before
        anything could be cancelled at all.
        """
        return False

    def read(self, reference: str) -> PaymentRecord:
        """Appmax reports on the order, so that is what is re-read.

        ``external`` is always empty: Appmax takes no reference of ours, so
        there is nothing for it to quote back. Callers fall back to matching on
        the order id they wrote down, which is why ``purchases.py`` still has
        the by-buyer-and-amount path for this provider and does not need one
        for the other.
        """
        try:
            order_id = int(str(reference).strip())
        except (TypeError, ValueError):
            return PaymentRecord(settlement='pending')

        status = str(self._client.order(order_id).get('status') or '').strip().lower()
        settlement: Settlement = 'pending'

        if status in PAID_STATUSES:
            settlement = 'paid'
        elif status in REFUSED_STATUSES:
            settlement = 'refused'

        return PaymentRecord(settlement=settlement, reference=str(order_id), detail=status)

    # --- The two steps that come before every charge --------------------------

    def _open(self, buyer: Buyer, cents: int, description: str) -> tuple[int, int]:
        """A customer and an order, which is what Appmax wants before money."""
        product = self._product(description, cents)

        customer = self._client.create_customer(
            first_name=buyer.first_name,
            last_name=buyer.last_name,
            email=buyer.email,
            phone=buyer.digits_phone,
            ip=buyer.ip,
            document_number=buyer.digits_document or None,
            products=[product],
        )
        order = self._client.create_order(
            customer_id=customer, products=[product], products_value=cents
        )

        return customer, order

    @staticmethod
    def _product(description: str, cents: int) -> dict[str, Any]:
        return {
            'sku': 'credits',
            'name': description[:120],
            'qty': 1,
            'digital_product': 1,
            'unit_value': cents,
        }
