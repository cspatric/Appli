"""Entry point for the Celery worker.

    celery -A entrypoints.celery_worker.app worker --queues generation,compilation --loglevel INFO

One worker serves both queues by default, which is right for a single machine.
Splitting them is a matter of running two commands with one `--queues` each, and
is worth doing when model calls start making PDFs wait:

    celery -A entrypoints.celery_worker.app worker -Q generation  --concurrency 2
    celery -A entrypoints.celery_worker.app worker -Q compilation --concurrency 4

The worker needs LaTeX installed, because it is the process that compiles.
"""

# Imported for the side effect of registering the tasks: a worker that cannot
# find `resume.choose_content` accepts the message and then reports it unknown.
from app.infrastructure.queue import tasks  # noqa: F401,E402  - registration, not use
from app.infrastructure.queue.celery_app import celery_app as app

__all__ = ['app']
