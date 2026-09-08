"""Which vector store this deployment has.

The same shape as the LLM factory, and for the same reason: the composition root
should read as a list of what the application is made of, not as a chain of
``if`` about what happens to be configured.

``PINECONE_INDEX=memory`` is a real choice and not a test hook. It is what makes
retrieval demonstrable on a laptop with no account, and the honest reading of the
default is the other way round: an index name plus no key gets the in-memory
store too, because a Pinecone client without a key is a store that answers
nothing while looking configured.
"""

from __future__ import annotations

import logging

from ...config import Settings
from ...domain.ports import VectorStore
from .memory_store import InMemoryVectorStore
from .pinecone_store import PineconeVectorStore

log = logging.getLogger(__name__)

#: The index name that means "do not leave this process".
IN_MEMORY = 'memory'


def build_vector_store(settings: Settings, dimensions: int) -> VectorStore:
    if settings.pinecone_index.strip().lower() == IN_MEMORY or not settings.pinecone_api_key:
        if settings.pinecone_index.strip().lower() != IN_MEMORY:
            log.info(
                'No PINECONE_API_KEY, so retrieval runs in this process. Vectors are lost on '
                'restart and not shared with the worker.'
            )

        return InMemoryVectorStore()

    log.info('Retrieval uses the Pinecone index %r', settings.pinecone_index)

    return PineconeVectorStore(settings, dimensions)
