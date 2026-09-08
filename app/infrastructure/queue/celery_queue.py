"""Publishing generations to Celery.

The adapter is four lines of substance because the port was already the right
shape: everything upstream asked for "run this outside the request", and swapping
threads for a broker changes who runs it, not what is asked.

Implements ``GenerationQueue``.
"""

from __future__ import annotations

from ...application.generate_resume import GenerateResume
from .tasks import choose_content


class CeleryGenerationQueue:
    """Hands the work to a worker, through RabbitMQ."""

    def __init__(self, use_case: GenerateResume) -> None:
        # Kept for `run_now`, which does not involve the broker at all.
        self._use_case = use_case

    def submit(self, resume_id: int) -> None:
        # The queue comes from `task_routes`, not from here.
        choose_content.delay(resume_id)

    def run_now(self, resume_id: int) -> None:
        """Run it here, on this thread.

        Deliberately not a broker round trip: the MCP server and the synchronous
        mode both call this because their caller is already waiting for the
        answer, and going through a queue would only add a hop and a poll.
        """
        self._use_case.execute(resume_id)
