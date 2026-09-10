"""The answer that is shaped like a translation and is not one.

The cheapest models in the chain will sometimes hand back the string they were
given -- especially a sentence dense with product names, which reads to them as
a thing to leave alone. The shape is perfect, the schema is satisfied, and the
content is the question. This is the check that catches it, and the reason a
Portuguese interface was showing an English reading.
"""

from __future__ import annotations

import pytest

from app.application.translate import ECHO_LENGTH, Translator, _translated
from app.domain.errors import AllProvidersFailed
from app.infrastructure.llm.chain import ProviderChain

LONG = 'This role involves working with Salesforce Sales Cloud and GTM automation.'
ALSO_LONG = 'Strong communication skills in both spoken and written English.'


class TestSpottingAnEcho:
    def test_the_same_words_back_is_not_a_translation(self):
        assert not _translated({'texts': [LONG]}, [LONG])

    def test_one_long_string_that_changed_is_enough(self):
        # Deliberately weak: a sentence can survive translation nearly intact,
        # and the cost of a false negative is a language the page does not
        # offer at all.
        answer = {'texts': ['Esta função envolve Salesforce.', ALSO_LONG]}

        assert _translated(answer, [LONG, ALSO_LONG])

    def test_short_strings_are_no_evidence_either_way(self):
        # "Senior", "Python", "2024" survive translation honestly.
        short = 'x' * (ECHO_LENGTH - 1)

        assert _translated({'texts': [short, short]}, [short, short])

    def test_an_answer_of_the_wrong_length_is_left_to_the_caller(self):
        # Which is where the message about it lives.
        assert _translated({'texts': [LONG]}, [LONG, ALSO_LONG])


class Echo:
    """A provider that answers in the shape and ignores the instruction."""

    name = 'echo'

    def __init__(self) -> None:
        self.asked = 0

    def is_available(self) -> bool:
        return True

    def structure(self, prompt, schema, system=None):
        from app.domain.models import ProviderAnswer

        self.asked += 1
        # The strings are in the prompt, numbered. Handing them straight back is
        # exactly what the cheap link does.
        lines = prompt.split('STRINGS\n')[-1].splitlines()

        return ProviderAnswer(
            payload={'texts': [line.split('. ', 1)[-1] for line in lines if line.strip()]},
            usage=None,
        )


class Willing:
    """A provider that actually translates, badly but visibly."""

    name = 'willing'

    def is_available(self) -> bool:
        return True

    def structure(self, prompt, schema, system=None):
        from app.domain.models import ProviderAnswer

        lines = prompt.split('STRINGS\n')[-1].splitlines()
        texts = [line.split('. ', 1)[-1] for line in lines if line.strip()]

        return ProviderAnswer(payload={'texts': [f'[pt] {text}' for text in texts]}, usage=None)


class TestTheChainMovesOn:
    def test_an_echo_hands_the_question_to_the_next_model(self):
        echo, willing = Echo(), Willing()

        answer = Translator(ProviderChain([echo, willing])).strings(
            [LONG], into='pt', source='en'
        )

        assert echo.asked == 1
        assert answer == [f'[pt] {LONG}']

    def test_and_when_every_model_echoes_there_is_no_translation(self):
        # None, not the original: a missing translation is a page in the
        # language it was written in, and storing the echo would claim
        # otherwise. See `read_posting._translate`.
        assert Translator(ProviderChain([Echo(), Echo()])).strings(
            [LONG], into='pt', source='en'
        ) is None

    def test_the_payload_comes_back_untouched_rather_than_half_done(self):
        spoken = {'summary': LONG, 'seniority': 'Senior'}

        assert Translator(ProviderChain([Echo()])).payload(
            spoken, into='pt', source='en'
        ) is spoken


class TestTheChainItself:
    def test_a_refused_answer_reads_as_a_failure(self):
        # Every provider answering unacceptably is every provider failing, which
        # is what the caller already knows how to handle.
        with pytest.raises(AllProvidersFailed):
            ProviderChain([Echo()]).structure(
                'STRINGS\n1. anything', {}, accept=lambda payload: False
            )

    def test_and_without_a_check_any_shaped_answer_is_accepted(self):
        answer = ProviderChain([Echo()]).structure('STRINGS\n1. anything', {})

        assert answer.payload['texts'] == ['anything']
