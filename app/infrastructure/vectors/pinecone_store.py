"""Pinecone, as the vector store.

Serverless, because the alternative is choosing a pod size for a workload of a
few dozen vectors per account. The free tier covers this project by orders of
magnitude -- 2 GB against roughly 400 KB of profile -- and the shape that
matters is not size, it is the namespace.

**One namespace per owner.** Multi-tenancy in a vector store has to be a
partition and not a metadata filter: a filter is a WHERE clause somebody can
forget, and forgetting it here means one person's resume drawing on another
person's experience. A namespace cannot be forgotten -- a query without one
searches the default namespace, which is empty and stays empty. The free tier
allows 100 per index, which is the real capacity limit to watch.

**The index is created on first use, not by a migration.** It takes a minute to
become ready the first time and exists forever after, so a deploy that assumed
one and a script that creates one would be two things to keep in step for a
single boolean.

Nothing here raises into a generation. ``is_available`` is false without a key
and every method is a no-op then, because retrieval is an optimisation: the
selection that happens without it is the selection this application made before
any of this existed.

Implements ``VectorStore``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from typing import Any

from ...config import Settings
from ...domain.retrieval import Chunk, Match

log = logging.getLogger(__name__)

#: Where a signed-out instance's vectors go. Kept explicit rather than passing
#: ``None`` through to the client: Pinecone's own default namespace is the empty
#: string, and two callers disagreeing about which of those they meant is a bug
#: that looks like an empty index.
LOCAL_NAMESPACE = 'local'

#: How long to wait for a brand new index to become queryable.
CREATE_TIMEOUT = 120


class PineconeVectorStore:
    """Vectors in Pinecone, one namespace per owner."""

    def __init__(self, settings: Settings, dimensions: int) -> None:
        self._settings = settings
        self._dimensions = dimensions
        self._lock = threading.Lock()
        self._index: Any = None

    def is_available(self) -> bool:
        return bool(self._settings.pinecone_api_key and self._settings.pinecone_index)

    @staticmethod
    def namespace(owner: str | None) -> str:
        return owner or LOCAL_NAMESPACE

    def _connect(self) -> Any:
        """The index handle, created and cached.

        Under a lock because two generations can start together and
        ``create_index`` is not something to call twice.
        """
        with self._lock:
            if self._index is not None:
                return self._index

            from pinecone import Pinecone, ServerlessSpec

            client = Pinecone(api_key=self._settings.pinecone_api_key)
            name = self._settings.pinecone_index

            if not client.has_index(name):
                log.info('Creating the Pinecone index %r (%s dimensions)', name, self._dimensions)
                client.create_index(
                    name=name,
                    dimension=self._dimensions,
                    # Cosine, and the embeddings are normalised, so this is the
                    # same ranking a dot product would give at a fraction of the
                    # surprise when a model stops normalising.
                    metric='cosine',
                    spec=ServerlessSpec(
                        cloud=self._settings.pinecone_cloud,
                        region=self._settings.pinecone_region,
                    ),
                    timeout=CREATE_TIMEOUT,
                )

            self._index = client.Index(name=name)

            return self._index

    def upsert(self, owner: str | None, chunks: Sequence[Chunk]) -> int:
        if not self.is_available() or not chunks:
            return 0

        vectors = [
            {
                'id': chunk.id,
                'values': list(chunk.metadata['vector']),
                # The text is not stored. What comes back is an id, and the
                # selector resolves it against the profile it already loaded --
                # so the prompt cannot receive a stale copy of a record that has
                # since been edited.
                'metadata': {
                    key: value
                    for key, value in chunk.metadata.items()
                    if key != 'vector' and value is not None
                },
            }
            for chunk in chunks
            if chunk.metadata.get('vector')
        ]

        if not vectors:
            return 0

        self._connect().upsert(vectors=vectors, namespace=self.namespace(owner))

        return len(vectors)

    def search(
        self,
        owner: str | None,
        vector: Sequence[float],
        *,
        limit: int,
        kind: str | None = None,
    ) -> list[Match]:
        if not self.is_available() or not any(vector):
            return []

        answer = self._connect().query(
            vector=list(vector),
            top_k=limit,
            namespace=self.namespace(owner),
            include_values=False,
            include_metadata=True,
            filter={'kind': {'$eq': kind}} if kind else None,
        )

        found = answer.get('matches') if isinstance(answer, dict) else answer.matches

        return [
            Match(
                id=str(one['id']),
                kind=str((one.get('metadata') or {}).get('kind') or ''),
                score=float(one.get('score') or 0.0),
                metadata=dict(one.get('metadata') or {}),
            )
            for one in (found or [])
        ]

    def forget(self, owner: str | None, ids: Sequence[str]) -> None:
        if not self.is_available() or not ids:
            return

        self._connect().delete(ids=list(ids), namespace=self.namespace(owner))
