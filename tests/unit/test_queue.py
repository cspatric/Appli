"""The queue adapters, and the rule that decides a retry."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from app.config import Settings
from app.domain.errors import (
    AllProvidersFailed,
    CompilationFailed,
    CompilationTimedOut,
    CompilerMissing,
    MalformedContent,
    ProviderError,
)
from app.infrastructure.queue.celery_app import (
    COMPILATION_QUEUE,
    DEAD_LETTER_EXCHANGE,
    GENERATION_QUEUE,
    build_celery,
)
from app.infrastructure.queue.tasks import RETRY_BACKOFF_SECONDS, _delay_for, _is_transient


class TestWhatIsWorthRetrying:
    @pytest.mark.parametrize('failure', [
        AllProvidersFailed('everyone answered 503'),
        ProviderError('quota'),
        CompilationTimedOut('the machine was busy'),
        SoftTimeLimitExceeded(),
        ConnectionError('broker went away'),
        TimeoutError(),
    ])
    def test_a_bad_minute_is_worth_another_attempt(self, failure):
        assert _is_transient(failure) is True

    @pytest.mark.parametrize('failure', [
        MalformedContent('the model answered outside the schema'),
        CompilerMissing('no LaTeX on this machine'),
        CompilationFailed('undefined control sequence'),
        ValueError('a bug'),
    ])
    def test_a_bad_request_is_not(self, failure):
        # Three models already had a turn at the same schema, and no amount of
        # waiting installs a compiler.
        assert _is_transient(failure) is False

    def test_the_waits_grow(self):
        delays = [_delay_for(attempt) for attempt in range(4)]

        assert delays == [*RETRY_BACKOFF_SECONDS, RETRY_BACKOFF_SECONDS[-1]]
        assert delays == sorted(delays)


class TestCeleryConfiguration:
    @pytest.fixture
    def celery(self):
        return build_celery(Settings())

    def test_a_message_is_acknowledged_after_the_work_not_before(self, celery):
        # The pair that makes a deploy survivable.
        assert celery.conf.task_acks_late is True
        assert celery.conf.task_reject_on_worker_lost is True

    def test_a_worker_holds_one_message_at_a_time(self, celery):
        # The default of four would have one worker sitting on three model calls
        # it has not started, which an idle worker could have been running.
        assert celery.conf.worker_prefetch_multiplier == 1

    def test_the_two_kinds_of_work_have_their_own_queues(self, celery):
        names = [queue.name for queue in celery.conf.task_queues]

        assert GENERATION_QUEUE in names
        assert COMPILATION_QUEUE in names

    def test_both_queues_dead_letter_what_runs_out_of_retries(self, celery):
        working = [q for q in celery.conf.task_queues if q.name in (GENERATION_QUEUE, COMPILATION_QUEUE)]

        for queue in working:
            assert queue.queue_arguments['x-dead-letter-exchange'] == DEAD_LETTER_EXCHANGE

    def test_there_is_somewhere_for_them_to_land(self, celery):
        assert 'resume.dead' in [queue.name for queue in celery.conf.task_queues]

    def test_a_task_cannot_run_forever(self, celery):
        assert celery.conf.task_soft_time_limit < celery.conf.task_time_limit

    def test_rabbitmq_brokers_and_redis_keeps_results(self, celery):
        # Each is used for what it is good at: acknowledgement in the protocol,
        # and a cheap place for short-lived results.
        assert celery.conf.broker_url.startswith('amqp://')
        assert celery.conf.result_backend.startswith('redis://')


class TestQueueSelection:
    def test_threads_are_the_default(self, settings):
        from app.application.container import build_services
        from app.infrastructure.queue.thread_queue import ThreadGenerationQueue

        assert isinstance(build_services(settings).queue, ThreadGenerationQueue)

    def test_celery_is_chosen_by_configuration(self, settings):
        from app.application.container import build_services
        from app.infrastructure.queue.celery_queue import CeleryGenerationQueue

        object.__setattr__(settings, 'queue_backend', 'celery')

        assert isinstance(build_services(settings).queue, CeleryGenerationQueue)

    def test_an_unknown_backend_falls_back_to_threads_rather_than_failing(self, settings):
        # A typo in an environment variable must not take generation offline.
        from app.application.container import build_services
        from app.infrastructure.queue.thread_queue import ThreadGenerationQueue

        object.__setattr__(settings, 'queue_backend', 'rabbit-mq-probably')

        assert isinstance(build_services(settings).queue, ThreadGenerationQueue)


class TestCeleryAdapter:
    def test_submitting_publishes_the_task(self):
        from app.infrastructure.queue import celery_queue

        published = MagicMock()
        celery_queue.choose_content = MagicMock(delay=published)
        use_case = MagicMock()

        celery_queue.CeleryGenerationQueue(use_case).submit(7)

        published.assert_called_once_with(7)
        use_case.execute.assert_not_called()

    def test_the_queue_comes_from_the_routes_not_from_the_call_site(self):
        # Passing a bare queue name to apply_async makes the publisher declare a
        # queue without the worker's dead-letter arguments, and RabbitMQ refuses
        # the mismatch. One definition, resolved by task name.
        celery = build_celery(Settings())

        assert celery.conf.task_routes['resume.choose_content']['queue'] == GENERATION_QUEUE
        assert celery.conf.task_routes['resume.compile']['queue'] == COMPILATION_QUEUE
        assert celery.conf.task_create_missing_queues is False

    def test_run_now_skips_the_broker_entirely(self):
        # The MCP server and synchronous mode both call this: their caller is
        # already waiting, so a queue would only add a hop and a poll.
        from app.infrastructure.queue.celery_queue import CeleryGenerationQueue

        use_case = MagicMock()

        CeleryGenerationQueue(use_case).run_now(7)

        use_case.execute.assert_called_once_with(7)


class TestBurial:
    """What happens to a failure that has run out of attempts."""

    def _task(self, retries=0):
        task = MagicMock()
        task.name = 'resume.compile'
        task.request.retries = retries
        producer = MagicMock()
        task.app.producer_or_acquire.return_value.__enter__.return_value = producer

        return task, producer

    def test_a_dead_task_is_published_where_a_human_can_read_it(self):
        from app.infrastructure.queue.tasks import _bury

        task, producer = self._task(retries=2)

        _bury(task, 7, ValueError('undefined control sequence'))

        body = producer.publish.call_args[0][0]
        assert body['resume_id'] == 7
        assert body['task'] == 'resume.compile'
        assert body['attempts'] == 3
        assert 'undefined control sequence' in body['error']

    def test_it_declares_the_queue_it_publishes_to(self):
        # Nothing consumes from it, so no worker declares it, and a message to an
        # exchange with no bound queue is dropped without a word.
        from app.infrastructure.queue.celery_app import DEAD_LETTER_QUEUE
        from app.infrastructure.queue.tasks import _bury

        task, producer = self._task()

        _bury(task, 7, ValueError('x'))

        declared = producer.publish.call_args[1]['declare']
        assert [q.name for q in declared] == [DEAD_LETTER_QUEUE]

    def test_a_burial_that_fails_does_not_mask_the_death(self):
        from app.infrastructure.queue.tasks import _bury

        task, producer = self._task()
        producer.publish.side_effect = ConnectionError('broker went away')

        _bury(task, 7, ValueError('the original failure'))  # must not raise

    def test_the_reason_is_truncated_rather_than_unbounded(self):
        from app.infrastructure.queue.tasks import _bury

        task, producer = self._task()

        _bury(task, 7, ValueError('x' * 5000))

        assert len(producer.publish.call_args[0][0]['error']) <= 500
