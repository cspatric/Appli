"""The Celery application: brokers, queues and what happens when a worker dies.

Two decisions carry most of this file.

**RabbitMQ as the broker, Redis as the result backend.** They are used for what
each is good at. RabbitMQ acknowledges messages in the protocol, so a worker that
dies mid-task hands its message back to the queue; Redis has no such
acknowledgement and leans on a visibility timeout, which is exactly the mechanism
that gets fragile when tasks run for ninety seconds. Redis keeps the results,
which are small, short-lived, and read far more often than they are written.

**``acks_late`` with an idempotent task.** A message is acknowledged after the
work finishes rather than when it is picked up, so nothing is lost to a deploy.
The price is that a task can run twice -- and here that would mean paying a model
twice -- which is why ``GenerateResume`` is split into halves that each check
whether their work is already done. Turning ``acks_late`` on without that would
trade one bug for a more expensive one.

Queues are separate because the work is not alike: `generation` waits on a model
for up to ninety seconds and must stay narrow, since every slot is money;
`compilation` takes half a second and can run wider. Behind one queue, a PDF
being recompiled on demand would wait in line behind three model calls.
"""

from __future__ import annotations

from celery import Celery
from kombu import Exchange, Queue

from ...config import Settings

#: Where messages go when they have run out of retries.
#:
#: A dead letter exchange rather than a log line: a task that failed for good
#: still describes real work somebody asked for, and a queue you can look inside
#: is the difference between "it failed" and "here is what failed and why".
DEAD_LETTER_EXCHANGE = 'resume.dlx'
DEAD_LETTER_QUEUE = 'resume.dead'

GENERATION_QUEUE = 'generation'
COMPILATION_QUEUE = 'compilation'


def dead_letter_queue() -> Queue:
    """The queue failures are buried in.

    Exposed as a builder because whoever publishes a failure has to declare it
    first: a worker only declares the queues it consumes from, and nothing
    consumes from this one. Publishing to an exchange with no bound queue is
    silently discarded, which would make the dead letter queue a place where
    nothing ever arrives -- the worst kind of monitoring.
    """
    return Queue(
        DEAD_LETTER_QUEUE,
        Exchange(DEAD_LETTER_EXCHANGE, type='direct', durable=True),
        routing_key=DEAD_LETTER_QUEUE,
        durable=True,
        auto_delete=False,
    )


def _queue(name: str, exchange: Exchange) -> Queue:
    return Queue(
        name,
        exchange,
        routing_key=name,
        # Durable, and explicitly so.
        #
        # It is the default in kombu, but stating it here is the point of the
        # whole exercise: a transient queue is discarded when the broker
        # restarts, which would undo the durability this queue exists for.
        # RabbitMQ 4 agrees strongly enough to refuse a transient non-exclusive
        # queue outright -- `INTERNAL_ERROR - Feature transient_nonexcl_queues is
        # deprecated` -- which is how this was found.
        durable=True,
        auto_delete=False,
        queue_arguments={
            'x-dead-letter-exchange': DEAD_LETTER_EXCHANGE,
            'x-dead-letter-routing-key': DEAD_LETTER_QUEUE,
        },
    )


def build_celery(settings: Settings | None = None) -> Celery:
    settings = settings or Settings()
    exchange = Exchange('resume', type='direct', durable=True)

    app = Celery('resume', broker=settings.broker_url, backend=settings.result_backend)

    app.conf.update(
        task_queues=(
            _queue(GENERATION_QUEUE, exchange),
            _queue(COMPILATION_QUEUE, exchange),
            dead_letter_queue(),
        ),
        task_default_queue=GENERATION_QUEUE,
        task_default_exchange='resume',
        task_default_routing_key=GENERATION_QUEUE,

        # Routing by task name, resolved against `task_queues` above.
        #
        # Not `apply_async(queue='generation')`, which looks equivalent and is
        # not: passing a bare name makes the publisher declare a queue of its
        # own, without the dead-letter arguments the worker declared, and
        # RabbitMQ refuses the mismatch outright -- `PRECONDITION_FAILED -
        # inequivalent arg 'x-dead-letter-exchange'`. Routing by name means one
        # definition serves both ends.
        # Exchange and routing key spelled out alongside the queue. With the
        # queue name alone, a publisher can end up on an exchange of the same
        # name -- one gets created the first time anybody publishes by bare name --
        # and a message sent to an exchange with no binding is dropped silently.
        # No error, no message, no task. Being explicit is three extra words.
        task_routes={
            'resume.choose_content': {
                'queue': GENERATION_QUEUE,
                'exchange': 'resume',
                'exchange_type': 'direct',
                'routing_key': GENERATION_QUEUE,
            },
            'resume.compile': {
                'queue': COMPILATION_QUEUE,
                'exchange': 'resume',
                'exchange_type': 'direct',
                'routing_key': COMPILATION_QUEUE,
            },
        },

        # The publisher does not get to invent queues. Anything not declared
        # above is a mistake, and a mistake that fails loudly at publish time is
        # better than a queue nobody consumes from.
        task_create_missing_queues=False,

        # The pair that makes a deploy survivable: acknowledge after the work,
        # and treat a worker that vanished as a rejection rather than a success.
        task_acks_late=True,
        task_reject_on_worker_lost=True,

        # One message at a time per worker process. The default of four would
        # have a worker sitting on three model calls it has not started, which
        # another idle worker could have been running.
        worker_prefetch_multiplier=1,

        # Long enough for the slowest honest generation, short enough that a
        # wedged task is eventually somebody's problem rather than nobody's.
        task_soft_time_limit=settings.task_soft_limit,
        task_time_limit=settings.task_hard_limit,

        # Persistent messages. A durable queue that holds transient messages
        # still loses them when the broker restarts, which would be a subtle way
        # of having none of this.
        task_publish_retry=True,
        broker_transport_options={'confirm_publish': True},

        task_serializer='json',
        result_serializer='json',
        accept_content=['json'],
        result_expires=settings.result_expiry,
        timezone='UTC',
        enable_utc=True,

        # Results are only read by the page while it polls; keeping the ones
        # nobody asked about would grow Redis for no reader.
        task_ignore_result=False,
        broker_connection_retry_on_startup=True,
    )

    return app


celery_app = build_celery()

# Makes this the app that `@shared_task` binds to.
#
# Without it, a task declared with `@shared_task` attaches to Celery's implicit
# default app -- which knows none of the configuration above. The symptom is
# quietly wrong rather than broken: `apply_async` succeeds, the router resolves
# the right exchange when asked directly, and the message lands in a queue called
# `celery` that nothing consumes from. No error anywhere, and no task ever runs.
celery_app.set_default()
