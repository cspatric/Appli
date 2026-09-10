"""What taking money looks like, with no provider in it.

There are two payment providers in this application and they do not resemble
each other. Appmax wants a customer, then an order, then a charge against that
order, and reports the result on the order. Mercado Pago wants one call and
reports the result on the payment. Neither shape is more correct; both are just
how somebody's API happens to be arranged.

So the port is written at the level of the intent -- *charge this person this
much, by Pix or by card* -- and each adapter does whatever its provider needs to
make that true. A port shaped like either provider's steps would have forced the
other one to fake the steps it does not have, which is how an abstraction ends
up leaking the vendor it was supposed to hide.

**Cents, always.** Money crosses this boundary as an integer number of cents.
Mercado Pago's API wants reais as a decimal and Appmax wants cents; converting
is the adapter's problem, and it stays there because a float of money that
travels through three layers is a rounding error waiting for a customer.

**Never a card number.** ``CardPayment`` carries a token the browser produced,
and there is no field on it that could hold a pan or a CVV even by accident.
Both providers tokenise in the page for the same reason: a server that never
sees the number cannot leak it, and this one sells PDFs.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, Protocol

from .documents import is_document

#: How a payment ended, once the provider's own vocabulary has been dropped.
#: Every adapter maps onto these three and nothing else reaches the application.
#:
#: ``pending`` is the honest answer for an authorisation that has not been
#: captured, as well as for a Pix nobody has paid yet. Both are money that has
#: not arrived, and treating either as ``paid`` gives away a resume for a hold
#: that can still be released.
Settlement = Literal['paid', 'pending', 'refused']

#: A buyer types a phone or a CPF however they like.
DIGITS = re.compile(r'\D+')

#: What a person's name may contain. Letters in any alphabet, marks (so
#: accents survive being written as a separate code point), spaces, and the
#: three punctuation marks that appear in real names.
#:
#: Everything else is refused, and the point is not tidiness. This string is
#: forwarded to a payment provider and printed on a statement; a field that
#: takes control characters, newlines or angle brackets is a field somebody
#: will eventually put a header or a tag in.
NAME = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ '.-])*$", re.UNICODE)


def canonical(value: str) -> str:
    """One spelling per name, before anything looks at it.

    "Ávila" can arrive as one code point or as an A followed by a combining
    acute, depending on the keyboard and the operating system. The two are the
    same name and compare unequal, and the second one failed the rule above --
    a combining mark is not a word character -- so a Mac user with a
    decomposed keyboard layout was told their own name was invalid.

    Normalising is better than widening the rule to admit marks: it fixes the
    comparison as well as the match, and it is what should be stored and
    forwarded anyway.
    """
    return unicodedata.normalize('NFC', value or '')

#: Brazilian numbers are ten digits with a landline area code and eleven with
#: a mobile one. Wider than that and it is not a phone; narrower and the
#: provider rejects it with a message written for an operator.
PHONE_DIGITS = range(10, 12)

#: The dot-atom form, which is what real addresses are.
#:
#: It was written as "anything without spaces, an @, anything with a dot" and
#: that is too loose at a boundary this one crosses: ``"><script>@b.co`` and
#: ``a@b.co\x00`` both satisfied it, because neither a quote nor a NUL is
#: whitespace. Listing the characters that may appear is the only version of
#: this that fails closed. The list is RFC 5322's own for the local part, so
#: nothing anybody actually uses is turned away.
EMAIL = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r'(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$'
)

#: What a document may be written with. Digits and the four marks Brazilian
#: numbers are punctuated with, and nothing else.
#:
#: The digits are extracted before use, so ``12345678909'; --`` would have
#: been reduced to a perfectly good CPF and charged. Nothing dangerous
#: reached anything -- but a field whose validation and whose use disagree is
#: a field that will eventually be read by something that does not strip.
DOCUMENT_SHAPE = re.compile(r'^[0-9./\s-]+$')



@dataclass(frozen=True)
class Buyer:
    """Who is paying.

    Both providers score this, so it is not decoration. ``ip`` is the buyer's
    and not this server's: sending the host's address makes every order in the
    country look like it came from one machine, which is exactly the pattern
    anti-fraud is built to punish.
    """

    name: str
    email: str
    phone: str = ''
    document: str = ''
    ip: str = ''

    @property
    def first_name(self) -> str:
        parts = self.name.split()

        return parts[0] if parts else self.name

    @property
    def last_name(self) -> str:
        parts = self.name.split()

        if len(parts) > 1:
            return ' '.join(parts[1:])

        return parts[0] if parts else ''

    @property
    def digits_phone(self) -> str:
        return DIGITS.sub('', self.phone)

    @property
    def digits_document(self) -> str:
        return DIGITS.sub('', self.document)

    def problems(self) -> list[str]:
        """Every field that is wrong, named. Empty means it is chargeable.

        All of them at once rather than the first: a form that reports one
        mistake per attempt makes somebody submit four times to find out about
        four fields, and each of those attempts is a request this server has
        to answer.

        On the value object rather than only in the HTTP schema, so that a
        buyer built anywhere -- a worker, a command, a future endpoint -- is
        held to the same rules. The schema repeats the check to answer 422
        with a good message; this is what makes bypassing the schema useless.
        """
        wrong = []

        name = canonical(self.name).strip()

        if len(name) < 2 or not NAME.fullmatch(name):
            wrong.append('name')

        if not EMAIL.fullmatch(self.email.strip()) or len(self.email) > 254:
            wrong.append('email')

        if self.phone and len(self.digits_phone) not in PHONE_DIGITS:
            wrong.append('phone')

        if not DOCUMENT_SHAPE.fullmatch(self.document or '') or not is_document(self.document):
            wrong.append('document')

        return wrong

    @property
    def is_chargeable(self) -> bool:
        return not self.problems()


@dataclass(frozen=True)
class CardPayment:
    """A card, as this application is ever allowed to know one.

    ``method`` and ``issuer`` come back from the browser alongside the token
    because Mercado Pago wants to be told the brand and the issuing bank rather
    than deriving them, and the page already knows both -- its SDK worked them
    out from the first six digits to draw the instalment options. Appmax has no
    use for either and its adapter drops them.
    """

    token: str
    installments: int = 1
    method: str = ''
    issuer: str = ''
    #: The fingerprint Mercado Pago's security script leaves in the page. It
    #: raises the approval rate measurably and costs nothing to forward; an
    #: empty string is a page that did not load the script, not an error.
    device_id: str = ''

    @property
    def is_usable(self) -> bool:
        return bool(self.token.strip())


@dataclass(frozen=True)
class PixCharge:
    """What the buyer needs on screen to pay.

    ``expires_at`` comes from the provider rather than from a constant here:
    the window varies between providers and between accounts, and a countdown
    drawn from a hardcoded duration eventually tells somebody their Pix is
    alive when it is not.
    """

    qrcode_base64: str
    emv: str
    expires_at: str = ''


@dataclass(frozen=True)
class Charge:
    """A payment that has been opened, whatever it is waiting for.

    ``reference`` is the provider's own id, and it is what everything later
    hangs off: the poll re-reads it, the webhook names it, and the purchase row
    stores it. It is a string because one provider numbers payments and the
    other could stop at any time.

    ``detail`` is the provider's own word -- ``accredited``,
    ``cc_rejected_insufficient_amount``, ``aprovado``. It is carried, logged and
    never shown: the buyer gets a sentence written here, and support gets the
    word that says which of nine refusal reasons it actually was.
    """

    reference: str
    settlement: Settlement
    detail: str = ''
    pix: PixCharge | None = None


@dataclass(frozen=True)
class PaymentRecord:
    """A payment as the provider currently sees it.

    ``external`` is this application's own reference, handed to the provider
    when the charge was opened and quoted back here. It is what lets a webhook
    be matched to a purchase exactly, rather than by looking up the provider's
    id and hoping the row that stores it was written before the notification
    arrived. Providers that cannot carry one return an empty string, and the
    caller falls back to its own record.
    """

    settlement: Settlement
    reference: str = ''
    external: str = ''
    detail: str = ''


class PaymentGateway(Protocol):
    """Charging a card or opening a Pix, whoever is doing the charging.

    Implementations raise ``PaymentFailed`` for anything that will not change by
    being asked again, and ``PaymentUnavailable`` for anything that might --
    that split is the whole of the retry policy, and it exists because a buyer
    waiting on a QR code should be told to try again, not told they were
    refused.
    """

    @property
    def name(self) -> str:
        """Which provider this is, for logs and for the purchase record."""

    def is_available(self) -> bool:
        """Whether this deployment can actually charge.

        False is a normal state, not an error: an instance with no credentials
        runs the whole flow and grants the credits without charging, and says
        so. See ``CheckoutService._demo``.
        """

    def browser_config(self) -> dict[str, str]:
        """What the page needs to tokenise a card, and nothing secret.

        A publishable key is publishable; that is what the word means. Anything
        in here is served to anyone who opens the site, so an adapter that
        cannot tokenise in the browser returns an empty mapping and the page
        offers Pix alone.
        """

    def charge_pix(
        self, *, buyer: Buyer, cents: int, description: str, reference: str
    ) -> Charge:
        """Open a Pix. The returned ``Charge`` carries the QR code.

        ``reference`` is this application's own id for the purchase, handed to
        the provider so the webhook can be matched back exactly rather than
        guessed at from a buyer and an amount.
        """

    def charge_card(
        self, *, buyer: Buyer, cents: int, description: str, reference: str, card: CardPayment
    ) -> Charge:
        """Charge a tokenised card and answer with how it went."""

    def cancel(self, reference: str) -> bool:
        """Call off a payment nobody has made yet. True if it is now dead.

        Needed because a Pix that is abandoned stays payable. Somebody who
        opens one, changes their mind and pays by card has left a live QR code
        behind, and a bank app that still has it will happily pay it a day
        later -- two payments for one plan, and the second one arrives with no
        purchase waiting for it.

        Answers rather than raises for anything that is not a cancellation: a
        payment already paid, already cancelled, or unknown. The caller is
        tidying up, and failing to tidy is not worth failing a request over.
        """

    def read(self, reference: str) -> PaymentRecord:
        """Re-read a payment. ``pending`` for anything not clearly one or the other.

        Called by the poll and by the webhook, and it is the reason neither of
        them is believed: a webhook body is a string somebody posted, and this
        is the provider being asked directly.
        """
