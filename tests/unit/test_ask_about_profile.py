"""The questions asked before a résumé is written.

What this is guarding is not the wording of a question. It is the rule that the
questions never stand between somebody and the thing they pressed the button
for: no model, a model that refuses, a half-written answer — every one of those
has to come out as "nothing to ask" and let the generation happen.
"""

from __future__ import annotations

import pytest

from app.application.ask_about_profile import MAX_QUESTIONS, AskAboutProfile
from app.domain.models import ModelUsage
from app.infrastructure.llm.chain import ChainAnswer

ANSWER = {
    'questions': [
        {'skill': 'BigQuery', 'family': 'Dados', 'question': 'Você já usou BigQuery?'},
        {'skill': 'jQuery', 'family': 'Frontend', 'question': 'Você já usou jQuery?'},
    ],
}


class StubChain:
    """Answers whatever the test put in it, and keeps the prompt it was given."""

    def __init__(self, payload=None, usage=None, failure=None, available=True):
        self.payload = payload if payload is not None else dict(ANSWER)
        self.usage = usage
        self.failure = failure
        self.prompt = ''
        self._available = available

    @property
    def is_available(self) -> bool:
        return self._available

    def structure(self, prompt, schema, system=None):
        self.prompt = prompt

        if self.failure is not None:
            raise self.failure

        return ChainAnswer(payload=self.payload, provider='nova', usage=self.usage)


class StubLedger:
    def __init__(self):
        self.written: list[ModelUsage] = []

    def record(self, usage, *, resume_id=None, owner=None):
        self.written.append(usage)

    def disown(self, owner):
        return 0


@pytest.fixture()
def profile(settings):
    from app.infrastructure.profile.yaml_profile import YamlProfile

    return YamlProfile(settings.profile)


class TestWhatItAsks:
    def test_it_returns_the_questions_the_model_wrote(self, profile):
        asked = AskAboutProfile(StubChain(), profile)('x' * 60)

        assert [one['skill'] for one in asked] == ['BigQuery', 'jQuery']
        assert asked[0]['question'] == 'Você já usou BigQuery?'
        assert asked[0]['family'] == 'Dados'

    def test_the_prompt_carries_the_posting_and_what_is_already_written_down(self, profile):
        chain = StubChain()

        AskAboutProfile(chain, profile)('Kafka and Terraform, ' * 4)

        assert 'Kafka and Terraform' in chain.prompt
        # The digest, so the model can tell what is genuinely missing. Without
        # it every posting produces the same five questions.
        assert 'WHAT THEY HAVE WRITTEN' in chain.prompt

    def test_a_question_with_nothing_behind_it_is_not_asked(self, profile):
        # A yes has to be able to go somewhere: a question with no skill on it
        # cannot be written into a profile, so it is not worth anybody's time.
        chain = StubChain({'questions': [
            {'question': 'Você já usou alguma coisa?'},
            {'skill': 'Kafka'},
            {'skill': 'Terraform', 'question': 'Você já usou Terraform?'},
        ]})

        asked = AskAboutProfile(chain, profile)('x' * 60)

        assert [one['skill'] for one in asked] == ['Terraform']

    def test_and_no_more_than_the_few_anybody_will_answer(self, profile):
        many = [
            {'skill': f'Thing {index}', 'question': f'Você já usou Thing {index}?'}
            for index in range(20)
        ]

        asked = AskAboutProfile(StubChain({'questions': many}), profile)('x' * 60)

        assert len(asked) == MAX_QUESTIONS

    def test_the_cut_to_five_happens_after_the_profile_is_compared(self, profile):
        # The order matters and the bug it prevents is real: cut first and the
        # five the model happened to name first are the only ones anybody can be
        # asked about, however many of them the profile already answers. A
        # posting that wanted Bootstrap produced five questions with Bootstrap
        # not among them.
        chain = StubChain({'questions': [
            # The fixture profile has all five of these.
            {'skill': 'Python (FastAPI)', 'question': 'Python?'},
            {'skill': 'PHP (Laravel)', 'question': 'Laravel?'},
            {'skill': 'PostgreSQL (and pgvector)', 'question': 'Postgres?'},
            {'skill': 'Redis', 'question': 'Redis?'},
            {'skill': 'Python', 'question': 'Python de novo?'},
            # And this one it does not.
            {'skill': 'Bootstrap', 'question': 'Você já usou Bootstrap?'},
        ]})

        asked = AskAboutProfile(chain, profile)('x' * 60)

        assert [one['skill'] for one in asked] == ['Bootstrap']

    def test_the_call_is_billed_as_its_own_kind_of_work(self, profile):
        # So the bill can answer what asking costs against the generations it
        # improved, rather than hiding inside the reading's line.
        ledger = StubLedger()
        usage = ModelUsage(provider='bedrock', model='nova-lite', input_tokens=800)

        AskAboutProfile(StubChain(usage=usage), profile, ledger)('x' * 60, owner='someone')

        assert [one.purpose for one in ledger.written] == ['questions']


