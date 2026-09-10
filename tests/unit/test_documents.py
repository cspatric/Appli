"""CPF and CNPJ check digits, and the ways people get past a weaker check.

The arithmetic is short and the test file is not, and that ratio is the point:
what is worth testing here is not that the sum works, it is every shape that a
"length is 11" check waves through -- letters, repeated digits, a transposed
pair, a number one digit short with a zero stuck on the end.

Every valid number below is a generated one whose check digits happen to work.
None of them belongs to anybody: the check digits are a typo detector and say
nothing about whether a document exists, which is exactly what the module's
own docstring refuses to claim.
"""

from __future__ import annotations

import pytest

from app.domain.documents import digits_of, is_cnpj, is_cpf, is_document

#: Well-formed CPFs, punctuated the several ways a person types them.
VALID_CPF = [
    '12345678909',
    '123.456.789-09',
    '123 456 789 09',
    ' 123.456.789-09 ',
    '39053344705',
    '390.533.447-05',
    '11144477735',
    '52998224725',
]

#: Well-formed CNPJs.
VALID_CNPJ = [
    '11222333000181',
    '11.222.333/0001-81',
    '19131243000197',
]


class TestWhatACpfIs:
    @pytest.mark.parametrize('value', VALID_CPF)
    def test_a_well_formed_one_passes_however_it_is_punctuated(self, value: str) -> None:
        assert is_cpf(value) is True

    @pytest.mark.parametrize(
        'value',
        [
            '11111111111', '00000000000', '22222222222', '99999999999',
        ],
    )
    def test_every_repeated_digit_is_refused(self, value: str) -> None:
        """They satisfy the arithmetic. All eleven of them, and none is real.

        This is the first thing anybody types to get past a validator that
        only does the maths, and it is why the module refuses them by name.
        """
        assert is_cpf(value) is False

    def test_a_transposed_pair_is_caught(self) -> None:
        """The mistake people actually make, and the reason check digits exist."""
        assert is_cpf('12345678909') is True
        assert is_cpf('12345678990') is False

    @pytest.mark.parametrize(
        'value',
        [
            'abcdefghijk',            # the bug that started this: letters
            '123.456.789-0a',         # one letter, at the end, where it hides
            '1234567890',             # ten digits
            '123456789012',           # twelve
            '',                       # nothing
            '   ',                    # whitespace
            '12345678900',            # right length, wrong first check digit
            '12345678908',            # right length, wrong second
        ],
    )
    def test_what_a_length_check_would_have_let_through(self, value: str) -> None:
        assert is_cpf(value) is False

    def test_a_cnpj_is_not_a_cpf(self) -> None:
        assert is_cpf('11222333000181') is False


class TestWhatACnpjIs:
    @pytest.mark.parametrize('value', VALID_CNPJ)
    def test_a_well_formed_one_passes(self, value: str) -> None:
        assert is_cnpj(value) is True

    @pytest.mark.parametrize('value', ['11111111111111', '00000000000000'])
    def test_repeated_digits_are_refused(self, value: str) -> None:
        assert is_cnpj(value) is False

    @pytest.mark.parametrize(
        'value',
        ['11222333000180', '1122233300018', '112223330001812', 'AA222333000181', ''],
    )
    def test_the_near_misses_are_refused(self, value: str) -> None:
        assert is_cnpj(value) is False

    def test_a_cpf_is_not_a_cnpj(self) -> None:
        assert is_cnpj('12345678909') is False


class TestTakingEither:
    @pytest.mark.parametrize('value', [*VALID_CPF, *VALID_CNPJ])
    def test_both_kinds_are_accepted(self, value: str) -> None:
        assert is_document(value) is True

    @pytest.mark.parametrize(
        'value',
        [
            '',
            '1234567890',        # ten: neither kind
            '123456789012',      # twelve: neither kind
            '1234567890123',     # thirteen: neither kind
            'not a document',
            '11111111111',
        ],
    )
    def test_anything_that_is_neither_is_refused(self, value: str) -> None:
        assert is_document(value) is False

    def test_a_short_number_is_not_rescued_by_being_tried_as_the_other_kind(self) -> None:
        """The bug in "try CPF, then try CNPJ, accept either".

        A ten-digit typo is not a CPF, and asking whether it is a CNPJ is a
        second chance it should not get. Length decides which arithmetic runs.
        """
        assert is_document('1234567890') is False


class TestStrippingPunctuation:
    @pytest.mark.parametrize(
        ('typed', 'digits'),
        [
            ('123.456.789-09', '12345678909'),
            ('11.222.333/0001-81', '11222333000181'),
            ('  12 34  ', '1234'),
            ('abc', ''),
            ('', ''),
        ],
    )
    def test_only_the_digits_survive(self, typed: str, digits: str) -> None:
        assert digits_of(typed) == digits

    def test_none_is_not_a_crash(self) -> None:
        """Reached from a field that a client may simply omit."""
        assert digits_of(None) == ''  # type: ignore[arg-type]
