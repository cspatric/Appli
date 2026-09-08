"""Runs a generation outside the request that asked for it.

Two slow steps in a row: the model, which takes 15 to 90 seconds, and the
compilation, which on a cold machine may fetch LaTeX packages. Together they pass
the 120s limit nginx and HTTP clients tend to impose, so the request only records
the intent and a thread does the work; the page follows the state.

Threads, not Celery or RQ, because there is no CPU work here: the process spends
its time waiting on network and on a LaTeX subprocess, and the GIL steps aside
for both waits. The trade-off is explicit: the work lives inside the web process,
so a restart drops whatever was mid-flight. What suffers is the record left in
``running``, and the repository settles it after the maximum time.

Implements ``GenerationQueue``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from ...application.generate_resume import GenerateResume


class ThreadGenerationQueue:
    """A small thread pool in front of the generation use case."""

    def __init__(self, use_case: GenerateResume, workers: int) -> None:
        self._use_case = use_case
        self._pool = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix='resume')

    def submit(self, resume_id: int) -> None:
        self._pool.submit(self._use_case.execute, resume_id)

    def run_now(self, resume_id: int) -> None:
        self._use_case.execute(resume_id)
