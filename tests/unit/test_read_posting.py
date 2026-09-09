"""Reading a posting: what the cheap model is asked, and what is kept of its answer.

The model is a stub here. What is being tested is everything around it — the
digest it is given, the coercion of what it hands back, and the refusal to
invent a reading when nothing answered.
"""

from __future__ import annotations

import pytest

from app.application.read_posting import POSTING_CHARACTERS, PostingUnreadable, ReadPosting
from app.domain.models import JobInsight, ModelUsage
from app.infrastructure.llm.chain import ChainAnswer


def reading(**overrides) -> dict:
    """One language's half of an answer."""
    prose = {
        'summary': 'Python services on AWS.',
        'seniority': 'senior',
        'arrangement': 'remote',
        'match_summary': 'The Python and Postgres work lines up.',
        'strengths': ['FastAPI', 'PostgreSQL'],
        'gaps': [
            {'skill': 'Kubernetes', 'why': 'Você já usa Docker; o passo seguinte é orquestrar.'},
        ],
    }
    prose.update(overrides)

    return prose


def answer(**overrides) -> dict:
    """A full answer: one reading, in the language that was asked for.

    The other two languages are not in here. They are made by a second, cheaper
    call — see `translate.py` — which is why this file has a `StubTranslator`
    and not three sets of prose.
    """
    payload = {
        'title': 'Backend Engineer',
        'company': 'Acme',
        'pay_low': 12000,
        'pay_high': 16000,
        'pay_currency': 'brl',
        'pay_period': 'MONTH',
        'pay_is_stated': True,
        'match_score': 8,
        **reading(),
    }
    payload.update(overrides)

    return payload


#: The default answer, kept as a name because most tests do not vary it.
ANSWER = answer()


class StubChain:
    """A chain that answers whatever the test put in it, and records the prompt."""

    def __init__(self, payload=None, usage=None, failure=None, available=True):
        self.payload = payload if payload is not None else dict(ANSWER)
        self.usage = usage
        self.failure = failure
        self.prompt = ''
        self.schema = None
        self._available = available

    @property
    def is_available(self) -> bool:
        return self._available

    def structure(self, prompt, schema, system=None):
        self.prompt = prompt
        self.schema = schema

        if self.failure is not None:
            raise self.failure

        return ChainAnswer(payload=self.payload, provider='nova', usage=self.usage)


class StubStore:
    """Keeps what it was handed and gives it an id, like the database would."""

    def __init__(self):
        self.recorded: list[JobInsight] = []

    def record(self, insight):
        from dataclasses import replace

        stored = replace(insight, id=len(self.recorded) + 1, created_at='2026-09-08T10:00:00+00:00')
        self.recorded.append(stored)

        return stored

    def find(self, insight_id, *, owner=None):
        return next((one for one in self.recorded if one.id == insight_id), None)

    def forget(self, owner):
        return 0


class StubLedger:
    def __init__(self):
        self.written: list[ModelUsage] = []

    def record(self, usage, *, resume_id=None, owner=None):
        self.written.append(usage)

    def disown(self, owner):
        return 0


@pytest.fixture
def profile(settings):
    from app.infrastructure.profile.yaml_profile import YamlProfile

    return YamlProfile(settings.profile)


