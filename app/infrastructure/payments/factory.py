"""Which provider takes the money on this deployment.

One setting decides, and the default is not a name -- it is *whichever one has
credentials*. That matters because the two providers are at different stages:
Appmax needs an application reviewed before it will charge anything, and
Mercado Pago needs a key pair copied out of a panel. An instance should start
charging the moment it can, without a second variable being remembered.

``PAYMENT_GATEWAY`` overrides the choice when both are configured, which is the
only case where a default has to guess. It also accepts ``none``, for a staging
instance that should run the whole flow and charge nobody.
"""

from __future__ import annotations

import logging

from ...config import Settings
from ...domain.errors import PaymentFailed
from ...domain.payments import (
    Buyer,
    CardPayment,
    Charge,
    PaymentGateway,
    PaymentRecord,
)
from .appmax import AppmaxClient
from .appmax_gateway import AppmaxGateway
from .mercadopago import MercadoPagoClient

log = logging.getLogger(__name__)

#: Said once, so the three places that refuse cannot drift apart.
_NOTHING = 'No payment provider is configured on this instance.'


class NoGateway:
    """Charges nothing, and is honest about it.

    Not a null object that pretends to work: ``is_available`` is False, and the
    checkout reads that and grants the credits without a charge while saying
    exactly that on the page. Everything below would raise if it were called,
    and it is not called.
    """

    name = 'none'

    def is_available(self) -> bool:
        return False

    def browser_config(self) -> dict[str, str]:
        return {}

    # Signatures matched to the port rather than swallowed with `**kwargs`. A
    # null object that accepts anything is one that stops type-checking against
    # the interface it is standing in for, which is exactly when it drifts.
    def charge_pix(
        self, *, buyer: Buyer, cents: int, description: str, reference: str
    ) -> Charge:
        raise PaymentFailed(_NOTHING)

    def charge_card(
        self, *, buyer: Buyer, cents: int, description: str, reference: str, card: CardPayment
    ) -> Charge:
        raise PaymentFailed(_NOTHING)

    def cancel(self, reference: str) -> bool:
        return False

    def read(self, reference: str) -> PaymentRecord:
        return PaymentRecord(settlement='pending')


def build_gateway(settings: Settings, appmax: AppmaxClient | None = None) -> PaymentGateway:
    """The provider this instance charges with.

    ``appmax`` is passed in rather than built here because the installation
    command and the Appmax webhook route need the same client object, and two
    clients would mean two token caches and twice the calls to an endpoint with
    a rate limit on it.
    """
    mercadopago = MercadoPagoClient(settings)
    appmax_gateway = AppmaxGateway(appmax or AppmaxClient(settings))

    choice = settings.payment_gateway

    if choice == 'none':
        return NoGateway()

    if choice == 'mercadopago':
        return _or_none(mercadopago, 'MERCADOPAGO_ACCESS_TOKEN')

    if choice == 'appmax':
        return _or_none(appmax_gateway, 'APPMAX_CLIENT_ID and APPMAX_CLIENT_SECRET')

    # Unset: take whichever can actually charge. Mercado Pago first, because it
    # is the one that works without an application being reviewed -- an
    # instance with both configured is the case `PAYMENT_GATEWAY` exists for.
    for gateway in (mercadopago, appmax_gateway):
        if gateway.is_available():
            log.info('Payments: using %s.', gateway.name)

            return gateway

    log.info('Payments: no provider is configured, so nothing will be charged.')

    return NoGateway()


def _or_none(gateway: PaymentGateway, needs: str) -> PaymentGateway:
    """Honour an explicit choice, or say why it could not be honoured.

    A named provider with no credentials is a misconfiguration, and the
    alternative -- silently falling back to the other one -- is how a staging
    key ends up taking real money.
    """
    if gateway.is_available():
        log.info('Payments: using %s.', gateway.name)

        return gateway

    log.warning(
        'PAYMENT_GATEWAY names %s but %s is not set, so nothing will be charged.',
        gateway.name, needs,
    )

    return NoGateway()
