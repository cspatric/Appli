"""Escaping, URL handling and template rendering."""

from __future__ import annotations

import pytest

from app.domain.models import ResumeContent
from app.infrastructure.latex.escaping import (
    escape,
    escape_url,
    mailto_url,
    tel_url,
    web_url,
)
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


class TestContactLinks:
    """A resume carries three kinds of link, and two of them were plain text.

    A phone number nobody can tap is a number the reader retypes into a keypad,
    and an email address nobody can click is one they retype into a mail
    client. Both were printed as text in all five layouts.
    """

    @pytest.mark.parametrize('written, dialled', [
        ('+55 31 98929-0301', 'tel:+5531989290301'),
        ('(11) 98888 7777', 'tel:11988887777'),
        ('+1 (415) 555-2671', 'tel:+14155552671'),
        ('11 9 8888 7777', 'tel:11988887777'),
    ])
    def test_a_number_written_the_way_people_write_them_still_dials(self, written, dialled):
        # `tel:` takes the number and nothing else, so the spaces, brackets and
        # dashes have to come out before it is a valid target.
        assert tel_url(written) == dialled

    def test_the_country_code_is_kept(self):
        # Dropping the plus makes an international number dial the wrong place.
        assert tel_url('+55 31 98929-0301').startswith('tel:+')

    @pytest.mark.parametrize('not_a_number', ['123', '', 'ramal 42', '1' * 25, None])
    def test_and_anything_that_is_not_a_number_is_not_linked(self, not_a_number):
        # A dead `href` is worse than none: it looks clickable and goes
        # nowhere. The templates print plain text when they get an empty target.
        assert tel_url(not_a_number) == ''

    def test_an_address_becomes_a_mailto(self):
        assert mailto_url('ana@example.com') == 'mailto:ana@example.com'

    def test_and_keeps_compiling_when_it_carries_latex_syntax(self):
        # An underscore in an address is ordinary, and unescaped it is a
        # subscript that brings the compilation down.
        assert mailto_url('a_b%c@example.com') == r'mailto:a\_b\%c@example.com'

    @pytest.mark.parametrize('not_an_address', ['ana at example.com', 'ana@', '@example.com', ''])
    def test_and_anything_that_is_not_one_is_not_linked(self, not_an_address):
        assert mailto_url(not_an_address) == ''

    def test_a_domain_gets_the_scheme_it_needs(self):
        assert web_url('www.example.dev') == 'https://www.example.dev'

    def test_and_one_that_has_a_scheme_does_not_get_a_second(self):
        # The templates used to write `'https://' ~ website` unconditionally,
        # so anybody who pasted a full address got `https://https://...`: a
        # link that compiles, looks right and goes nowhere.
        assert web_url('https://example.dev') == 'https://example.dev'

    def test_however_it_was_capitalised(self):
        assert web_url('HTTPS://Example.dev') == 'https://Example.dev'

    @pytest.mark.parametrize('hostile', ['javascript:alert(1)', 'data:text/html,x', 'mailto:a@b.co'])
    def test_and_a_scheme_that_is_not_the_web_is_refused_rather_than_prefixed(self, hostile):
        assert web_url(hostile) == ''


