"""Indexing the profile, and retrieving against a posting.

This is the only place that knows both an embedder and a store exist. Everything
above it -- the selector, the graph, the routes -- asks for *relevant material*
and gets material, with no way to tell whether a vector was involved.

That is what makes the degradation honest rather than a hidden branch. Three
things have to be true for retrieval to happen: an embedder with a key, a store
that is available, and an index that has something in it. When any of them is
not, ``relevant`` returns the material untouched, which is exactly what the
prompt received before retrieval existed. A missing ``PINECONE_API_KEY`` makes
the application slower and cheaper to run, not broken.

Failures are swallowed here on purpose, and only here. An embedding endpoint
having a bad minute must not fail a generation somebody paid a credit for, when
the un-retrieved path produces a correct resume. It is logged at warning, which
is where an operator would look for "why did my token count go back up".
"""

from __future__ import annotations

import logging
from typing import Any

from ..domain.models import ModelUsage
from ..domain.ports import Embedder, ProfileReader, UsageLedger, VectorStore
from ..domain.retrieval import (
    DEFAULT_TOP_K,
    PROFILE_KINDS,
    Chunk,
    Match,
    chunk_profile,
    keep_relevant,
    posting_chunk,
)

log = logging.getLogger(__name__)


class Retrieval:
    """Keeps the index current, and ranks material against a posting."""

    def __init__(
        self,
        profile: ProfileReader,
        embedder: Embedder,
        store: VectorStore,
        usage: UsageLedger | None = None,
        *,
        top_k: int = DEFAULT_TOP_K,
    ) -> None:
        self._profile = profile
        self._embedder = embedder
        self._store = store
        self._usage = usage
        self._top_k = top_k

    @property
    def is_enabled(self) -> bool:
        return self._embedder.is_available() and self._store.is_available()

    # -- Indexing ------------------------------------------------------------

    def index_profile(self, owner: str | None = None) -> int:
        """Embed every profile record and write it to the store.

        Indexed from the English rendering, whatever language the resume will be
        in: the embedding model is multilingual, so one index answers a posting
        in any of the three. Re-indexing per translation would triple the writes
        to say the same thing.
        """
        if not self.is_enabled:
            return 0

        # Bound to the account being indexed: the vectors are stored under
        # that owner, and indexing an unbound profile would file one account's
        # records under every account that ever triggered a build.
        profile = self._profile.for_owner(owner)
        chunks = chunk_profile(profile.material('en').as_dict(), profile.skills())

        return self._write(owner, chunks)

    def index_posting(self, resume_id: int, job_posting: str, title: str,
                      owner: str | None = None) -> int:
        """Remember a posting this application has answered.

        The value is not in this generation, it is in the next one: a posting
        that closely matches one already answered is a strong signal about which
        records were worth using, before a model has read either.
        """
        if not self.is_enabled:
            return 0

        return self._write(owner, [posting_chunk(resume_id, job_posting, title)])

    def _write(self, owner: str | None, chunks: list[Chunk]) -> int:
        if not chunks:
            return 0

        try:
            embedded = self._embedder.embed([chunk.text for chunk in chunks], kind='document')
            self._book(embedded.usage, owner=owner)
            carried = [
                Chunk(
                    id=chunk.id,
                    kind=chunk.kind,
                    text=chunk.text,
                    metadata={**chunk.metadata, 'vector': vector},
                )
                for chunk, vector in zip(chunks, embedded.vectors, strict=True)
            ]

            return self._store.upsert(owner, carried)
        except Exception as failure:  # noqa: BLE001 - an index is never worth a generation
            log.warning('Could not index %s chunks: %s', len(chunks), failure)

            return 0

    # -- Retrieving ----------------------------------------------------------

    def matches(
        self, job_posting: str, owner: str | None = None, resume_id: int | None = None
    ) -> list[Match]:
        """What the store thinks is relevant to this posting."""
        if not self.is_enabled or not job_posting.strip():
            return []

        try:
            embedded = self._embedder.embed([job_posting], kind='query')
            # Booked against the generation that asked for it. Recorded inside
            # the embedder, this landed with no account and no resume, so the
            # per-account bill counted the model call and missed the retrieval
            # that fed it.
            self._book(embedded.usage, owner=owner, resume_id=resume_id)

            return self._store.search(owner, embedded.vectors[0], limit=self._top_k)
        except Exception as failure:  # noqa: BLE001 - see the module docstring
            log.warning('Retrieval failed, using the whole profile: %s', failure)

            return []

    def relevant(
        self,
        material: dict[str, Any],
        job_posting: str,
        owner: str | None = None,
        resume_id: int | None = None,
    ) -> tuple[dict[str, Any], list[Match]]:
        """The same material, ranked against the posting.

        Returns the matches alongside it so a caller can record what retrieval
        actually did -- which is the difference between "the model chose badly"
        and "the model never saw it".
        """
        found = self.matches(job_posting, owner, resume_id)

        if not found:
            return material, []

        return (
            {kind: keep_relevant(material.get(kind) or [], found, kind) for kind in PROFILE_KINDS},
            found,
        )

    def _book(
        self,
        spent: list[ModelUsage],
        *,
        owner: str | None = None,
        resume_id: int | None = None,
    ) -> None:
        """File what the embedder consumed against whoever asked for it.

        Indexing the profile passes no resume: it is a shared cost paid once per
        boot, not part of any one generation. A query does pass one, which is
        what makes the retrieval half of a resume's cost visible next to the
        model half.
        """
        if self._usage is None:
            return

        for usage in spent:
            self._usage.record(usage, resume_id=resume_id, owner=owner)
