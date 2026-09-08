"""Chunking, ranking and trimming -- the arithmetic of retrieval.

None of this touches a network. What an embedding model actually puts near what
is measured by ``evaluation/``, which is a measurement; what is tested here is
that given matches, the right records reach the prompt in the right order, and
that the two ways a record can be identified never cross.
"""

from __future__ import annotations

import pytest

from app.domain.retrieval import (
    RELEVANCE_FLOOR,
    Chunk,
    Match,
    chunk_profile,
    keep_relevant,
    posting_chunk,
)
from app.infrastructure.vectors.memory_store import InMemoryVectorStore, cosine

MATERIAL = {
    'experience': [
        {'id': 7, 'title': 'Backend Engineer', 'organization': 'Acme',
         'period': '2024', 'description': 'Built pipelines.', 'tags': ['Python']},
        {'id': 8, 'title': 'Support Intern', 'organization': 'Beta',
         'period': '2021', 'description': 'Answered tickets.', 'tags': ['C++']},
    ],
    'projects': [
        {'id': 2, 'title': 'ProfPlan', 'description': 'Study plans.',
         'technologies': ['Flask'], 'date': '2026'},
    ],
    'education': [],
    'courses': [],
    'certificates': [],
}


def match(kind: str, row_id: int, score: float) -> Match:
    return Match(
        id=f'{kind}:{row_id}', kind=kind, score=score,
        metadata={'row_id': row_id, 'kind': kind},
    )


def positional(kind: str, position: int, score: float) -> Match:
    """A match for a record with no row id, which is what the YAML seed makes."""
    return Match(
        id=f'{kind}:p{position}', kind=kind, score=score,
        metadata={'position': position, 'kind': kind},
    )


class TestChunking:
    def test_every_record_becomes_one_chunk(self):
        chunks = chunk_profile(MATERIAL, {'Backend': 'Python, Flask'})

        assert len(chunks) == 4
        assert {chunk.kind for chunk in chunks} == {'experience', 'projects', 'skills'}

    def test_ids_come_from_the_rows_so_a_re_index_is_an_update(self):
        # If ids were generated, saving the profile twice would leave two vectors
        # per record and the older text would keep matching.
        first = chunk_profile(MATERIAL, {})
        again = chunk_profile(MATERIAL, {})

        assert [chunk.id for chunk in first] == [chunk.id for chunk in again]
        assert 'experience:7' in {chunk.id for chunk in first}

    def test_a_record_with_no_id_falls_back_to_its_position(self):
        seeded = {'experience': [{'title': 'Backend Engineer'}], 'projects': [],
                  'education': [], 'courses': [], 'certificates': []}

        assert chunk_profile(seeded, {})[0].id == 'experience:p0'

    def test_the_text_names_its_fields(self):
        chunk = next(one for one in chunk_profile(MATERIAL, {}) if one.id == 'experience:7')

        assert 'Backend Engineer' in chunk.text
        assert 'at Acme' in chunk.text
        assert 'Python' in chunk.text

    def test_a_posting_chunk_carries_the_resume_it_produced(self):
        chunk = posting_chunk(42, 'Senior Python Engineer', 'Backend')

        assert chunk.id == 'posting:42'
        assert chunk.metadata['resume_id'] == 42

    def test_a_very_long_posting_is_cut_rather_than_refused(self):
        assert len(posting_chunk(1, 'x' * 20000, 'T').text) == 8000


