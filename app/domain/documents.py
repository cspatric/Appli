"""Brazilian taxpayer numbers, checked properly.

A CPF is not eleven digits; it is nine digits and two check digits computed
from them. The difference matters at a payment boundary, because a number that
is merely eleven digits long is accepted by this server, sent to the provider,
rejected there, and comes back as an error written for whoever integrated the
API rather than for the person who mistyped their own document.

Checking here also closes the cheaper problem: a field that takes letters. The
page had one, and ``123.456.789-09`` and ``abcdefghijk`` were equally welcome.

**What this does not do.** A CPF with valid check digits is well-formed, not
real, and certainly not the buyer's -- the check digits are a typo detector,
not an identity check. Nothing in this application should read a passing
result as "this person is who they say". The Receita Federal answers that
question and this module does not ask it.

There is no card-number check here either, and there is nowhere for one to
go: this server never sees a card number. The browser turns it into a token
before anything is posted, so the Luhn check belongs in the page, beside the
field -- see `mercadopago.ts` in the frontend.
"""

from __future__ import annotations

import re

#: Anything that is not a digit. Buyers type dots, dashes, slashes and spaces.
NOT_DIGITS = re.compile(r'\D+')

CPF_LENGTH = 11
CNPJ_LENGTH = 14

#: The weights each position is multiplied by, for the two CNPJ check digits.
#: Written out rather than generated: the sequence restarts at 9 partway
#: through, which no neat range expression says as clearly as the numbers do.
CNPJ_FIRST = (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
CNPJ_SECOND = (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)


def digits_of(value: str) -> str:
    """Just the digits, however the buyer punctuated them."""
    return NOT_DIGITS.sub('', value or '')


def is_cpf(value: str) -> bool:
    """Whether this is a well-formed CPF.

    ``11111111111`` and its ten siblings fail deliberately. They satisfy the
    check-digit arithmetic -- every repeated digit does -- and none of them is
    a real document, so they are the first thing anybody types to get past a
    validator that only does the maths.
    """
    number = digits_of(value)

    if len(number) != CPF_LENGTH or len(set(number)) == 1:
        return False

    body = [int(digit) for digit in number]

    for size in (9, 10):
        total = sum(body[i] * (size + 1 - i) for i in range(size))
        check = (total * 10) % 11 % 10

        if check != body[size]:
            return False

    return True


def is_cnpj(value: str) -> bool:
    """Whether this is a well-formed CNPJ. Same reasoning as ``is_cpf``."""
    number = digits_of(value)

    if len(number) != CNPJ_LENGTH or len(set(number)) == 1:
        return False

    body = [int(digit) for digit in number]

    for weights in (CNPJ_FIRST, CNPJ_SECOND):
        position = len(weights)
        total = sum(body[i] * weights[i] for i in range(position))
        remainder = total % 11
        check = 0 if remainder < 2 else 11 - remainder

        if check != body[position]:
            return False

    return True


def is_document(value: str) -> bool:
    """A CPF or a CNPJ, whichever the length says it is meant to be.

    Length first, then the arithmetic for that kind. Trying both and accepting
    either would let a ten-digit typo through as "not a CNPJ, must be a CPF".
    """
    number = digits_of(value)

    if len(number) == CPF_LENGTH:
        return is_cpf(number)

    if len(number) == CNPJ_LENGTH:
        return is_cnpj(number)

    return False
