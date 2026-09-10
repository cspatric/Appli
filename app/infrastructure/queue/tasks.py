"""The two tasks, and what they do when something goes wrong.

They are thin: each one builds the services, calls one half of the use case, and
decides whether a failure is worth another attempt. All of the actual work is in
``GenerateResume``, which knows nothing about Celery -- the same code runs behind
threads and behind a worker.

They are registered on this project's own Celery app rather than with
``@shared_task``. That decorator defers the binding to whichever app happens to
be current, which is right for a library and wrong here: the API imports this
module without importing the app, so the tasks bound to Celery's implicit default
instead -- an app with no broker and no routes. Publishing then succeeded, landed
in a queue called ``celery`` that nothing consumes from, and no task ever ran. No
error at any point. An explicit binding cannot do that.

The retry rule reads the exception rather than its message. A ``ResumeError``
declares whether it is transient (``AllProvidersFailed`` is: quota resets, and
Bedrock answers 503 on a bad minute), and only those are retried. A malformed
answer or a missing compiler is retried never, because a second attempt is
another bill for the same disappointment.

When the attempts run out, the failure is written onto the resume and a record of
it is published to the dead letter queue, so the person watching the page gets an
answer instead of a spinner and the failure is somewhere a human can look.

That publish is deliberate, and it is where the obvious design is wrong. The
queues carry `x-dead-letter-exchange`, which suggests RabbitMQ will do this by
itself -- and it will not. A broker dead-letters a message that was *rejected*,
and Celery acknowledges a message whose task raised, because to Celery the
delivery succeeded and the task is what failed. The queue argument still earns
its place: it catches the cases the broker owns -- a worker lost with
`task_reject_on_worker_lost`, a TTL, an overflow. It just never sees an ordinary
task failure, which is the case anybody would assume it was for.

**The container is built once per process, not once per task.** This used to
read ``build_services()`` at the top of both tasks, which is the line that
quietly put a ceiling on the whole application. Building it opens a fresh
connection pool, seeds the price and model tables, and -- because
``MIGRATE_ON_BOOT`` is true in production -- runs Alembic to head while holding
``pg_advisory_lock`` on a single constant key.

That last part is the one that matters. The key is global, so every task in
every worker queued behind every other task for the ~245ms the upgrade check
takes, and no amount of concurrency or extra workers could widen it: eight
concurrent set-ups measured 3.5s of wall clock to do 8 x 245ms of work. The
broker, the separate queues and the prefetch tuning were all sized for
throughput this defeated before any of them were reached.

Once per process is what the pool, the seeding and the migration lock were
always written for -- ``migrate`` documents itself as "once, however many
processes ask at once" -- so the fix is not to weaken any of them. It is to stop
asking per message.
"""

from __future__ import annotations

import logging
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import worker_process_init

from ...application.container import Services, build_services
from ...domain.errors import ResumeError
from .celery_app import DEAD_LETTER_EXCHANGE, DEAD_LETTER_QUEUE, celery_app, dead_letter_queue

log = logging.getLogger(__name__)

#: The container this worker process uses. See the module docstring.
_services: Services | None = None


def worker_services() -> Services:
    """The container, built on first use and kept for the life of the process.

    Safe to memoise here and nowhere higher: with the prefork pool this module
    is first touched inside the child, so the pool and its sockets are opened
    after the fork rather than inherited across one. A container built in the
    parent and shared by forked children would hand the same Postgres
    connections to several processes at once, which is a worse bug than the one
    being fixed.
    """
    global _services

    if _services is None:
        _services = build_services()

    return _services


def forget_services() -> None:
    """Drop the container, so the next task builds a new one.

    Exists for tests, which swap the container between cases and would
    otherwise get whichever one ran first.
    """
    global _services

    _services = None


