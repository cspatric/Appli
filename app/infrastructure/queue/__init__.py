"""Running a generation outside the request that asked for it.

Two adapters behind one port. ``ThreadGenerationQueue`` is the default and needs
nothing installed; ``CeleryGenerationQueue`` puts the work on RabbitMQ, where it
survives a restart and can be retried and inspected. Which one runs is
``QUEUE_BACKEND``.
"""

from .thread_queue import ThreadGenerationQueue

__all__ = ['ThreadGenerationQueue']
