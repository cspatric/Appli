"""How long somebody has been working, and what a page may claim about it.

The number a resume opens with is the one fact nothing else on the page states,
so a model writes one whether or not it has grounds. A real page opened "com
mais de 4 anos de experiencia" over an experience list whose oldest entry was
March 2024. The page argued with itself and the reader only had to look down.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.domain.experience import claimable_years, counted_years, stated_years


class TestReadingASpanOutOfASentence:
    @pytest.mark.parametrize('sentence, span', [
        ('Engenheiro com mais de 4 anos de experiencia', 4),
        ('Engenheiro com mais de 4 anos de experiência', 4),
        ('Backend engineer with over seven years building payment systems', 7),
        ('Ingeniero con cinco años de experiencia', 5),
        ('Com dois anos em pagamentos', 2),
        ('12 anos de estrada', 12),
        # Singular counts: a year and a half is a span, read as the year.
        ('Um ano e meio', 1),
    ])
    def test_the_number_before_the_word_for_years(self, sentence, span):
        assert stated_years(sentence) == span

    def test_a_sentence_with_no_span_claims_none(self):
        # `None` rather than zero: "says nothing" and "says none" are different
        # facts, and only one of them is a claim to check.
        assert stated_years('Engenheiro de software focado em backend') is None

    def test_the_largest_one_wins(self):
        """A summary may name a career and one technology in the same breath.
        The career is the claim being checked."""
        assert stated_years('Seis anos de carreira, dois anos com Go') == 6

    @pytest.mark.parametrize('empty', ['', None])
    def test_nothing_is_not_a_claim(self, empty):
        assert stated_years(empty) is None


class TestCountingOffTheEntries:
    TODAY = date(2026, 9, 12)

    def test_from_the_earliest_year_to_this_one(self):
        entries = [{'period': 'mar 2024 - atual'}, {'period': 'jan 2025 - jun 2025'}]

        assert counted_years(entries, self.TODAY) == 2

    def test_an_undated_profile_counts_nothing(self):
        assert counted_years([{'period': ''}], self.TODAY) == 0

    def test_and_so_does_an_empty_one(self):
        assert counted_years([], self.TODAY) == 0
        assert counted_years(None, self.TODAY) == 0


class TestWhatThePageMayClaim:
    TODAY = date(2026, 9, 12)
    ENTRIES = [{'period': 'mar 2024 - atual'}]

    def test_what_they_say_about_themselves_wins(self):
        """They know their own history, and it covers work that never became a
        row in a list. The entries here reach back two years; they say five."""
        header = {'objective': 'Engenheiro com 5 anos de experiencia'}

        assert claimable_years(header, self.ENTRIES, self.TODAY) == 5

    def test_even_when_it_is_smaller_than_the_entries(self):
        # Somebody describing the part of their career that counts. It is their
        # page, and a resume is allowed to be modest.
        header = {'objective': 'Um ano focado em backend'}
        entries = [{'period': '2015 - atual'}]

        assert claimable_years(header, entries, self.TODAY) == 1

    def test_the_entries_stand_when_they_say_nothing(self):
        header = {'objective': 'Entrar no mercado internacional de desenvolvimento.'}

        assert claimable_years(header, self.ENTRIES, self.TODAY) == 2

    def test_and_nothing_at_all_is_nothing_to_claim(self):
        """A summary then says what they do rather than for how long. That is
        the honest sentence, not a smaller one."""
        assert claimable_years({}, [], self.TODAY) is None
