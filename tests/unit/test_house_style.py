"""How everything this product writes is supposed to read.

Two rules: no em dash, and address the person rather than describe them. Both
are put in the prompts and both are enforced on the way back, for the reason
the fidelity check exists rather than a firmer instruction not to invent
things: a model that is told tends to comply, and *tends to* is the problem.
"""

from __future__ import annotations

import ast
import io
import tokenize
from pathlib import Path

import pytest

from app.config import ROOT
from app.domain.house_style import HOUSE_STYLE, plain, plain_tree
from app.domain.models import ResumeContent

DASHES = ('—', '–')


class TestTakingTheDashOut:
    @pytest.mark.parametrize('written, plainly', [
        ('Reduzi em 40% — o que tirou a fila', 'Reduzi em 40%, o que tirou a fila'),
        ('Cut it by 40% – no downtime', 'Cut it by 40%, no downtime'),
        ('Sete anos—em pagamentos', 'Sete anos, em pagamentos'),
    ])
    def test_a_dash_between_clauses_becomes_a_comma(self, written, plainly):
        # The comma is the safe choice rather than the elegant one: it is
        # grammatical wherever a dash was, which a full stop is not.
        assert plain(written) == plainly

    @pytest.mark.parametrize('written, plainly', [
        ('Acme, 2021–2024', 'Acme, 2021-2024'),
        ('Mar 2025 – Present', 'Mar 2025 - Present'),
        ('mar 2025 – atual', 'mar 2025 - atual'),
    ])
    def test_one_after_a_number_is_a_range_and_keeps_a_hyphen(self, written, plainly):
        # A resume's periods are written this way as often as `2021-2024` is,
        # and `Mar 2025, Present` is worse than the dash was. The spacing is
        # kept as written, so each is set the way it normally is.
        assert plain(written) == plainly

    def test_but_a_percentage_before_one_is_still_a_clause(self):
        # `%` is not a digit, so this is punctuation between clauses and not a
        # range. The distinction is the whole reason the rule looks left.
        assert plain('Reduzi em 40% — o que tirou a fila') == 'Reduzi em 40%, o que tirou a fila'

    def test_one_opening_a_fragment_is_dropped(self):
        assert plain('— ele existe e está pronto.') == 'ele existe e está pronto.'

    def test_and_one_closing_a_sentence_too(self):
        assert plain('Um plano não entra num currículo —') == 'Um plano não entra num currículo'

    @pytest.mark.parametrize('untouched', [
        'e-mail e back-end continuam',
        'Node.js, Next.js, TypeScript',
        'Meta Back-End Developer',
        '',
    ])
    def test_a_hyphen_is_a_different_character_doing_a_different_job(self, untouched):
        # Removing it would be breaking words to fix a style note.
        assert plain(untouched) == untouched

    def test_it_is_idempotent(self):
        once = plain('a — b — c')

        assert plain(once) == once


class TestReachingEveryString:
    def test_it_goes_through_lists_and_dicts(self):
        answer = plain_tree({'a': ['x — y', {'b': 'p — q'}], 'c': 'r — s'})

        assert answer == {'a': ['x, y', {'b': 'p, q'}], 'c': 'r, s'}

    def test_and_leaves_the_keys_alone(self):
        # They are ours, not the model's, and a key with a dash rewritten out
        # of it is a key that no longer matches.
        assert plain_tree({'a—b': 'c — d'}) == {'a—b': 'c, d'}

    def test_and_anything_that_is_not_a_string(self):
        assert plain_tree({'n': 4, 'ok': True, 'none': None}) == {'n': 4, 'ok': True, 'none': None}


