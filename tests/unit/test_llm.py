"""The provider chain, the tolerant parser and the schema translation."""

from __future__ import annotations

import httpx
import pytest

from app.domain.errors import AllProvidersFailed, ProviderError
from app.domain.models import ModelUsage, ProviderAnswer
from app.domain.resume_schema import TOOL_NAME, resume_schema, to_gemini_dialect
from app.infrastructure.llm.chain import ProviderChain
from app.infrastructure.llm.parsing import extract_json


class FakeProvider:
    def __init__(self, name, *, payload=None, error=None, available=True):
        self._name, self.payload, self.error, self._available = name, payload, error, available
        self.calls = 0

    @property
    def name(self):
        return self._name

    def is_available(self):
        return self._available

    def structure(self, prompt, schema, system=None):
        self.calls += 1

        if self.error is not None:
            raise self.error

        return ProviderAnswer(
            payload=self.payload,
            usage=ModelUsage(provider=self._name, model='stub-model',
                             input_tokens=100, output_tokens=50, latency_ms=5),
        )


class TestTolerantParsing:
    def test_plain_json(self):
        assert extract_json('{"a": 1}') == {'a': 1}

    def test_inside_a_code_fence(self):
        assert extract_json('```json\n{"a": 1}\n```') == {'a': 1}

    def test_after_a_polite_sentence(self):
        assert extract_json('Here is the resume:\n{"a": 1}') == {'a': 1}

    @pytest.mark.parametrize('rubbish', ['', 'no object here', '{"broken":', '[1, 2]'])
    def test_anything_else_is_none(self, rubbish):
        assert extract_json(rubbish) is None


class TestProviderChain:
    def test_the_first_healthy_provider_answers(self):
        first = FakeProvider('first', payload={'ok': 1})
        second = FakeProvider('second', payload={'ok': 2})

        answer = ProviderChain([first, second]).structure('prompt', {})

        assert answer.payload == {'ok': 1}
        assert answer.provider == 'first'
        assert second.calls == 0

    def test_a_stumble_drops_one_link_not_the_request(self):
        broken = FakeProvider('broken', error=ProviderError('quota'))
        healthy = FakeProvider('healthy', payload={'ok': 1})

        assert ProviderChain([broken, healthy]).structure('p', {}).provider == 'healthy'

    def test_an_unconfigured_provider_is_skipped_without_being_called(self):
        absent = FakeProvider('absent', available=False)
        healthy = FakeProvider('healthy', payload={'ok': 1})

        ProviderChain([absent, healthy]).structure('p', {})

        assert absent.calls == 0

    def test_an_empty_answer_counts_as_a_failure(self):
        empty = FakeProvider('empty', payload={})
        healthy = FakeProvider('healthy', payload={'ok': 1})

        assert ProviderChain([empty, healthy]).structure('p', {}).provider == 'healthy'

    def test_when_everyone_fails_the_message_names_every_reason(self):
        response = httpx.Response(503, request=httpx.Request('POST', 'https://example.com'))
        chain = ProviderChain([
            FakeProvider('claude', error=httpx.HTTPStatusError('x', request=response.request,
                                                              response=response)),
            FakeProvider('nova', error=httpx.TimeoutException('slow')),
            FakeProvider('gemini', available=False),
        ])

        with pytest.raises(AllProvidersFailed) as raised:
            chain.structure('p', {})

        message = str(raised.value)
        assert 'claude: HTTP 503' in message
        assert 'nova: timed out' in message
        assert 'gemini: not configured' in message


class TestSchema:
    def test_the_tool_carries_the_resume_as_its_input(self):
        assert TOOL_NAME == 'build_resume'
        assert 'title' in resume_schema()['properties']

    def test_the_page_limits_are_in_the_schema_not_only_in_the_prompt(self):
        schema = resume_schema()

        assert schema['properties']['experience']['maxItems'] == 6
        assert schema['properties']['projects']['maxItems'] == 4

    def test_and_they_are_ceilings_on_the_page_rather_than_a_shortlist(self):
        # They were 4 and 2, which is under what a four year career holds, so
        # the schema itself was deleting jobs and projects before the prompt got
        # a say. A ceiling has to sit above what a real profile carries or it is
        # not a ceiling, it is a filter.
        schema = resume_schema()['properties']

        assert schema['skills']['maxItems'] == 8
        assert schema['certificates']['maxItems'] == 8

    def test_spoken_languages_are_not_the_models_to_choose(self):
        assert 'languages' not in resume_schema()['properties']

    def test_the_reading_of_the_posting_is_not_optional(self):
        # These three are the most expensive fields in the schema -- each needs
        # the whole profile weighed against the whole posting -- and while they
        # were optional that is exactly what a model dropped first. The page
        # then drew a match score with an empty column beside it, so the one
        # question somebody opens that screen to ask went unanswered while the
        # flattering half was shown. An empty `gaps` is still a legal answer.
        required = resume_schema()['required']

        assert 'gaps' in required
        assert 'match_score' in required
        assert 'match_summary' in required

    def test_the_gemini_dialect_stringifies_maxitems(self):
        translated = to_gemini_dialect(resume_schema())

        assert translated['properties']['experience']['maxItems'] == '6'

    def test_the_gemini_dialect_drops_what_it_does_not_know(self):
        assert 'additionalProperties' not in to_gemini_dialect({'additionalProperties': False, 'a': 1})
