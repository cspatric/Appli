"""The same store, in process memory, with cosine done by hand.

Two jobs, and neither of them is production.

**The suite.** Every test of retrieval behaviour -- that a Python posting ranks
the Python job first, that one owner cannot see another's chunks, that an edited
record replaces its vector instead of accumulating one -- is behaviour of the
*retrieval*, not of Pinecone. Testing it against a network service would make
the suite need an account, an API key and a working connection to assert
something that is arithmetic.

**A laptop with no key.** It is what ``PINECONE_INDEX=memory`` selects, so the
feature can be seen working before anybody signs up for anything.

What it is not: durable, shared between processes, or fast at scale. It is a
dictionary and a loop over every vector in the namespace. At a few dozen chunks
per owner that is microseconds; at a hundred thousand it would be the wrong
answer to the wrong question, which is what Pinecone is for.

Implements ``VectorStore``.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Sequence

from ...domain.retrieval import Chunk, Match

LOCAL_NAMESPACE = 'local'


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Similarity, guarding the zero vector.

    A zero vector has no direction, so its similarity to anything is undefined
    rather than zero -- and an empty profile field embeds to exactly that. Zero
    is the honest answer to return for it: no similarity, rather than a division
    that raises halfway through a generation.
    """
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    magnitude = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))

    return dot / magnitude if magnitude else 0.0


class InMemoryVectorStore:
    """Vectors in a dictionary, keyed by namespace then id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._spaces: dict[str, dict[str, tuple[list[float], dict]]] = {}

    def is_available(self) -> bool:
        return True

    @staticmethod
    def namespace(owner: str | None) -> str:
        return owner or LOCAL_NAMESPACE

    def upsert(self, owner: str | None, chunks: Sequence[Chunk]) -> int:
        written = 0

        with self._lock:
            space = self._spaces.setdefault(self.namespace(owner), {})

            for chunk in chunks:
                vector = chunk.metadata.get('vector')

                if not vector:
                    continue

                # Keyed by the chunk's own id, which is derived from the record.
                # That is what makes a re-index an update: an edited experience
                # overwrites its vector rather than adding a second one that
                # still describes the old text.
                space[chunk.id] = (
                    [float(value) for value in vector],
                    {key: value for key, value in chunk.metadata.items() if key != 'vector'},
                )
                written += 1

        return written

    def search(
        self,
        owner: str | None,
        vector: Sequence[float],
        *,
        limit: int,
        kind: str | None = None,
    ) -> list[Match]:
        if not any(vector):
            return []

        with self._lock:
            space = dict(self._spaces.get(self.namespace(owner), {}))

        scored = [
            Match(
                id=chunk_id,
                kind=str(metadata.get('kind') or ''),
                score=cosine(vector, stored),
                metadata=dict(metadata),
            )
            for chunk_id, (stored, metadata) in space.items()
            if kind is None or metadata.get('kind') == kind
        ]

        return sorted(scored, key=lambda one: -one.score)[:limit]

    def forget(self, owner: str | None, ids: Sequence[str]) -> None:
        with self._lock:
            space = self._spaces.get(self.namespace(owner))

            if space is None:
                return

            for chunk_id in ids:
                space.pop(chunk_id, None)