class TestKeepRelevant:
    def entries(self, how_many: int) -> list[dict]:
        return [{'id': number, 'title': f'job{number}'} for number in range(1, how_many + 1)]

    def test_a_small_section_is_reordered_but_never_trimmed(self):
        # Reordering four jobs is free. Dropping two of them on a similarity
        # score is deciding they do not exist.
        kept = keep_relevant(self.entries(4), [match('experience', 3, 0.9)], 'experience')

        assert len(kept) == 4
        assert kept[0]['title'] == 'job3'

    def test_a_large_section_is_trimmed_to_what_matched(self):
        matches = [match('experience', number, 1 - number / 10) for number in range(1, 8)]
        kept = keep_relevant(self.entries(12), matches, 'experience')

        assert [entry['title'] for entry in kept] == [f'job{number}' for number in range(1, 8)]

    def test_but_never_below_the_floor(self):
        # Two matches out of twelve is a retrieval that is not confident. Handing
        # the model two records would make its choice for it.
        kept = keep_relevant(self.entries(12), [match('experience', 9, 0.9)], 'experience')

        assert len(kept) == RELEVANCE_FLOOR
        assert kept[0]['title'] == 'job9'

    def test_a_row_id_never_matches_somebody_elses_index(self):
        # The bug this replaced: row ids and positions shared one dictionary, so
        # entry 9 (index 8) inherited the rank of row id 8 and was kept by a
        # query that never mentioned it.
        matches = [match('experience', number, 1 - number / 10) for number in range(1, 9)]
        kept = keep_relevant(self.entries(10), matches, 'experience')

        assert len(kept) == 8
        assert 'job9' not in {entry['title'] for entry in kept}

    def test_a_section_with_no_matches_is_left_alone(self):
        entries = self.entries(10)
        kept = keep_relevant(entries, [match('projects', 1, 0.9)], 'experience')

        assert [entry['title'] for entry in kept] == [entry['title'] for entry in entries]

    def test_unmatched_records_keep_the_profiles_own_order(self):
        kept = keep_relevant(self.entries(4), [match('experience', 4, 0.9)], 'experience')

        assert [entry['title'] for entry in kept] == ['job4', 'job1', 'job2', 'job3']

    def test_records_with_no_ids_are_matched_by_position(self):
        entries = [{'title': f'job{number}'} for number in range(1, 10)]
        kept = keep_relevant(entries, [positional('experience', 4, 0.9)], 'experience')

        assert kept[0]['title'] == 'job5'

    def test_an_empty_section_stays_empty(self):
        assert keep_relevant([], [match('experience', 1, 0.9)], 'experience') == []