class TestEveryLayoutLinksItsContacts:
    @pytest.fixture
    def renderer(self, settings):
        return LatexRenderer(settings, YamlProfile(settings.profile), TEMPLATES)

    LAYOUTS = ['classic', 'compact', 'modern', 'banner', 'sidebar']

    @pytest.mark.parametrize('template', LAYOUTS)
    def test_the_email_is_clickable(self, renderer, template):
        assert 'mailto:' in renderer.render(ResumeContent(summary='S'), 'en', template)

    @pytest.mark.parametrize('template', LAYOUTS)
    def test_and_so_is_the_phone_number(self, renderer, template):
        assert r'\href{tel:' in renderer.render(ResumeContent(summary='S'), 'en', template)

    @pytest.mark.parametrize('template', LAYOUTS)
    def test_and_the_website_has_exactly_one_scheme(self, renderer, template):
        assert 'https://https://' not in renderer.render(ResumeContent(summary='S'), 'en', template)

    def test_a_project_link_without_a_scheme_still_points_somewhere(self, renderer):
        # Typed as `github.com/me/thing`, which is how people write them, this
        # used to fail the URL check and render an empty target.
        content = ResumeContent(
            summary='S',
            projects=[{'name': 'Thing', 'period': '2024', 'link': 'github.com/me/thing',
                       'bullets': ['Did it.']}],
        )

        assert 'https://github.com/me/thing' in renderer.render(content, 'en')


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

    def test_a_project_with_no_link_offers_nothing_to_click(self, renderer):
        # "(Ver projeto)" over an empty \href is a control that looks clickable
        # and goes nowhere.
        output = renderer.render(
            ResumeContent(summary='s', projects=[
                {'name': 'Pauta', 'period': '2024', 'link': '', 'bullets': ['Did a thing.']},
            ]),
            'pt',
        )

        assert 'Pauta' in output
        assert 'Ver projeto' not in output
        assert '\\href{}' not in output

    def test_nor_does_one_whose_link_is_not_an_address(self, renderer):
        # The guard is on the filtered value, not the raw field: "em breve" is
        # truthy and is not a URL, and it used to print the link anyway.
        output = renderer.render(
            ResumeContent(summary='s', projects=[
                {'name': 'Pauta', 'period': '2024', 'link': 'em breve', 'bullets': []},
            ]),
            'pt',
        )

        assert 'Ver projeto' not in output

    def test_a_record_with_no_title_is_not_printed_at_all(self, renderer):
        # It has nothing to say, and it drew an empty bold line with a date
        # beside it.
        output = renderer.render(
            ResumeContent(summary='s', experience=[
                {'role': '', 'period': 'mar 2025', 'bullets': ['Something.']},
            ]),
            'pt',
        )

        assert 'mar 2025' not in output
        assert 'Something.' not in output

    def test_an_empty_bullet_takes_no_line(self, renderer):
        output = renderer.render(
            ResumeContent(summary='s', experience=[
                {'role': 'Acme | Dev', 'period': '2024', 'bullets': ['Real one.', '', '   ']},
            ]),
            'pt',
        )

        assert output.count('\\item') == 1

    def test_the_header_leaves_no_bar_behind_a_field_nobody_filled_in(self, renderer):
        # The separators used to be written between three fixed slots, so a
        # profile with no website printed "| |" in the middle of its header.
        output = renderer.render(ResumeContent(summary='s'), 'pt', 'classic', owner='nobody')

        assert '\\textbar{} \\textbar{}' not in output

    def test_an_address_is_printed_without_its_scheme(self, renderer):
        # The click still goes to the whole address; the line is what gets
        # shorter, and the header is the line competing hardest for width.
        from app.infrastructure.latex.escaping import short_label

        assert short_label('https://www.linkedin.com/in/ana-julia/') == 'linkedin.com/in/ana-julia'

    def test_every_entry_is_wrapped_so_it_cannot_split_across_pages(self, renderer):
        # A minipage never breaks. Asserted on the source rather than on a PDF
        # because it is a property of the template, and compiling one here
        # would need TeX for a question TeX does not decide.
        output = renderer.render(
            ResumeContent(summary='s', experience=[
                {'role': 'Acme | Dev', 'period': '2024', 'bullets': ['One.', 'Two.']},
            ]),
            'pt',
        )

        assert '\\begin{minipage}' in output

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
        # No link at all, rather than a link to nothing. The target is dropped
        # for the same reason as before -- an \href target is rebuilt by
        # hyperref, so a backslash there would come back to life -- and the
        # value is then printed as escaped text instead of being wrapped in an
        # empty \href. A dead link looks clickable and goes nowhere.
        assert '\\href{}' not in output
        assert '\\textbackslash{}openin' in output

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
            # Printed as text, not wrapped in an empty link. See the note on
            # the same case above.
            assert '\\href{}' not in output, name
            assert '\\textbackslash{}input' in output, name


class TestCompilerLocator:
    def test_it_reports_what_the_machine_has(self):
        found = CompilerLocator().find()

        assert found is None or found.name in ('tectonic', 'pdflatex')

    def test_pdflatex_needs_two_passes(self):
        found = CompilerLocator().find()

        if found and found.name == 'pdflatex':
            assert found.passes == 2
