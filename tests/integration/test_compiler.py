"""The compiler's failure paths, which are the ones that matter when it matters.

A compilation that works is already covered by every generation test. What was
never exercised is what happens when LaTeX is missing, when it runs out of time,
and when it runs and produces nothing — the last one being where the code has to
turn a hundred lines of TeX log into a sentence somebody can act on.
"""

from __future__ import annotations

import os
import time

import pytest

from app.domain.errors import CompilationFailed, CompilationTimedOut, CompilerMissing
from app.domain.models import ResumeContent
from app.infrastructure.latex.compiler import LatexCompiler
from app.infrastructure.latex.locator import Compiler, CompilerLocator

VALID = r'\documentclass{article}\begin{document}Hello\end{document}'


class EmptyLocator:
    def find(self):
        return None


class TestWithoutACompiler:
    def test_it_says_what_to_install(self, settings):
        compiler = LatexCompiler(settings, EmptyLocator())

        with pytest.raises(CompilerMissing, match='tectonic or pdflatex'):
            compiler.compile(VALID)

    def test_and_reports_itself_unavailable(self, settings):
        assert LatexCompiler(settings, EmptyLocator()).is_available() is False


@pytest.mark.latex
class TestFailures:
    def test_a_document_that_cannot_compile_names_the_first_complaint(self, settings, clean_output):
        # The LaTeX log is long and the cause is on the lines starting with "!".
        compiler = LatexCompiler(settings)

        with pytest.raises(CompilationFailed) as failure:
            compiler.compile(r'\documentclass{article}\begin{document}\undefinedcommand\end{document}')

        assert 'produced no PDF' in str(failure.value)
        assert 'Undefined control sequence' in str(failure.value)

    def test_a_compilation_that_runs_out_of_time_is_a_different_failure(
        self, settings, clean_output, monkeypatch
    ):
        # Transient, unlike a broken document: it is about the machine, and the
        # queue retries it.
        import subprocess

        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd='pdflatex', timeout=1)

        monkeypatch.setattr(subprocess, 'run', timeout)

        with pytest.raises(CompilationTimedOut) as failure:
            LatexCompiler(settings).compile(VALID)

        assert failure.value.transient is True


class TestFindingAnOldPdf:
    @pytest.mark.parametrize('token', [None, '', 'not-a-token', '../escape', 'ABCDEF123456'])
    def test_a_token_that_is_not_one_finds_nothing(self, settings, token):
        # The token names a directory. Anything that is not twelve hex characters
        # has no business being joined onto a path.
        assert LatexCompiler(settings).find_pdf(token) is None

    def test_a_token_whose_folder_was_swept_finds_nothing(self, settings):
        assert LatexCompiler(settings).find_pdf('0123456789ab') is None


@pytest.mark.latex
class TestSweeping:
    def test_yesterdays_compilations_are_removed(self, settings, clean_output):
        compiler = LatexCompiler(settings)
        old = compiler.compile(VALID).parent
        # Two days back, past the one-day retention.
        stale = time.time() - 2 * 86400
        os.utime(old, (stale, stale))

        fresh = compiler.compile(VALID).parent

        assert not old.exists()
        assert fresh.exists()

    def test_todays_are_left_alone(self, settings, clean_output):
        compiler = LatexCompiler(settings)
        first = compiler.compile(VALID).parent

        compiler.compile(VALID)

        assert first.exists()


class TestLocator:
    def test_pdflatex_asks_for_two_passes_and_tectonic_for_one(self):
        # Tectonic resolves everything in one; pdflatex needs two to settle the
        # \hfill widths.
        assert Compiler(name='pdflatex', path='/usr/bin/pdflatex', arguments=()).passes == 2
        assert Compiler(name='tectonic', path='/usr/bin/tectonic', arguments=()).passes == 1

    def test_it_finds_what_the_machine_has_or_says_it_has_none(self):
        found = CompilerLocator().find()

        assert found is None or os.access(found.path, os.X_OK)


@pytest.mark.latex
class TestEveryLayoutCompiles:
    """Three layouts, three real PDFs.

    The render tests prove the templates produce a document; only LaTeX can say
    whether that document is valid. A preamble is exactly the kind of file where
    a missing brace passes every string assertion and then fails on the machine
    that matters, so each one is put through the compiler.
    """

    CONTENT = ResumeContent(
        summary='A summary with a % and an & in it.',
        skills=[{'label': 'Backend', 'technologies': 'Python (FastAPI), C++'}],
        experience=[{'role': 'Acme | Engineer', 'period': 'Mar 2025 – Present',
                     'bullets': ['Built services in Python.']}],
        projects=[{'name': 'Orbit', 'period': 'Jun 2025', 'link': 'https://example.dev',
                   'bullets': ['Multi-tenant scheduling.']}],
        education=[{'course': 'BSc in Software Engineering', 'institution': 'Test University',
                    'period': 'Jan 2024 – Present'}],
        certificates=[{'name': 'Meta Back-End Developer', 'institution': 'Meta', 'period': '2025'}],
    )

    @pytest.mark.parametrize('template', ['classic', 'compact', 'modern', 'banner', 'sidebar'])
    def test_it_produces_a_pdf(self, settings, template):
        from app.config import ROOT
        from app.infrastructure.latex.renderer import LatexRenderer
        from app.infrastructure.profile.yaml_profile import YamlProfile

        renderer = LatexRenderer(settings, YamlProfile(settings.profile), ROOT / 'resources' / 'templates')
        source = renderer.render(self.CONTENT, 'en', template)

        produced = LatexCompiler(settings).compile(source)

        assert produced.exists()
        assert produced.stat().st_size > 1000, 'a PDF with nothing in it is not a resume'