class TestWhatIsNotWorthAsking:
    """Two ways a question wastes somebody's time, both seen on one screen.

    The model asked whether the candidate had worked with React, which their
    profile lists, and it asked about Node.js twice in the same batch. The
    prompt forbids the first and implies the second; neither held.

    The second one matters more than it looks: the answers are written into the
    profile, so a quiz that asks about what the profile already says is a loop
    that never closes -- say yes, it is saved, and the next generation asks
    again as though nothing had happened.
    """

    def test_it_does_not_ask_about_what_the_profile_already_lists(self, profile):
        # The fixture profile has "Python (FastAPI)" and "Redis" in its
        # families, and PostgreSQL tagged on a project.
        chain = StubChain({'questions': [
            {'skill': 'Redis', 'question': 'Você já usou Redis?'},
            {'skill': 'PostgreSQL', 'question': 'Você já usou PostgreSQL?'},
            {'skill': 'BigQuery', 'question': 'Você já usou BigQuery?'},
        ]})

        asked = AskAboutProfile(chain, profile)('x' * 60)

        assert [one['skill'] for one in asked] == ['BigQuery']

    def test_nor_the_same_thing_twice_in_one_batch(self, profile):
        chain = StubChain({'questions': [
            {'skill': 'Node.js', 'question': 'Você já trabalhou com Node.js?'},
            {'skill': 'Kafka', 'question': 'Você já usou Kafka?'},
            {'skill': 'Node.js', 'question': 'Você tem experiência com Node.js?'},
        ]})

        asked = AskAboutProfile(chain, profile)('x' * 60)

        assert [one['skill'] for one in asked] == ['Node.js', 'Kafka']

    def test_and_answers_nothing_when_the_profile_covers_the_lot(self, profile):
        chain = StubChain({'questions': [
            {'skill': 'Redis', 'question': 'Você já usou Redis?'},
        ]})

        assert AskAboutProfile(chain, profile)('x' * 60) == []


class TestWhenItCannotAsk:
    """Every one of these ends with the résumé being written."""

    def test_no_model_configured_asks_nothing(self, profile):
        assert AskAboutProfile(StubChain(available=False), profile)('x' * 60) == []

    def test_a_model_that_refuses_asks_nothing(self, profile):
        # Fail open, unlike the posting reading. That one exists to put numbers
        # on a screen; this one is an improvement on the way to a résumé, and an
        # improvement that can block one is a bug.
        chain = StubChain(failure=RuntimeError('no provider answered'))

        assert AskAboutProfile(chain, profile)('x' * 60) == []

    def test_an_answer_of_the_wrong_shape_asks_nothing(self, profile):
        assert AskAboutProfile(StubChain({'questions': 'lots'}), profile)('x' * 60) == []
        assert AskAboutProfile(StubChain({}), profile)('x' * 60) == []
