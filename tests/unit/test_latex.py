"""Escaping, URL handling and template rendering."""

from __future__ import annotations

import pytest

from app.domain.models import ResumeContent
from app.infrastructure.latex.escaping import escape, escape_url
from app.infrastructure.latex.locator import CompilerLocator
from app.infrastructure.latex.renderer import LatexRenderer
from app.infrastructure.profile.yaml_profile import YamlProfile

TEMPLATES = __import__('app.config', fromlist=['ROOT']).ROOT / 'templates'


class HostileProfile:
    """A ``ProfileReader`` whose header holds whatever a test puts there.

    The header is user-editable through ``PUT /api/profile/header``, which takes
    a ``dict[str, str]`` and validates nothing about the values -- so a test of
    what the template does with a hostile one is testing a reachable input.
    """

    def __init__(self, **header: str) -> None:
        self._header = {'name': 'Someone', 'title': 'Engineer', 'email': 'a@b.com',
                        'phone': '+55 31 0', 'location': 'BH', 'website': 'example.com',
                        'linkedin': 'linkedin.com/in/x', 'github': 'github.com/x', **header}

    def header(self, language: str) -> dict[str, str]:
        return dict(self._header)

    def spoken_languages(self, language: str) -> list:
        return []


class TestEscaping:
    @pytest.mark.parametrize(('raw', 'expected'), [
        ('100%', r'100\%'),
        ('A & B', r'A \& B'),
        ('c_x', r'c\_x'),
        ('#1', r'\#1'),
        ('$5', r'\$5'),
        ('~', r'\textasciitilde{}'),
        ('{a}', r'\{a\}'),
    ])
    def test_latex_syntax_is_neutralised(self, raw, expected):
        assert escape(raw) == expected

    def test_the_backslash_goes_first(self):
        # Escaped last, the replacement's own backslashes would be escaped again.
        assert escape('\\cmd') == r'\textbackslash{}cmd'

    def test_none_becomes_empty(self):
        assert escape(None) == ''


class TestUrls:
    def test_a_real_url_survives_with_its_underscore(self):
        assert escape_url('https://github.com/a/b_c') == r'https://github.com/a/b\_c'

    @pytest.mark.parametrize('hostile', [
        'javascript:alert(1)',
        r'https://x.com/\input{/etc/passwd}',
        'https://x.com/{}',
        'not a url',
        '',
    ])
    def test_anything_that_is_not_a_url_is_dropped(self, hostile):
        assert escape_url(hostile) == ''


class TestRendering:
    @pytest.fixture
    def renderer(self, settings):
        return LatexRenderer(settings, YamlProfile(settings.profile), TEMPLATES)

    def test_a_missing_field_does_not_break_the_render(self, renderer):
        # The JSON comes from a language model. A resume without the link line
        # beats no resume at all.
        assert '\\documentclass' in renderer.render(ResumeContent(summary='only a summary'), 'en')

    def test_the_skills_field_is_read_by_key_and_not_as_a_method(self, renderer):
        # It was called `items`, and Jinja resolved `group.items` to dict.items,
        # rendering "<built-in method items>" into the PDF -- and compiling cleanly.
        output = renderer.render(
            ResumeContent(summary='s', skills=[{'label': 'Backend', 'technologies': 'Python'}]), 'en'
        )

        assert 'built-in method' not in output
        assert 'Python' in output

    def test_a_hostile_field_cannot_become_a_command(self, renderer):
        output = renderer.render(ResumeContent(summary=r'\input{/etc/passwd}'), 'en')

        assert r'\input{/etc/passwd}' not in output
        assert r'\textbackslash{}input' in output

    @pytest.mark.parametrize('field', ['website', 'linkedin', 'github'])
    def test_a_hostile_link_cannot_become_a_command_either(self, settings, field):
        r"""The contact links used to interpolate raw.

        Only the visible label went through ``tex``; the \href target did not,
        so a header field of ``x}{\input{/etc/passwd}{`` closed the group early
        and the rest of it ran as LaTeX. Without ``-shell-escape`` that is not a
        shell, but ``\openin`` still reads a file into the document -- and the
        header is edited through the API, so the value is not the operator's.
        """
        hostile = 'x}{}\\newread\\f\\openin\\f=/etc/passwd \\read\\f to \\l \\closein\\f \\l{'
        profile = HostileProfile(**{field: hostile})
        output = LatexRenderer(settings, profile, TEMPLATES).render(ResumeContent(summary='s'), 'en')

        assert '\\openin' not in output
        assert '\\newread' not in output
        # Dropped rather than escaped: an \href target is rebuilt by hyperref,
        # so a backslash there would come back to life.
        assert '\\href{}' in output

    def test_a_real_link_still_reaches_the_document(self, settings):
        # The guard is not allowed to cost the feature: the scheme lives in the
        # template and the filter only accepts a full URL, so the two have to
        # agree or every legitimate link renders empty.
        output = LatexRenderer(
            settings, HostileProfile(website='patricksilva.dev'), TEMPLATES,
        ).render(ResumeContent(summary='s'), 'en')

        assert '\\href{https://patricksilva.dev}' in output

    def test_section_labels_follow_the_requested_language(self, renderer, settings):
        assert 'Technical Skills' in renderer.render(ResumeContent(summary='s', skills=[
            {'label': 'Backend', 'technologies': 'Python'}]), 'en')
        assert 'Competências técnicas' in renderer.render(ResumeContent(summary='s', skills=[
            {'label': 'Backend', 'technologies': 'Python'}]), 'pt')

    def test_spoken_languages_come_from_the_profile_not_the_model(self, renderer):
        # They are fixed data; routing them through the model only created a
        # chance for it to rewrite them.
        assert 'Portuguese: Native' in renderer.render(ResumeContent(summary='s'), 'en')


class TestCompilerLocator:
    def test_it_reports_what_the_machine_has(self):
        found = CompilerLocator().find()

        assert found is None or found.name in ('tectonic', 'pdflatex')

    def test_pdflatex_needs_two_passes(self):
        found = CompilerLocator().find()

        if found and found.name == 'pdflatex':
            assert found.passes == 2
