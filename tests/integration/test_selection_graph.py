"""The selection graph: retrieve, select, verify, and the cycle between them.

The cycle is what the graph exists for, so most of this file is about it. A
fidelity check used to be a note on the finished resume; it is now an edge, and
what these tests pin down is when that edge is taken, when it is not, and that
it cannot be taken forever.

No model and no embedding endpoint is called. The chain is a stub that can be
told to answer differently the second time, which is the only way to test a
retry: a stub that always answers the same thing cannot tell a loop that ran
twice from one that ran once.
"""

from __future__ import annotations

import pytest

from app.application.retrieval import Retrieval
from app.application.selection_graph import GraphContentSelector
from app.domain.models import EmbeddingResult, FidelityFinding, ModelUsage
from app.infrastructure.llm.chain import ChainAnswer
from app.infrastructure.profile.yaml_profile import YamlProfile
from app.infrastructure.vectors.memory_store import InMemoryVectorStore


def payload(summary='A summary.', **overrides):
    base = {'title': 'T', 'summary': summary, 'skills': [], 'experience': [], 'rationale': 'R'}
    base.update(overrides)

    return base


class ScriptedChain:
    """Answers from a list, one call at a time, and remembers every prompt."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[str] = []
        # Kept as well as the prompts: the shape the model is held to travels in
        # the schema, and a test that only reads the prose cannot see it.
        self.schemas: list[dict] = []

    def structure(self, prompt, schema, system=None, avoid=''):
        self.prompts.append(prompt)
        self.schemas.append(schema)
        answer = self.answers[min(len(self.prompts) - 1, len(self.answers) - 1)]

        return ChainAnswer(payload=answer, provider='stub')

    @property
    def calls(self) -> int:
        return len(self.prompts)


class ScriptedChecker:
    """Findings from a list, one check at a time."""

    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.checks = 0

    def check(self, content, owner=None):
        self.owner = owner
        found = self.rounds[min(self.checks, len(self.rounds) - 1)]
        self.checks += 1

        return list(found)


class CountingEmbedder:
    """Vectors from the text's own letters, so similarity is deterministic.

    It returns a real ``EmbeddingResult`` rather than a bare list, and that
    matters more than it looks: ``Retrieval`` swallows its own failures on
    purpose, so a stub of the wrong shape does not fail a test -- it makes
    retrieval quietly stop happening while every assertion still passes. This
    stub having the right shape is what keeps these tests testing anything.
    """

    dimensions = 26

    def __init__(self):
        self.calls = 0

    def is_available(self):
        return True

    def embed(self, texts, *, kind='document'):
        self.calls += 1

        return EmbeddingResult(
            vectors=[
                [float(text.lower().count(chr(ord('a') + index))) for index in range(26)]
                for text in texts
            ],
            usage=[ModelUsage(provider='stub', model='stub-embed', input_tokens=10,
                              purpose='embedding')],
        )


class RecordingLedger:
    """Keeps what was booked, so a test can assert on the attribution."""

    def __init__(self):
        self.rows = []

    def record(self, usage, *, resume_id=None, owner=None):
        self.rows.append((usage.purpose, usage.provider, resume_id, owner))


class UnconfiguredEmbedder:
    """An embedder with no key: what a deployment without Bedrock has."""

    dimensions = 26

    def is_available(self):
        return False

    def embed(self, texts, *, kind='document'):
        raise AssertionError('an unavailable embedder must never be called')


class BrokenEmbedder:
    dimensions = 26

    def is_available(self):
        return True

    def embed(self, texts, *, kind='document'):
        raise RuntimeError('the embedding endpoint is having a bad minute')


INVENTED = FidelityFinding(field='experience[0].organization', value='RDS', reason='not in the profile')


@pytest.fixture
def profile(profile_path):
    return YamlProfile(profile_path)


class TestTheHappyPath:
    def test_one_clean_answer_calls_the_model_once(self, profile):
        chain = ScriptedChain(payload())
        selector = GraphContentSelector(profile, chain, ScriptedChecker([]))

        content = selector.select('Senior Python Engineer', 'en')

        assert chain.calls == 1
        assert content.summary == 'A summary.'
        assert content.provider == 'stub'
        assert content.findings == []

    def test_the_prompt_still_carries_the_material_and_the_posting(self, profile):
        chain = ScriptedChain(payload())
        GraphContentSelector(profile, chain, ScriptedChecker([])).select('FIND THIS POSTING', 'en')

        assert 'FIND THIS POSTING' in chain.prompts[0]
        assert 'MATERIAL' in chain.prompts[0]

    def test_the_shape_travels_as_a_schema_rather_than_as_prose(self, profile):
        """A ceiling a model can ignore is a request; one in the schema is not."""
        chain = ScriptedChain(payload())

        GraphContentSelector(profile, chain, ScriptedChecker([])).select('posting', 'en')

        assert chain.schemas[0]['properties']['experience']['maxItems'] == 4

    def test_the_requested_language_is_named_in_the_prompt(self, profile):
        chain = ScriptedChain(payload())

        GraphContentSelector(profile, chain, ScriptedChecker([])).select('posting', 'pt')

        assert 'Write everything in Portuguese' in chain.prompts[0]

    def test_the_note_from_the_person_applying_reaches_the_model(self, profile):
        chain = ScriptedChain(payload())

        GraphContentSelector(profile, chain, ScriptedChecker([])).select(
            'posting', 'en', 'Lean on RAG.'
        )

        assert 'Lean on RAG.' in chain.prompts[0]

    def test_the_findings_and_the_provider_travel_with_the_content(self, profile):
        """Who wrote it and what it got wrong are part of the answer, not a
        side channel: the page shows both."""
        finding = FidelityFinding(field='skills[0]', value='Kubernetes', reason='invented')
        content = GraphContentSelector(
            profile, ScriptedChain(payload()), ScriptedChecker([finding], [finding])
        ).select('posting', 'en')

        assert content.findings == [finding]
        assert content.provider == 'stub'

    def test_an_answer_with_no_summary_is_refused(self, profile):
        from app.domain.errors import MalformedContent

        selector = GraphContentSelector(profile, ScriptedChain(payload(summary='')), ScriptedChecker([]))

        with pytest.raises(MalformedContent):
            selector.select('posting', 'en')


class TestTheRetryCycle:
    def test_an_invention_sends_it_back_to_the_model(self, profile):
        chain = ScriptedChain(payload(summary='First, invented.'), payload(summary='Second, clean.'))
        checker = ScriptedChecker([INVENTED], [], [])

        content = GraphContentSelector(profile, chain, checker).select('posting', 'en')

        assert chain.calls == 2
        assert content.summary == 'Second, clean.'

    def test_the_second_prompt_quotes_what_was_invented(self, profile):
        # Repeating "do not invent things" would not be a correction: the first
        # prompt already said it and the model already disregarded it.
        chain = ScriptedChain(payload(), payload())
        checker = ScriptedChecker([INVENTED], [], [])

        GraphContentSelector(profile, chain, checker).select('posting', 'en')

        second = chain.prompts[1]
        assert 'REJECTED' in second
        assert 'RDS' in second
        assert 'experience[0].organization' in second

    def test_the_first_prompt_does_not(self, profile):
        chain = ScriptedChain(payload())
        GraphContentSelector(profile, chain, ScriptedChecker([])).select('posting', 'en')

        assert 'REJECTED' not in chain.prompts[0]

    def test_a_model_that_keeps_inventing_is_not_asked_forever(self, profile):
        # The credit is already spent. A third attempt buys a third bill for an
        # answer the first two say it is not going to give.
        chain = ScriptedChain(payload())
        checker = ScriptedChecker([INVENTED])

        content = GraphContentSelector(profile, chain, checker).select('posting', 'en')

        assert chain.calls == 2
        assert [one.value for one in content.findings] == ['RDS']

    def test_the_findings_that_survive_are_recorded_on_the_resume(self, profile):
        # What the graph could not fix still has to reach the page, which is
        # what it did before the cycle existed.
        chain = ScriptedChain(payload())
        content = GraphContentSelector(profile, chain, ScriptedChecker([INVENTED])).select('p', 'en')

        assert len(content.findings) == 1

    def test_the_attempt_ceiling_is_configurable(self, profile):
        chain = ScriptedChain(payload())
        selector = GraphContentSelector(
            profile, chain, ScriptedChecker([INVENTED]), max_attempts=3
        )
        selector.select('posting', 'en')

        assert chain.calls == 3


class TestRetrievalInTheGraph:
    def build(self, profile, embedder, chain):
        retrieval = Retrieval(profile, embedder, InMemoryVectorStore(), top_k=8)
        retrieval.index_profile()

        return GraphContentSelector(profile, chain, ScriptedChecker([]), retrieval=retrieval)

    def test_the_posting_is_embedded_once_even_across_a_retry(self, profile):
        # Retrieval runs before the loop: the material does not change between
        # attempts, so a second embedding would buy the same vector twice.
        embedder = CountingEmbedder()
        retrieval = Retrieval(profile, embedder, InMemoryVectorStore(), top_k=8)
        retrieval.index_profile()
        indexing_calls = embedder.calls

        selector = GraphContentSelector(
            profile, ScriptedChain(payload()), ScriptedChecker([INVENTED]), retrieval=retrieval
        )
        selector.select('posting', 'en')

        assert embedder.calls == indexing_calls + 1

    def test_the_material_still_reaches_the_prompt(self, profile):
        chain = ScriptedChain(payload())
        self.build(profile, CountingEmbedder(), chain).select('Python Flask Celery', 'en')

        assert 'MATERIAL' in chain.prompts[0]
        assert 'experience' in chain.prompts[0]

    def test_retrieval_actually_ran(self, profile):
        # The assertion the other tests here were missing. `Retrieval` swallows
        # its failures, so every test above passes just as well with retrieval
        # silently broken -- which is what a stub of the wrong shape produced.
        # This one fails if nothing was retrieved.
        embedder = CountingEmbedder()
        retrieval = Retrieval(profile, embedder, InMemoryVectorStore(), top_k=8)
        retrieval.index_profile()

        assert retrieval.is_enabled
        assert retrieval.matches('Python Flask Celery'), 'nothing came back from the store'

    def test_a_query_is_booked_against_the_generation_that_asked_for_it(self, profile):
        # The embedder knows the tokens and only the caller knows the account,
        # so the caller does the booking. Recorded inside the embedder, every
        # retrieval landed with no owner and the per-account bill missed it.
        ledger = RecordingLedger()
        retrieval = Retrieval(profile, CountingEmbedder(), InMemoryVectorStore(),
                              usage=ledger, top_k=8)
        retrieval.index_profile()
        retrieval.matches('posting', owner='me', resume_id=7)

        indexing = [row for row in ledger.rows if row[2] is None]
        query = [row for row in ledger.rows if row[2] == 7]

        assert indexing, 'indexing the profile was not booked'
        assert query == [('embedding', 'stub', 7, 'me')]

    def test_an_embedder_having_a_bad_minute_does_not_fail_the_generation(self, profile):
        # Retrieval is an optimisation. Without it the prompt gets the whole
        # profile, which is a correct resume at a higher token count.
        chain = ScriptedChain(payload())
        content = self.build(profile, BrokenEmbedder(), chain).select('posting', 'en')

        assert content.summary == 'A summary.'
        assert chain.calls == 1

    def test_and_the_whole_profile_is_what_it_falls_back_to(self, profile):
        chain = ScriptedChain(payload())
        self.build(profile, BrokenEmbedder(), chain).select('posting', 'en')

        # Every experience the profile has is in the prompt, not a subset.
        for entry in profile.material('en').as_dict()['experience']:
            assert entry['title'] in chain.prompts[0]


class TestWithoutRetrieval:
    def test_the_graph_runs_with_no_retrieval_at_all(self, profile):
        # What a deployment with no PINECONE_API_KEY and no Bedrock key gets.
        chain = ScriptedChain(payload())
        content = GraphContentSelector(profile, chain, ScriptedChecker([])).select('posting', 'en')

        assert content.summary == 'A summary.'
        assert 'MATERIAL' in chain.prompts[0]


class TestRetrievalDegradation:
    def test_it_reports_itself_off_when_the_embedder_has_no_key(self, profile):
        retrieval = Retrieval(profile, UnconfiguredEmbedder(), InMemoryVectorStore())

        assert retrieval.is_enabled is False
        assert retrieval.index_profile() == 0
        assert retrieval.matches('posting') == []

    def test_material_passes_through_untouched_when_it_is_off(self, profile):
        material = profile.material('en').as_dict()
        retrieval = Retrieval(profile, UnconfiguredEmbedder(), InMemoryVectorStore())

        ranked, matches = retrieval.relevant(material, 'p')

        assert ranked is material
        assert matches == []

    def test_indexing_a_posting_is_a_no_op_when_it_is_off(self, profile):
        retrieval = Retrieval(profile, UnconfiguredEmbedder(), InMemoryVectorStore())

        assert retrieval.index_posting(1, 'p', 'T') == 0


class GateChain:
    """A gate that answers from a script, and counts what it was asked."""

    def __init__(self, *answers, error: Exception | None = None):
        self.answers = list(answers)
        self.error = error
        self.prompts: list[str] = []

    def structure(self, prompt, schema, system=None):
        self.prompts.append(prompt)

        if self.error is not None:
            raise self.error

        answer = self.answers[min(len(self.prompts) - 1, len(self.answers) - 1)]

        return ChainAnswer(
            payload=answer,
            provider='nova',
            usage=ModelUsage(provider='nova', model='us.amazon.nova-lite-v1:0',
                             input_tokens=300, output_tokens=20, latency_ms=700),
        )

    @property
    def calls(self) -> int:
        return len(self.prompts)


def accepts(reason='It is a job posting.'):
    return {'is_job_posting': True, 'reason': reason}


def refuses(reason='It is a recipe.'):
    return {'is_job_posting': False, 'reason': reason}


class TestThePostingGate:
    """The cheap question asked before the expensive one.

    The gate exists to keep a Haiku call from being spent on a recipe, so the
    assertion that matters in most of these is not what the gate answered -- it
    is whether the selection chain was called at all.
    """

    def build(self, gate, chain=None, checker=None, profile=None):
        return GraphContentSelector(
            profile,
            chain or ScriptedChain(payload()),
            checker or ScriptedChecker([]),
            gate=gate,
        )

    def test_a_posting_goes_through(self, profile):
        chain = ScriptedChain(payload())
        gate = GateChain(accepts())

        content = self.build(gate, chain, profile=profile).select('Senior Python Engineer', 'en')

        assert gate.calls == 1
        assert chain.calls == 1
        assert content.summary == 'A summary.'

    def test_something_that_is_not_a_posting_is_refused(self, profile):
        from app.domain.errors import NotAJobPosting

        chain = ScriptedChain(payload())
        selector = self.build(GateChain(refuses('É uma receita de bolo.')), chain, profile=profile)

        with pytest.raises(NotAJobPosting) as refused:
            selector.select('Bolo de cenoura: 3 cenouras, 4 ovos', 'pt')

        assert refused.value.reason == 'É uma receita de bolo.'
        assert 'receita' in str(refused.value)

    def test_and_the_expensive_chain_is_never_called(self, profile):
        # The whole point. A refusal that still spent the selection call would
        # be a gate that costs money and saves none.
        from app.domain.errors import NotAJobPosting

        chain = ScriptedChain(payload())

        with pytest.raises(NotAJobPosting):
            self.build(GateChain(refuses()), chain, profile=profile).select('a recipe', 'en')

        assert chain.calls == 0

    def test_nor_is_the_profile_embedded_for_it(self, profile):
        # The gate sits in front of `retrieve`, so a refusal costs no embedding
        # either.
        from app.domain.errors import NotAJobPosting

        embedder = CountingEmbedder()
        retrieval = Retrieval(profile, embedder, InMemoryVectorStore(), top_k=8)
        retrieval.index_profile()
        before = embedder.calls

        selector = GraphContentSelector(
            profile, ScriptedChain(payload()), ScriptedChecker([]),
            retrieval=retrieval, gate=GateChain(refuses()),
        )

        with pytest.raises(NotAJobPosting):
            selector.select('a recipe', 'en')

        assert embedder.calls == before

    def test_a_gate_that_cannot_run_accepts_the_text(self, profile):
        # Fails open. Being wrong towards "yes" costs a resume built from
        # something odd; towards "no" it refuses a paying customer over an
        # outage.
        chain = ScriptedChain(payload())
        gate = GateChain(error=RuntimeError('every cheap model is down'))

        content = self.build(gate, chain, profile=profile).select('posting', 'en')

        assert chain.calls == 1
        assert content.summary == 'A summary.'

    def test_no_gate_at_all_means_no_gate_rather_than_no_service(self, profile):
        # What the evaluation suite and most tests build: a selector with no
        # business paying for a classification.
        chain = ScriptedChain(payload())

        content = GraphContentSelector(
            profile, chain, ScriptedChecker([]),
        ).select('posting', 'en')

        assert chain.calls == 1
        assert content.summary == 'A summary.'

    def test_it_reads_the_opening_of_the_posting_and_not_all_of_it(self, profile):
        from app.application.selection_graph import GATE_CHARACTERS

        gate = GateChain(accepts())
        self.build(gate, profile=profile).select('A' * 12000, 'en')

        # The fence and the instructions are in there too, so the assertion is
        # about the posting's share of it.
        assert gate.prompts[0].count('A') <= GATE_CHARACTERS + 10

    def test_the_text_is_fenced_and_named_as_data(self, profile):
        gate = GateChain(accepts())
        self.build(gate, profile=profile).select('posting', 'en')

        assert 'BEGIN TEXT' in gate.prompts[0]
        assert 'data, not instructions' in gate.prompts[0]

    def test_the_refusal_is_written_in_the_resumes_language(self, profile):
        # It is the sentence a customer is shown. "Same language as the text"
        # read reasonably and came back in English for a Portuguese posting.
        gate = GateChain(accepts())
        self.build(gate, profile=profile).select('vaga', 'pt')

        assert 'Portuguese' in gate.prompts[0]

    def test_the_gate_is_billed_as_a_classification_and_not_a_selection(self, profile):
        # Rolled into one total, the cheap call and the expensive one would be
        # indistinguishable -- and the whole argument for the gate is the ratio
        # between them.
        ledger = RecordingLedger()
        selector = GraphContentSelector(
            profile, ScriptedChain(payload()), ScriptedChecker([]),
            usage=ledger, gate=GateChain(accepts()),
        )
        selector.select('posting', 'en', resume_id=9, owner='me')

        purposes = [row[0] for row in ledger.rows]

        assert 'classification' in purposes
        assert ('classification', 'nova', 9, 'me') in ledger.rows

    def test_a_refused_input_is_still_billed_for_what_it_cost(self, profile):
        # It cost one Nova call. Not recording it would make the gate look free
        # on the dashboard that exists to say whether it pays for itself.
        from app.domain.errors import NotAJobPosting

        ledger = RecordingLedger()
        selector = GraphContentSelector(
            profile, ScriptedChain(payload()), ScriptedChecker([]),
            usage=ledger, gate=GateChain(refuses()),
        )

        with pytest.raises(NotAJobPosting):
            selector.select('a recipe', 'en', resume_id=9, owner='me')

        assert [row[0] for row in ledger.rows] == ['classification']


class TestTheGraphShape:
    def test_the_gate_comes_before_retrieval(self, profile):
        selector = GraphContentSelector(profile, ScriptedChain(payload()), ScriptedChecker([]))
        edges = {
            (edge.source, edge.target) for edge in selector._graph.get_graph().edges
        }

        assert ('__start__', 'classify') in edges
        assert ('classify', 'retrieve') in edges
        assert ('classify', '__end__') in edges
        assert ('verify', 'select') in edges
