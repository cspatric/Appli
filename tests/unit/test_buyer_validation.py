"""What a buyer has to be before anybody is charged.

Two layers say the same thing and neither is redundant. ``Buyer.problems`` is
the guarantee: it runs inside ``CheckoutService.open``, so a caller that never
touches HTTP is held to it. ``CheckoutRequest`` is the message: it answers 422
naming the field, which the guarantee cannot do because by then the request is
a value object with no idea what a form looks like.

Most of what is tested here is a typo, because most of what arrives is a typo.
The rest is the part that matters at a boundary: these strings are forwarded
to a payment provider and printed on a bank statement, so a name that can
carry a newline is a name that can carry a header.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.domain.payments import Buyer
from app.presentation.http.schemas import CheckoutRequest

GOOD = {
    'name': 'Ana Paula Souza',
    'email': 'ana@example.com',
    'phone': '(11) 98888-7777',
    'document': '123.456.789-09',
}


def buyer(**changes: str) -> Buyer:
    return Buyer(**{**GOOD, **changes})  # type: ignore[arg-type]


def asked(**changes: object) -> dict[str, object]:
    return {'plan': 'starter', 'method': 'pix', **GOOD, **changes}


class TestABuyerWhoCanBeCharged:
    def test_the_ordinary_case_has_no_problems(self) -> None:
        assert buyer().problems() == []
        assert buyer().is_chargeable is True

    @pytest.mark.parametrize(
        'name',
        [
            'Ana Paula Souza',
            "Maria D'Ávila",
            'Jean-Luc Picard',
            'José da Silva Jr.',
            'Æthelred Ó Súilleabháin',
            '이수진',
            'Ana',
        ],
    )
    def test_names_people_actually_have(self, name: str) -> None:
        """Accents, apostrophes, hyphens, full stops, and not only Latin."""
        assert 'name' not in buyer(name=name).problems()

    def test_a_phone_is_optional(self) -> None:
        """The provider scores it and does not require it."""
        assert buyer(phone='').problems() == []

    @pytest.mark.parametrize('phone', ['(11) 98888-7777', '11988887777', '1133334444'])
    def test_ten_and_eleven_digits_both_pass(self, phone: str) -> None:
        assert 'phone' not in buyer(phone=phone).problems()


class TestWhatIsRefused:
    @pytest.mark.parametrize(
        ('field', 'value'),
        [
            ('name', 'A1'),                  # digits belong to no name
            ('name', 'Ana 2'),
            ('name', 'X'),                   # one letter
            ('name', ''),
            ('name', '   '),
            ('email', 'nope'),
            ('email', 'a@b'),                # no dot in the domain
            ('email', 'a b@example.com'),    # a space
            ('email', ''),
            ('phone', '123'),
            ('phone', '1' * 15),
            ('document', 'abcdefghijk'),
            ('document', '11111111111'),
            ('document', '12345678900'),
            ('document', ''),
        ],
    )
    def test_each_bad_field_names_itself(self, field: str, value: str) -> None:
        assert field in buyer(**{field: value}).problems()

    def test_every_problem_at_once_rather_than_the_first(self) -> None:
        """A form that reports one mistake per attempt makes somebody submit
        four times to find out about four fields."""
        wrong = buyer(name='A1', email='nope', phone='1', document='x').problems()

        assert set(wrong) == {'name', 'email', 'phone', 'document'}


class TestWhatMustNotSurviveTheBoundary:
    """These go to a third party and onto a bank statement.

    A field that takes a newline is a field somebody puts a header in; one
    that takes angle brackets is one somebody puts a tag in. Neither is
    hypothetical for a string this application hands to somebody else's API.
    """

    @pytest.mark.parametrize(
        'name',
        [
            'Ana <script>alert(1)</script>',
            'Ana\nBcc: someone@example.com',
            'Ana\r\nContent-Type: text/html',
            'Ana\x00Souza',
            "Ana'; DROP TABLE purchases; --",
            'Ana{{7*7}}',
            'Ana${jndi:ldap://x}',
            '../../etc/passwd',
            'Ana\tSouza',
        ],
    )
    def test_a_name_carrying_something_else_is_refused(self, name: str) -> None:
        assert 'name' in buyer(name=name).problems()

    @pytest.mark.parametrize(
        'email',
        [
            'a@b.co\nBcc: someone@example.com',
            'a@b.co, other@example.com',
            '"><script>@b.co',
            'a@b.co\x00',
        ],
    )
    def test_an_email_carrying_something_else_is_refused(self, email: str) -> None:
        assert 'email' in buyer(email=email).problems()

    def test_a_document_is_digits_and_punctuation_and_nothing_else(self) -> None:
        # It reaches the provider as digits either way, so the risk is not
        # injection -- it is a charge opened against a number that is not one.
        assert 'document' in buyer(document="12345678909'; --").problems()


class TestTheHttpBoundary:
    """The same rules, answered as 422 with a sentence naming the field."""

    def test_a_good_request_validates(self) -> None:
        assert CheckoutRequest.model_validate(asked()).document == '123.456.789-09'

    @pytest.mark.parametrize(
        ('changes', 'says'),
        [
            ({'document': 'abcdefghijk'}, 'CPF'),
            ({'document': '11111111111'}, 'CPF'),
            ({'name': 'Ana <b>'}, 'name'),
            ({'email': 'nope'}, 'e-mail'),
            ({'phone': '12'}, 'phone'),
            ({'document': "12345678909'; --"}, 'CPF'),
        ],
    )
    def test_each_refusal_says_which_field_and_why(
        self, changes: dict[str, object], says: str
    ) -> None:
        with pytest.raises(ValidationError) as raised:
            CheckoutRequest.model_validate(asked(**changes))

        assert says.lower() in str(raised.value).lower()

    def test_surrounding_space_is_a_paste_artefact_not_an_answer(self) -> None:
        asked_for = CheckoutRequest.model_validate(
            asked(name='  Ana Paula Souza  ', email=' ana@example.com ')
        )

        assert asked_for.name == 'Ana Paula Souza'
        assert asked_for.email == 'ana@example.com'

    def test_a_card_without_a_token_never_becomes_a_charge(self) -> None:
        with pytest.raises(ValidationError, match='tokenised'):
            CheckoutRequest.model_validate(asked(method='card'))

    def test_a_pix_carrying_a_card_token_is_a_confused_page(self) -> None:
        with pytest.raises(ValidationError, match='no card token'):
            CheckoutRequest.model_validate(asked(method='pix', card_token='tok'))

    @pytest.mark.parametrize(
        'plan',
        ['starter OR 1=1', '../admin', 'Starter', 'plan;drop', 'a' * 41, ''],
    )
    def test_a_plan_code_is_a_code(self, plan: str) -> None:
        """It is looked up in a fixed catalogue, so nothing here reaches a
        query -- this is what stops the attempt being logged as a plan name."""
        with pytest.raises(ValidationError):
            CheckoutRequest.model_validate(asked(plan=plan))

    @pytest.mark.parametrize(
        'changes',
        [
            {'name': 'A' * 121},
            {'email': 'a' * 250 + '@b.co'},
            {'phone': '1' * 31},
            {'document': '1' * 21},
            {'card_token': 'x' * 201, 'method': 'card'},
        ],
    )
    def test_nothing_oversized_gets_in(self, changes: dict[str, object]) -> None:
        with pytest.raises(ValidationError):
            CheckoutRequest.model_validate(asked(**changes))

    @pytest.mark.parametrize('installments', [0, -1, 13, 999])
    def test_instalments_stay_inside_what_a_card_can_do(self, installments: int) -> None:
        with pytest.raises(ValidationError):
            CheckoutRequest.model_validate(
                asked(method='card', card_token='tok', installments=installments)
            )

    @pytest.mark.parametrize('brand', ['MASTER', 'master card', 'master;drop', '<b>'])
    def test_the_brand_is_a_provider_code(self, brand: str) -> None:
        """It is forwarded verbatim to the provider, so it is kept to the
        shape the provider's own codes have."""
        with pytest.raises(ValidationError):
            CheckoutRequest.model_validate(
                asked(method='card', card_token='tok', card_method=brand)
            )

    @pytest.mark.parametrize('issuer', ['24a', 'abc', '2 4', '-1'])
    def test_the_issuer_is_digits(self, issuer: str) -> None:
        with pytest.raises(ValidationError):
            CheckoutRequest.model_validate(
                asked(method='card', card_token='tok', card_issuer=issuer)
            )
