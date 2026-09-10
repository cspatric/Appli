"""The two Celery tasks, run through Celery rather than called as functions.

Eager mode executes the task body in-process, with a real ``self.request``, so
the retry path is the actual one: ``self.retry`` raises ``Retry`` here exactly as
it schedules a redelivery in a worker. What is stubbed is the services container,
because these tests are about the task's decisions, not about generating a resume.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from celery.exceptions import Retry, SoftTimeLimitExceeded

from app.domain.errors import AllProvidersFailed, CompilerMissing
from app.infrastructure.queue import tasks
from app.infrastructure.queue.celery_app import celery_app


@pytest.fixture
def eager():
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = False

    yield celery_app

    celery_app.conf.task_always_eager = False


@pytest.fixture
def services(monkeypatch):
    """A stand-in container whose generator and settings a test can steer."""
    container = MagicMock()
    container.settings.task_max_retries = 3
    container.generator.choose_content.return_value = True
    container.generator.compile.return_value = True
    monkeypatch.setattr(tasks, 'build_services', lambda: container)
    # The container is memoised for the life of the process now, so a test that
    # did not clear it would be steering whichever one ran first.
    tasks.forget_services()
    monkeypatch.setattr(tasks, '_services', None, raising=False)

    # The burial talks to a broker; these tests are not about that.
    buried = MagicMock()
    monkeypatch.setattr(tasks, '_bury', buried)
    container.buried = buried

    return container


class TestChooseContent:
    def test_it_asks_the_use_case_and_chains_the_compilation(self, eager, services, monkeypatch):
        # Chained by the task rather than the caller: whoever asked for a resume
        # asked for a PDF, not a .tex.
        chained = MagicMock()
        monkeypatch.setattr(tasks.compile_resume, 'delay', chained)

        result = tasks.choose_content.delay(7).get()

        services.generator.choose_content.assert_called_once_with(7)
        chained.assert_called_once_with(7)
        assert result == {'resume_id': 7, 'called_a_model': True}

    def test_a_redelivery_reports_that_it_called_nobody(self, eager, services, monkeypatch):
        monkeypatch.setattr(tasks.compile_resume, 'delay', MagicMock())
        services.generator.choose_content.return_value = False

        assert tasks.choose_content.delay(7).get()['called_a_model'] is False

    def test_a_bad_minute_is_retried_rather_than_failed(self, eager, services, monkeypatch):
        monkeypatch.setattr(tasks.compile_resume, 'delay', MagicMock())
        services.generator.choose_content.side_effect = AllProvidersFailed('everyone answered 503')

        with pytest.raises(Retry):
            tasks.choose_content.apply(args=[7], throw=True)

        # Nothing recorded yet: the record is only marked failed once the
        # attempts are gone, so the page keeps saying "working" meanwhile.
        services.generator.fail.assert_not_called()

    def test_a_bad_request_is_not_retried_at_all(self, eager, services, monkeypatch):
        # Three models already had a turn at the same schema.
        monkeypatch.setattr(tasks.compile_resume, 'delay', MagicMock())
        services.generator.choose_content.side_effect = CompilerMissing('no LaTeX here')

        with pytest.raises(CompilerMissing):
            tasks.choose_content.apply(args=[7], throw=True)

        services.generator.fail.assert_called_once()
        services.buried.assert_called_once()

    def test_when_the_attempts_run_out_the_record_gets_the_reason(self, eager, services, monkeypatch):
        monkeypatch.setattr(tasks.compile_resume, 'delay', MagicMock())
        services.generator.choose_content.side_effect = AllProvidersFailed('still 503')
        # retries == max_retries means there are no attempts left.
        with pytest.raises(AllProvidersFailed):
            tasks.choose_content.apply(args=[7], throw=True, retries=3)

        services.generator.fail.assert_called_once()
        services.buried.assert_called_once()

    def test_a_soft_time_limit_counts_as_a_bad_minute(self, eager, services, monkeypatch):
        monkeypatch.setattr(tasks.compile_resume, 'delay', MagicMock())
        services.generator.choose_content.side_effect = SoftTimeLimitExceeded()

        with pytest.raises(Retry):
            tasks.choose_content.apply(args=[7], throw=True)

    def test_a_failed_step_does_not_chain_the_next_one(self, eager, services, monkeypatch):
        chained = MagicMock()
        monkeypatch.setattr(tasks.compile_resume, 'delay', chained)
        services.generator.choose_content.side_effect = CompilerMissing('no LaTeX')

        with pytest.raises(CompilerMissing):
            tasks.choose_content.apply(args=[7], throw=True)

        chained.assert_not_called()


class TestCompileResume:
    def test_it_compiles_and_says_so(self, eager, services):
        assert tasks.compile_resume.delay(7).get() == {'resume_id': 7, 'compiled': True}

    def test_a_pdf_that_already_exists_is_not_recompiled(self, eager, services):
        services.generator.compile.return_value = False

        assert tasks.compile_resume.delay(7).get()['compiled'] is False

    def test_a_compilation_that_ran_out_of_time_is_worth_another_go(self, eager, services):
        from app.domain.errors import CompilationTimedOut

        services.generator.compile.side_effect = CompilationTimedOut('the machine was busy')

        with pytest.raises(Retry):
            tasks.compile_resume.apply(args=[7], throw=True)

    def test_a_document_that_will_never_compile_is_not(self, eager, services):
        from app.domain.errors import CompilationFailed

        services.generator.compile.side_effect = CompilationFailed('undefined control sequence')

        with pytest.raises(CompilationFailed):
            tasks.compile_resume.apply(args=[7], throw=True)

        services.generator.fail.assert_called_once()


class TestTheContainerIsBuiltOncePerProcess:
    """The line that used to put a ceiling on the whole application.

    ``build_services`` opens a connection pool, seeds two tables and -- with
    ``MIGRATE_ON_BOOT`` on, which is how production runs -- takes
    ``pg_advisory_lock`` on one constant key to run Alembic to head. Called per
    task, that lock serialised every message in every worker: measured at ~245ms
    each, eight concurrent set-ups took 3.5s of wall clock to do 8 x 245ms of
    work, and adding workers could not widen it because the key is global.

    So this is not a test about speed. It is a test about a lock, and the only
    thing that keeps it honest is counting the calls.
    """

    def test_two_tasks_in_a_row_build_it_once(self, eager, monkeypatch):
        builds = 0

        def build():
            nonlocal builds
            builds += 1
            container = MagicMock()
            container.settings.task_max_retries = 3
            container.generator.choose_content.return_value = True
            container.generator.compile.return_value = True

            return container

        monkeypatch.setattr(tasks, 'build_services', build)
        monkeypatch.setattr(tasks.compile_resume, 'delay', MagicMock())
        tasks.forget_services()

        tasks.choose_content.delay(1).get()
        tasks.choose_content.delay(2).get()
        tasks.compile_resume.delay(3).get()

        assert builds == 1, 'the container is being rebuilt per message again'

    def test_and_the_worker_builds_it_before_the_first_message(self, monkeypatch):
        # At boot, where nobody is waiting -- rather than inside the first
        # generation after a deploy, where somebody is.
        built = MagicMock(return_value=MagicMock())
        monkeypatch.setattr(tasks, 'build_services', built)
        tasks.forget_services()

        tasks._warm_services()

        built.assert_called_once()

    def test_a_database_that_is_not_up_yet_does_not_kill_the_worker(self, monkeypatch):
        """A compose stack starts these together; refusing would be a crash loop."""
        def refuse():
            raise ConnectionError('the database is still starting')

        monkeypatch.setattr(tasks, 'build_services', refuse)
        tasks.forget_services()

        tasks._warm_services()

        assert tasks._services is None, 'a failed warm-up must not be cached'