class TestWhatItKeeps:
    def test_it_stores_the_reading_and_returns_it_with_an_id(self, profile):
        store = StubStore()

        insight = ReadPosting(StubChain(), profile, store)('x' * 60, owner='someone')

        assert insight.id == 1
        assert store.recorded[0].title == 'Backend Engineer'
        assert insight.provider == 'nova'
        assert insight.owner == 'someone'

    def test_pay_is_normalised_and_the_currency_uppercased(self, profile):
        insight = ReadPosting(StubChain(), profile, StubStore())('x' * 60)

        assert (insight.pay_low, insight.pay_high) == (12000.0, 16000.0)
        assert insight.pay_currency == 'BRL'
        assert insight.pay_period == 'month'
        assert insight.pay_is_stated is True
        assert insight.has_pay is True

    def test_it_does_not_score_the_candidate(self):
        """The five tests that used to live here scored, trimmed and reasoned.

        A match out of ten, the strengths list, the gaps list and the reason
        attached to each gap: all of it compared the candidate against the
        posting, all of it needed the profile in the prompt, and all of it came
        back from a call that fires while somebody is still pasting an advert,
        on the cheapest chain, for free.

        It moved onto the generation — the call a credit pays for — where the
        same clamping and trimming is tested against ``ResumeContent``. What is
        asserted here is that it did not stay behind: a field the model is no
        longer asked for, arriving anyway, must not become part of a reading.
        """
        from dataclasses import fields

        from app.domain.models import JobInsight

        carried = {field.name for field in fields(JobInsight)}

        assert not carried & {'match_score', 'match_summary', 'strengths', 'gaps'}

    def test_and_ignores_one_that_answers_with_a_score_anyway(self, profile):
        # A model reading a stale prompt, or one being helpful. The reading is
        # built from named fields, so an extra key is dropped rather than kept.
        loud = {**ANSWER, 'match_score': 9, 'strengths': ['FastAPI'], 'gaps': ['Kafka']}

        insight = ReadPosting(StubChain(loud), profile, StubStore())('x' * 60)

        assert not hasattr(insight, 'match_score')
        assert insight.title == ANSWER['title']


class TestWhatItAsks:
    def test_the_prompt_carries_the_posting_and_not_the_person(self, profile):
        """It used to paste a digest of the candidate under CANDIDATE PROFILE.

        That was there so the match score meant something. The score is not
        asked for here any more, so the digest is not either — and a model
        cannot leak what it was never sent. One fewer place somebody's name,
        employers and skills travel to.
        """
        chain = StubChain()

        ReadPosting(chain, profile, StubStore())('Backend Engineer at Acme. ' + 'x' * 60)

        assert 'Backend Engineer at Acme' in chain.prompt, 'the posting itself'
        assert 'CANDIDATE PROFILE' not in chain.prompt
        assert 'Software Engineer' not in chain.prompt, 'the header title'
        assert 'Python (FastAPI)' not in chain.prompt, 'the skill families'
        assert 'Back-End Engineer' not in chain.prompt, 'what was actually done'

    def test_a_very_long_posting_is_cut_before_it_is_paid_for(self, profile):
        chain = StubChain()

        ReadPosting(chain, profile, StubStore())('y' * (POSTING_CHARACTERS * 3))

        # Between the fences, which is where the posting now lives: it is data
        # handed to a model, so it is delimited and named as such.
        sent = chain.prompt.split('--- BEGIN JOB POSTING ---\n', 1)[1]
        sent = sent.split('\n--- END JOB POSTING ---', 1)[0]

        assert len(sent) == POSTING_CHARACTERS

    def test_it_asks_for_the_one_language_it_was_given(self, profile):
        # It used to ask for all three in this prompt. Two things went wrong:
        # the prose drifted between the versions, and a language that came back
        # short could not be asked for again without buying the other two a
        # second time on the chain that costs the most.
        chain = StubChain()

        ReadPosting(chain, profile, StubStore())('x' * 60, language='pt')

        assert 'Brazilian Portuguese' in chain.prompt
        assert 'Spanish' not in chain.prompt
        assert 'English' not in chain.prompt

    def test_the_whole_posting_is_kept_even_though_only_part_was_read(self, profile):
        # What was pasted is what the generation will use; the cap is on the
        # reading, not on the record.
        posting = 'z' * (POSTING_CHARACTERS + 500)

        insight = ReadPosting(StubChain(), profile, StubStore())(posting)

        assert len(insight.job_posting) == len(posting)


class TestWhenNothingAnswers:
    def test_it_refuses_rather_than_inventing_a_reading(self, profile):
        # The gate fails open because its job is to let work through. This one's
        # job is to put numbers on screen, and a made-up number is worse than an
        # empty panel.
        chain = StubChain(failure=RuntimeError('every provider is down'))

        with pytest.raises(PostingUnreadable):
            ReadPosting(chain, profile, StubStore())('x' * 60)

    def test_nothing_is_stored_when_nothing_was_read(self, profile):
        store = StubStore()

        with pytest.raises(PostingUnreadable):
            ReadPosting(StubChain(failure=RuntimeError('down')), profile, store)('x' * 60)

        assert store.recorded == []

    def test_it_reports_whether_a_small_model_exists_at_all(self, profile):
        assert ReadPosting(StubChain(), profile, StubStore()).is_available is True
        assert ReadPosting(StubChain(available=False), profile, StubStore()).is_available is False