class TestWhatComesBackFromAModel:
    """The reason this is a tree walk and not a call per field.

    The bullets live in a list of dicts inside `experience` and the notes
    inside `annotations`, and both are read straight through as lists. Field by
    field, the ones somebody remembered would be clean and the ones inside them
    would not.
    """

    CONTENT = {
        'title': 'Backend — Engineer',
        'summary': 'Sete anos — em pagamentos.',
        'rationale': 'Escolhi assim — porque responde à vaga.',
        'match_summary': 'Boa aderência — com lacunas.',
        'strengths': ['Python — sete anos'],
        'experience': [{'role': 'Eng', 'period': '2021–2024',
                        'bullets': ['Reduzi a latência em 40% — sem downtime']}],
        'gaps': [{'skill': 'Gong', 'why': 'Você já usa CRM — vale aprender.'}],
        'annotations': [{'section': 'summary', 'anchor': 'x', 'note': 'Entrou — porque pesa.'}],
    }

    @pytest.fixture
    def content(self):
        return ResumeContent.from_model_output(self.CONTENT)

    def test_the_fields_at_the_top(self, content):
        assert '—' not in content.title
        assert '—' not in content.summary
        assert '—' not in content.rationale
        assert '—' not in content.match_summary

    def test_and_the_ones_inside_a_list(self, content):
        assert '—' not in content.strengths[0]

    def test_and_the_bullets_inside_a_record_inside_a_list(self, content):
        assert '—' not in content.experience[0]['bullets'][0]
        assert content.experience[0]['period'] == '2021-2024'

    def test_and_the_reason_beside_a_gap(self, content):
        assert content.gaps[0]['why'] == 'Você já usa CRM, vale aprender.'

    def test_and_the_note_in_a_margin(self, content):
        assert content.annotations[0]['note'] == 'Entrou, porque pesa.'


def _sent_to_a_model(path: Path) -> list[str]:
    """Every string literal in a file that is not a docstring.

    Docstrings and comments never leave this process. Everything else in a
    prompt module or a schema is text a model reads.
    """
    source = path.read_text(encoding='utf-8')
    tree = ast.parse(source)

    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
               and isinstance(first.value.value, str):
                skip.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))

    return [
        token.string
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.STRING and token.start[0] not in skip
    ]


class TestThePromptsPractiseIt:
    """A model imitates the register of its prompt.

    Telling one never to use an em dash, in a prompt peppered with them, is
    about the least likely way to be obeyed. So the instruction is in the
    prompts and the prompts obey it.
    """

    SENT = [
        'app/domain/resume_schema.py',
        'app/application/selection_graph.py',
        'app/application/read_posting.py',
        'app/application/import_posting.py',
    ]

    @pytest.mark.parametrize('name', SENT)
    def test_nothing_a_model_is_sent_carries_a_dash(self, name):
        offending = [
            text.strip()[:80]
            for text in _sent_to_a_model(ROOT / name)
            if any(dash in text for dash in DASHES)
        ]

        assert offending == []

    def test_the_house_style_says_both_rules(self):
        assert 'em dash' in HOUSE_STYLE
        assert 'second person' in HOUSE_STYLE

    def test_and_the_only_dash_in_it_is_the_one_being_forbidden(self):
        """The one place a dash belongs: the sentence naming it.

        A rule against a character has to be able to show the character. What
        it must not do is use one in its own prose, which is the thing the rest
        of the prompt copies.
        """
        paragraphs = [block for block in HOUSE_STYLE.split('\n\n') if block.strip()]
        carrying = [
            block.split('.')[0][:60]
            for block in paragraphs
            if any(dash in block for dash in DASHES)
        ]

        assert carrying == ['HOW TO PUNCTUATE']

    @pytest.mark.parametrize('name', [
        'app/application/selection_graph.py',
        'app/application/read_posting.py',
    ])
    def test_and_every_prompt_includes_it(self, name):
        # The two calls that write prose somebody reads. A third prompt added
        # without it is a third register.
        assert 'HOUSE_STYLE' in (ROOT / name).read_text(encoding='utf-8')


class TestWritingToThePerson:
    def test_the_gap_reason_asks_for_the_second_person(self):
        # The sentence this came from read "the profile shows a bachelor's in
        # progress", which addresses somebody else about the reader while the
        # reader is the one holding the page.
        from app.domain.resume_schema import resume_schema

        why = resume_schema()['properties']['gaps']['items']['properties']['why']['description']

        assert 'second person' in why
        assert 'the candidate' in why.lower()
        assert 'your' in why.lower()
