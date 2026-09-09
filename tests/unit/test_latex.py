"""Escaping, URL handling and template rendering."""

from __future__ import annotations

import pytest

from app.domain.models import ResumeContent
from app.infrastructure.latex.escaping import escape, escape_url
from app.infrastructure.latex.locator import CompilerLocator
from app.infrastructure.latex.renderer import LatexRenderer
from app.infrastructure.profile.yaml_profile import YamlProfile

TEMPLATES = __import__('app.config', fromlist=['ROOT']).ROOT / 'resources' / 'templates'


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

    def for_owner(self, owner):
        """Bound or not, this double answers the same header.

        It has to exist all the same: the renderer binds before it reads, which
        is the whole of the fix for one account seeing another's name.
        """
        return self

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


class TestTheLayouts:
    """Five layouts: three preambles over one shared body, and two of their own.

    For the three that share a body, the body is what says things and the
    preamble is what they look like. `banner` and `sidebar` rearrange the page
    instead of restyling it, so they carry their own — which is exactly the pair
    where a section can silently stop rendering, and why every layout is checked
    against the same content here.
    """

    @pytest.fixture
    def renderer(self, settings):
        return LatexRenderer(settings, YamlProfile(settings.profile), TEMPLATES)

    CONTENT = ResumeContent(
        summary='A summary.',
        skills=[{'label': 'Backend', 'technologies': 'Python (FastAPI)'}],
        experience=[{'role': 'Acme | Engineer', 'period': 'Mar 2025', 'bullets': ['Built it.']}],
        projects=[{'name': 'Orbit', 'period': 'Jun 2025', 'link': 'https://example.dev',
                   'bullets': ['Scheduling.']}],
        education=[{'course': 'BSc', 'institution': 'Test University', 'period': '2024'}],
        certificates=[{'name': 'Meta Back-End', 'institution': 'Meta', 'period': '2025'}],
    )

    @pytest.mark.parametrize('template', ['classic', 'compact', 'modern', 'banner', 'sidebar'])
    def test_each_one_produces_a_whole_document(self, renderer, template):
        output = renderer.render(self.CONTENT, 'en', template)

        assert output.startswith('<#') is False, 'the Jinja comment is not output'
        assert '\\documentclass' in output
        assert output.rstrip().endswith('\\end{document}')

    @pytest.mark.parametrize('template', ['classic', 'compact', 'modern', 'banner', 'sidebar'])
    def test_each_one_says_everything_the_content_holds(self, renderer, template):
        output = renderer.render(self.CONTENT, 'en', template)

        for expected in ['A summary.', 'Python (FastAPI)', 'Acme', 'Built it.', 'Orbit',
                         'Test University', 'Meta Back-End', 'Technical Skills']:
            assert expected in output, f'{expected!r} missing from {template}'

    def test_they_are_actually_different_pages(self, renderer):
        drawn = {
            name: renderer.render(self.CONTENT, 'en', name)
            for name in ('classic', 'compact', 'modern', 'banner', 'sidebar')
        }

        assert len(set(drawn.values())) == 5
        assert '\\marginblock' in drawn['banner'], 'the labels sit in the margin'
        assert 'colorbox{aside}' in drawn['sidebar'], 'the tinted column is there'
        assert '10pt' in drawn['compact'], 'the dense one is set smaller'
        assert '\\definecolor{accent}' in drawn['modern'], 'the modern one has the accent'
        assert '\\definecolor{accent}' not in drawn['classic']

    def test_a_layout_that_no_longer_exists_falls_back_to_the_default(self, renderer):
        # A row can name a template that has since been retired, and the honest
        # answer is a resume in the default layout — not a 500 on a PDF from
        # months ago.
        assert renderer.render(self.CONTENT, 'en', 'gothic') == renderer.render(
            self.CONTENT, 'en', 'classic',
        )

    def test_the_hostile_field_is_escaped_in_every_one_of_them(self, settings):
        # The escaping lives in the shared body and in each header block, and the
        # header block is the part that is written three times.
        hostile = 'x}{\\input{/etc/passwd}{'

        for name in ('classic', 'compact', 'modern', 'banner', 'sidebar'):
            output = LatexRenderer(settings, HostileProfile(website=hostile), TEMPLATES).render(
                ResumeContent(summary='s'), 'en', name,
            )

            assert '\\input{/etc/passwd}' not in output, name
            assert '\\href{}' in output, name


class TestCompilerLocator:
    def test_it_reports_what_the_machine_has(self):
        found = CompilerLocator().find()

        assert found is None or found.name in ('tectonic', 'pdflatex')

    def test_pdflatex_needs_two_passes(self):
        found = CompilerLocator().find()

        if found and found.name == 'pdflatex':
            assert found.passes == 2