class TestCosine:
    def test_identical_vectors_are_one(self):
        assert cosine([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == pytest.approx(1.0)

    def test_orthogonal_vectors_are_zero(self):
        assert cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)

    def test_a_zero_vector_scores_zero_rather_than_dividing_by_it(self):
        # An empty profile field embeds to exactly this, and a generation must
        # not die on it.
        assert cosine([0.0, 0.0], [1.0, 1.0]) == 0.0


class TestInMemoryStore:
    def chunk(self, chunk_id: str, vector: list[float], kind: str = 'experience') -> Chunk:
        return Chunk(
            id=chunk_id, kind=kind, text='t',
            metadata={'kind': kind, 'vector': vector, 'row_id': 1},
        )

    def test_the_nearest_chunk_comes_back_first(self):
        store = InMemoryVectorStore()
        store.upsert('me', [
            self.chunk('a', [1.0, 0.0]),
            self.chunk('b', [0.0, 1.0]),
        ])

        assert [one.id for one in store.search('me', [0.9, 0.1], limit=2)] == ['a', 'b']

    def test_one_owners_chunks_are_invisible_to_another(self):
        # The reason the store is partitioned by namespace rather than filtered
        # by metadata: a filter is something a caller can forget.
        store = InMemoryVectorStore()
        store.upsert('me', [self.chunk('a', [1.0, 0.0])])

        assert store.search('someone-else', [1.0, 0.0], limit=5) == []
        assert len(store.search('me', [1.0, 0.0], limit=5)) == 1

    def test_re_indexing_replaces_a_vector_rather_than_adding_one(self):
        store = InMemoryVectorStore()
        store.upsert('me', [self.chunk('a', [1.0, 0.0])])
        store.upsert('me', [self.chunk('a', [0.0, 1.0])])

        found = store.search('me', [0.0, 1.0], limit=5)

        assert len(found) == 1
        assert found[0].score == pytest.approx(1.0)

    def test_a_kind_filter_narrows_the_search(self):
        store = InMemoryVectorStore()
        store.upsert('me', [
            self.chunk('a', [1.0, 0.0], kind='experience'),
            self.chunk('b', [1.0, 0.0], kind='projects'),
        ])

        assert [one.id for one in store.search('me', [1.0, 0.0], limit=5, kind='projects')] == ['b']

    def test_a_chunk_with_no_vector_is_not_stored(self):
        store = InMemoryVectorStore()

        assert store.upsert('me', [Chunk(id='a', kind='experience', text='t', metadata={})]) == 0

    def test_forgetting_removes_only_what_was_named(self):
        store = InMemoryVectorStore()
        store.upsert('me', [self.chunk('a', [1.0, 0.0]), self.chunk('b', [0.0, 1.0])])
        store.forget('me', ['a'])

        assert [one.id for one in store.search('me', [1.0, 1.0], limit=5)] == ['b']

    def test_a_zero_query_finds_nothing_instead_of_everything(self):
        store = InMemoryVectorStore()
        store.upsert('me', [self.chunk('a', [1.0, 0.0])])

        assert store.search('me', [0.0, 0.0], limit=5) == []


class TestPineconeWithoutAKey:
    """The claim that retrieval degrades rather than fails, at the store.

    Nothing here reaches Pinecone. What is tested is the guard in front of it:
    an unconfigured store has to answer every method without opening a
    connection, because the alternative is a generation that dies on an
    optimisation.
    """

    def store(self, **overrides):
        from app.config import Settings
        from app.infrastructure.vectors.pinecone_store import PineconeVectorStore

        base = {'pinecone_api_key': '', 'pinecone_index': 'appli-profile'}
        base.update(overrides)

        return PineconeVectorStore(Settings(**base), dimensions=1024)

    def chunk(self) -> Chunk:
        return Chunk(id='a', kind='experience', text='t',
                     metadata={'kind': 'experience', 'vector': [1.0] * 1024})

    def test_it_reports_itself_unavailable_with_no_key(self):
        assert self.store().is_available() is False

    def test_and_with_no_index_name(self):
        assert self.store(pinecone_api_key='pcsk_fake', pinecone_index='').is_available() is False

    def test_it_is_available_when_both_are_set(self):
        assert self.store(pinecone_api_key='pcsk_fake').is_available() is True

    def test_every_method_is_a_no_op_when_it_is_off(self):
        # Not a raise, and not a connection attempt: an unconfigured store is a
        # slower application, not a broken one.
        unconfigured = self.store()

        assert unconfigured.upsert('me', [self.chunk()]) == 0
        assert unconfigured.search('me', [1.0] * 1024, limit=5) == []
        assert unconfigured.forget('me', ['a']) is None

    def test_a_signed_out_instance_gets_its_own_namespace(self):
        from app.infrastructure.vectors.pinecone_store import LOCAL_NAMESPACE

        store = self.store(pinecone_api_key='pcsk_fake')

        # Never the empty string, which is Pinecone's own default namespace:
        # two callers disagreeing about which of those they meant is a bug that
        # looks like an empty index.
        assert store.namespace(None) == LOCAL_NAMESPACE
        assert store.namespace('me') == 'me'

    def test_an_owner_is_a_namespace_and_not_a_metadata_filter(self):
        # The reason multi-tenancy here is a partition: a filter is a WHERE
        # clause somebody can forget, and forgetting it means one person's
        # resume drawing on another person's experience.
        store = self.store(pinecone_api_key='pcsk_fake')

        assert store.namespace('a') != store.namespace('b')


class TestTheStoreFactory:
    def build(self, **overrides):
        from app.config import Settings
        from app.infrastructure.vectors.factory import build_vector_store

        base = {'pinecone_api_key': '', 'pinecone_index': 'appli-profile'}
        base.update(overrides)

        return build_vector_store(Settings(**base), dimensions=1024)

    def test_the_literal_memory_keeps_vectors_in_this_process(self):
        assert isinstance(self.build(pinecone_index='memory'), InMemoryVectorStore)

    def test_and_so_does_an_index_name_with_no_key(self):
        # A Pinecone client with no key is a store that answers nothing while
        # looking configured, which is worse than one that says it is local.
        assert isinstance(self.build(), InMemoryVectorStore)

    def test_a_key_and_a_name_together_select_pinecone(self):
        from app.infrastructure.vectors.pinecone_store import PineconeVectorStore

        assert isinstance(self.build(pinecone_api_key='pcsk_fake'), PineconeVectorStore)
