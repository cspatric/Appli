"""Saying the same thing again: the flatten, the check, and the refusal.

The model is a stub. What is under test is everything that makes a translation
safe to store — that the structure comes back intact, that data fields are left
alone, and that an answer which does not line up replaces nothing.
"""

from __future__ import annotations

from app.application.translate import MAX_STRINGS, Translator
from app.domain.errors import AllProvidersFailed
from app.domain.models import ModelUsage
from app.infrastructure.llm.chain import ChainAnswer

RESUME = {
    'title': 'Backend Engineer',
    'summary': 'Built services in Python.',
    'skills': [{'label': 'Backend', 'technologies': 'Python (FastAPI), Go'}],
    'experience': [
        {
            'role': 'Acme | Engineer',
            'period': 'Mar 2025 – Present',
            'bullets': ['Cut response times by half.'],
        },
    ],
    'projects': [{'name': 'Orbit', 'period': 'Jun 2025', 'link': 'https://example.dev',
                  'bullets': ['Multi-tenant scheduling.']}],
    'rationale': 'Prioritised the Python work.',
}


class StubChain:
    """Answers with whatever the test decided, and records what it was asked."""

    def __init__(self, answer=None, usage=None, failure=None, available=True):
        self.answer = answer
        self.usage = usage
        self.failure = failure
        self.prompt = ''
        self._available = available

    @property
    def is_available(self) -> bool:
        return self._available

    def structure(self, prompt, schema, system=None, avoid='', accept=None):
        # `accept` is honoured rather than ignored: the real chain hands a
        # refused answer to the next provider, and a double that swallows the
        # callback is a double that cannot fail the way the thing it stands in
        # for fails.
        self.prompt = prompt

        if self.failure is not None:
            raise self.failure

        # By default it shouts: an uppercase string is visibly "translated"
        # without pretending to be another language.
        texts = self.answer
        if texts is None:
            texts = [line.upper() for line in _strings(prompt)]

        payload = {'texts': texts}

        if accept is not None and not accept(payload):
            raise AllProvidersFailed('no model answered')

        return ChainAnswer(payload=payload, provider='nova', usage=self.usage)


def _strings(prompt: str) -> list[str]:
    """The numbered strings back out of the prompt, the way a model would read them."""
    body = prompt.split('STRINGS\n', 1)[1]

    return [line.split('. ', 1)[1] for line in body.split('\n') if '. ' in line]


class StubLedger:
    def __init__(self):
        self.written: list[ModelUsage] = []

    def record(self, usage, *, resume_id=None, owner=None):
        self.written.append(usage)

    def disown(self, owner):
        return 0


class TestWhatComesBack:
    def test_the_structure_survives_the_round_trip(self):
        translated = Translator(StubChain()).payload(RESUME, into='pt', source='en')

        assert sorted(translated) == sorted(RESUME)
        assert translated['experience'][0]['bullets'] == ['CUT RESPONSE TIMES BY HALF.']
        assert len(translated['projects']) == 1

    def test_prose_is_translated_and_data_is_not(self):
        # A period that comes back "translated" is a resume lying about its own
        # formatting, and a technology name is not prose in any language.
        translated = Translator(StubChain()).payload(RESUME, into='pt', source='en')

        assert translated['summary'] == 'BUILT SERVICES IN PYTHON.'
        # The en dash comes out on the way back, like every other one: a
        # period is a range, so it keeps a hyphen rather than becoming a comma.
        assert translated['experience'][0]['period'] == 'Mar 2025 - Present'
        assert translated['projects'][0]['link'] == 'https://example.dev'
        assert translated['skills'][0]['technologies'] == 'Python (FastAPI), Go'

    def test_asking_for_the_language_it_is_already_in_changes_nothing(self):
        chain = StubChain()

        assert Translator(chain).payload(RESUME, into='en', source='en') is RESUME
        assert chain.prompt == '', 'and nothing was paid for'

    def test_a_payload_with_no_prose_is_left_alone(self):
        chain = StubChain()
        data = {'period': 'Mar 2025', 'link': 'https://example.dev'}

        assert Translator(chain).payload(data, into='pt', source='en') is data
        assert chain.prompt == ''


class TestWhenItCannotBeTrusted:
    def test_a_count_that_does_not_match_replaces_nothing(self):
        # Half a payload in one language and half in the other is worse than the
        # whole of it in the language it was written in.
        chain = StubChain(answer=['SÓ UMA'])

        assert Translator(chain).payload(RESUME, into='pt', source='en') is RESUME

    def test_a_provider_that_fails_is_swallowed(self):
        # The document exists in the language it was written in. A missing
        # translation is a page in the wrong language; an exception here would
        # be a generation that failed because a nicety did.
        chain = StubChain(failure=RuntimeError('every provider is down'))

        assert Translator(chain).payload(RESUME, into='pt', source='en') is RESUME

    def test_too_many_strings_are_refused_before_they_are_paid_for(self):
        chain = StubChain()
        huge = {f'line{index}': f'a sentence number {index}' for index in range(MAX_STRINGS + 1)}

        assert Translator(chain).payload(huge, into='pt', source='en') is huge
        assert chain.prompt == ''

    def test_it_reports_whether_anything_can_translate_at_all(self):
        assert Translator(StubChain()).is_available is True
        assert Translator(StubChain(available=False)).is_available is False


class TestWhatItAsks:
    def test_the_prompt_names_both_languages_and_numbers_the_strings(self):
        chain = StubChain()

        Translator(chain).payload({'summary': 'One line.'}, into='es', source='pt')

        assert 'Brazilian Portuguese into Spanish' in chain.prompt
        assert '1. One line.' in chain.prompt

    def test_and_asks_for_proper_nouns_to_be_left_alone(self):
        chain = StubChain()

        Translator(chain).payload({'summary': 'One line.'}, into='en', source='pt')

        assert 'proper nouns' in chain.prompt
        assert 'exactly as they are' in chain.prompt

    def test_the_call_is_billed_as_translation(self):
        # So the dashboard can show what saying everything three times costs
        # against what writing it once costs.
        ledger = StubLedger()
        usage = ModelUsage(provider='nova', model='nova-lite', input_tokens=400)

        Translator(StubChain(usage=usage), ledger).payload(
            RESUME, into='pt', source='en', owner='someone'
        )

        assert [one.purpose for one in ledger.written] == ['translation']