class StubTranslator:
    """Says the same thing again, visibly, without a model.

    It prefixes rather than translating, so a test can tell a translated string
    from the original at a glance — and so a failed translation is obvious.
    """

    def __init__(self, *, available=True, fails=()):
        self.is_available = available
        self._fails = set(fails)
        self.calls: list[tuple[str, str]] = []

    def payload(self, payload, *, into, source, owner=None):
        self.calls.append((source, into))

        if into in self._fails:
            # What the real one does when the model could not be trusted: hands
            # back exactly what it was given.
            return payload

        return {
            key: (
                f'[{into}] {value}'
                if isinstance(value, str)
                else [f'[{into}] {item}' if isinstance(item, str) else item for item in value]
                if isinstance(value, list)
                else value
            )
            for key, value in payload.items()
        }


class TestTheOtherTwoLanguages:
    """One reading is written; the other two are said again, by a cheaper call."""

    def test_the_reading_is_written_in_the_language_asked_for(self, profile):
        insight = ReadPosting(StubChain(), profile, StubStore())('x' * 60, language='pt')

        assert insight.language == 'pt'
        assert insight.readings['pt']['summary'] == insight.summary

    def test_and_the_other_two_come_from_the_translator(self, profile):
        translator = StubTranslator()

        insight = ReadPosting(StubChain(), profile, StubStore(), None, translator)(
            'x' * 60, language='pt'
        )

        assert sorted(insight.readings) == ['en', 'es', 'pt']
        assert insight.readings['en']['summary'].startswith('[en] ')
        assert insight.readings['es']['summary'].startswith('[es] ')
        # The original is never handed to the translator as a target.
        assert sorted(translator.calls) == [('pt', 'en'), ('pt', 'es')]

    def test_a_translation_that_could_not_be_bought_is_simply_missing(self, profile):
        # A reading exists the moment the good answer is in. The panel falls
        # back to it, and storing the untranslated text under another language
        # would show the wrong language under the right heading.
        translator = StubTranslator(fails={'es'})

        insight = ReadPosting(StubChain(), profile, StubStore(), None, translator)(
            'x' * 60, language='pt'
        )

        assert sorted(insight.readings) == ['en', 'pt']

    def test_with_no_translator_the_reading_stands_on_its_own(self, profile):
        insight = ReadPosting(StubChain(), profile, StubStore())('x' * 60, language='en')

        assert sorted(insight.readings) == ['en']

    def test_and_none_is_asked_for_when_nothing_can_translate(self, profile):
        translator = StubTranslator(available=False)

        ReadPosting(StubChain(), profile, StubStore(), None, translator)('x' * 60)

        assert translator.calls == []


class TestPickingALanguageBack:
    """`reading_in`, which is what the panel calls on every render."""

    def test_returns_the_language_asked_for(self):
        insight = JobInsight(
            id=1, public_id='', owner=None, link='', job_posting='x', title='T', company='',
            summary='pt words', seniority='', arrangement='', pay_low=0, pay_high=0,
            pay_currency='', pay_period='', pay_is_stated=False,
            readings={'en': {'summary': 'en words'}},
        )

        assert insight.reading_in('en')['summary'] == 'en words'

    def test_and_falls_back_to_the_flat_fields_for_a_reading_from_before_this(self):
        # An empty `readings` is exactly what every row written before the
        # column existed has. Blank fields would be worse than the language it
        # was originally written in.
        insight = JobInsight(
            id=1, public_id='', owner=None, link='', job_posting='x', title='T', company='',
            summary='written in one language', seniority='sênior', arrangement='remoto',
            pay_low=0, pay_high=0, pay_currency='', pay_period='', pay_is_stated=False,
        )

        found = insight.reading_in('es')

        assert found['summary'] == 'written in one language'
        assert found['seniority'] == 'sênior'
