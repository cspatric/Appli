"""What the parts cost, with the model taken out of the picture.

Benchmarking a generation end to end would measure Bedrock's mood, not this
code. What is worth measuring is everything the application is actually
responsible for: the prompt it assembles, the check it runs, the template it
renders and the PDF it compiles. Those are the numbers that change when someone
edits this repository.

They run on demand:

    pytest -m benchmark

Each one carries an assertion as well as a measurement, so a change that makes
something ten times slower fails the suite instead of quietly showing up in a
report nobody opens. The thresholds are deliberately loose -- they catch an
order-of-magnitude regression, not the noise between two runs on a laptop.
"""

from __future__ import annotations

import json

import pytest

from app.application.selection_graph import GraphContentSelector
from app.config import ROOT
from app.domain.fidelity import ProfileFidelityChecker
from app.domain.models import ResumeContent
from app.domain.resume_schema import resume_schema
from app.infrastructure.latex.compiler import LatexCompiler
from app.infrastructure.latex.escaping import escape
from app.infrastructure.latex.renderer import LatexRenderer
from app.infrastructure.llm.parsing import extract_json
from app.infrastructure.profile.yaml_profile import YamlProfile
from tests.conftest import POSTING, SAMPLE_CONTENT
from tests.unit.test_use_cases import StubChain, StubChecker

pytestmark = pytest.mark.benchmark

TEMPLATES = ROOT / 'resources' / 'templates'


@pytest.fixture
def profile(profile_path):
    return YamlProfile(profile_path)


class TestHotPaths:
    """Everything on the request path that is not the model."""

    def test_escaping_a_paragraph(self, benchmark):
        text = 'Built 100% of the pipeline with C_x & Y, spending $5 on #1 ~ {a}. ' * 20

        result = benchmark(escape, text)

        assert r'\%' in result
        assert benchmark.stats['mean'] < 0.005

    def test_parsing_a_fenced_answer(self, benchmark):
        # The tolerant parser is the fallback path, so it runs on the answers
        # that were already awkward. It should not also be slow.
        payload = '```json\n' + json.dumps(SAMPLE_CONTENT.as_dict()) + '\n```'

        assert benchmark(extract_json, payload)
        assert benchmark.stats['mean'] < 0.005

    def test_building_the_prompt(self, benchmark, profile):
        chain = StubChain({'title': 'T', 'summary': 'S', 'skills': [], 'experience': [], 'rationale': 'R'})
        selector = GraphContentSelector(profile, chain, StubChecker())

        benchmark(selector.select, POSTING, 'en')

        # Serialising the whole profile into the prompt on every generation is
        # the design; this is the number that says it stays cheap.
        assert benchmark.stats['mean'] < 0.05

    def test_the_fidelity_check(self, benchmark, profile):
        checker = ProfileFidelityChecker(profile)

        findings = benchmark(checker.check, SAMPLE_CONTENT)

        # It runs on every generation and rebuilds its index each time. That is
        # affordable at this profile size, and this is what would say otherwise.
        assert findings == []
        assert benchmark.stats['mean'] < 0.05

    def test_rendering_the_template(self, benchmark, settings, profile):
        renderer = LatexRenderer(settings, profile, TEMPLATES)

        output = benchmark(renderer.render, SAMPLE_CONTENT, 'en')

        assert output.startswith('\\documentclass')
        assert benchmark.stats['mean'] < 0.05


class TestScaling:
    """How the check behaves as a profile grows."""

    def test_a_resume_at_the_schema_limits(self, benchmark, profile):
        # The largest resume the schema permits: 4 jobs, 4 bullets each, 2
        # projects, 6 skill families.
        big = ResumeContent(
            title='T',
            summary='S' * 500,
            skills=[{'label': 'Backend', 'technologies': 'Python (FastAPI), PHP (Laravel)'}] * 6,
            experience=[{'role': 'Acme | Engineer', 'period': 'Mar 2025 – Present',
                         'bullets': ['Did the thing and the outcome followed.'] * 4}] * 4,
            projects=[{'name': 'Orbit | scheduling', 'period': 'Jun 2025',
                       'link': 'https://github.com/test/orbit', 'bullets': ['Shipped it.'] * 4}] * 2,
            education=[{'course': 'Bachelor’s in Software Engineering',
                        'institution': 'Test University', 'period': 'Jan 2024'}],
            certificates=[{'name': 'Meta Back-End Developer', 'institution': 'Meta', 'period': '2025'}],
        )
        checker = ProfileFidelityChecker(profile)

        assert benchmark(checker.check, big) == []
        assert benchmark.stats['mean'] < 0.1

    def test_the_schema_is_cheap_to_build(self, benchmark):
        # Built fresh on every generation rather than cached, on the grounds that
        # it is trivial. This is that claim, measured.
        assert benchmark(resume_schema)['type'] == 'object'
        assert benchmark.stats['mean'] < 0.005


@pytest.mark.latex
class TestCompilation:
    """The slowest step, and the only one that leaves the process."""

    def test_compiling_a_pdf(self, benchmark, settings, profile):
        renderer = LatexRenderer(settings, profile, TEMPLATES)
        compiler = LatexCompiler(settings)
        latex = renderer.render(SAMPLE_CONTENT, 'en')
        settings.output.mkdir(parents=True, exist_ok=True)

        pdf = benchmark.pedantic(compiler.compile, args=(latex,), rounds=3, iterations=1)

        assert pdf.read_bytes().startswith(b'%PDF')
        # Two pdflatex passes. Well under the request timeout, which is what
        # justifies recompiling an aged-off PDF inside the download request.
        assert benchmark.stats['mean'] < 15