@worker_process_init.connect
def _warm_services(**_: Any) -> None:
    """Build it at boot rather than on the first message.

    Only moves when the cost is paid: the first generation after a deploy is
    somebody waiting, and worker start-up is nobody waiting.

    Deliberately forgiving about failing. A database that is not up yet is a
    normal thing at boot in a compose stack, and refusing to start the child
    would turn it into a crash loop; leaving it for the first task is exactly
    what happened before this hook existed.
    """
    try:
        worker_services()
    except Exception:  # noqa: BLE001 - see the docstring
        log.warning('Could not build the services at worker start; the first task will', exc_info=True)


#: Waits between attempts: a bad minute at a provider is usually over inside one.
RETRY_BACKOFF_SECONDS = (10, 30, 90)


def _is_transient(failure: BaseException) -> bool:
    if isinstance(failure, ResumeError):
        return failure.transient

    # A soft time limit says the machine was slow or the model was; both are
    # about this attempt rather than about the request.
    return isinstance(failure, SoftTimeLimitExceeded | ConnectionError | TimeoutError)


def _delay_for(attempt: int) -> int:
    return RETRY_BACKOFF_SECONDS[min(attempt, len(RETRY_BACKOFF_SECONDS) - 1)]


@celery_app.task(bind=True, name='resume.choose_content', max_retries=None)
def choose_content(self: Any, resume_id: int) -> dict[str, Any]:
    """Ask a model what goes into this resume. The half that costs money."""
    services = worker_services()

    try:
        did_work = services.generator.choose_content(resume_id)
    except Exception as failure:  # noqa: BLE001 - classified below, not swallowed
        return _handle(self, services, resume_id, failure)

    # Chained here rather than by the caller so the two tasks stay one unit of
    # work: whoever asked for a resume asked for a PDF, not for a .tex.
    compile_resume.delay(resume_id)

    return {'resume_id': resume_id, 'called_a_model': did_work}


@celery_app.task(bind=True, name='resume.compile', max_retries=None)
def compile_resume(self: Any, resume_id: int) -> dict[str, Any]:
    """Turn the stored LaTeX into a PDF. The half that is merely slow."""
    services = worker_services()

    try:
        compiled = services.generator.compile(resume_id)
    except Exception as failure:  # noqa: BLE001 - classified below, not swallowed
        return _handle(self, services, resume_id, failure)

    return {'resume_id': resume_id, 'compiled': compiled}


def _handle(task: Any, services: Any, resume_id: int, failure: BaseException) -> dict[str, Any]:
    """Retry what is worth retrying, and record what is not."""
    attempts_left = services.settings.task_max_retries - task.request.retries

    if _is_transient(failure) and attempts_left > 0:
        delay = _delay_for(task.request.retries)
        log.warning(
            'Resume %s: %s — retrying in %ss (%s left)',
            resume_id, failure, delay, attempts_left - 1,
        )

        raise task.retry(exc=failure, countdown=delay)

    # Out of attempts, or never worth one.
    log.error('Resume %s failed for good: %s', resume_id, failure)
    services.generator.fail(resume_id, failure)
    _bury(task, resume_id, failure)

    raise failure


def _bury(task: Any, resume_id: int, failure: BaseException) -> None:
    """Put a record of the failure where somebody can find it.

    Not the original message: what is useful six hours later is which resume
    died, of what, and after how many attempts -- not the arguments, which are a
    single integer already in the payload.
    """
    try:
        with task.app.producer_or_acquire() as producer:
            producer.publish(
                {
                    'resume_id': resume_id,
                    'task': task.name,
                    'attempts': task.request.retries + 1,
                    'error': f'{type(failure).__name__}: {failure}'[:500],
                },
                exchange=DEAD_LETTER_EXCHANGE,
                routing_key=DEAD_LETTER_QUEUE,
                serializer='json',
                retry=False,
                # Declared here because nothing consumes from it: a worker only
                # declares the queues it reads, and a message published to an
                # exchange with no bound queue is dropped without a word.
                declare=[dead_letter_queue()],
            )
    except Exception:  # noqa: BLE001 - a burial that fails must not mask the death
        log.exception('Could not record resume %s in the dead letter queue', resume_id)
