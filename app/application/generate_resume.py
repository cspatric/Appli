"""The use case: from the text of a posting to a PDF on disk.

This is the only place that knows the order of the steps, and it knows nothing
about how any of them work. Every collaborator is a port -- the selector, the
renderer, the compiler, the repository -- so the same use case runs behind the
web page, behind the MCP server, inside the evaluation suite, and inside a Celery
worker.

**It is split into two halves on purpose, and each is idempotent.**

The expensive half (calling a model) and the slow half (compiling LaTeX) are
separate methods, so a queue can run them as separate tasks with separate retry
rules, and so that a redelivery does not repeat work that already succeeded. That
second property is what makes at-least-once delivery affordable here: with
``acks_late``, a broker reissues a task whose worker died, and without these
guards a crash between "the model answered" and "the message was acknowledged"
would buy the same resume twice.

The guards are cheap because the state is already in the database: content that
exists means the model already answered, and a PDF on disk means the compiler
already ran.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from ..domain.errors import ResumeError
from ..domain.models import Resume, ResumeContent, ResumeStatus
from ..domain.ports import ContentSelector, DocumentCompiler, DocumentRenderer, ResumeRepository

log = logging.getLogger(__name__)

MAX_TITLE_LENGTH = 200
MAX_ERROR_LENGTH = 1000


class GenerateResume:
    """Runs one generation to completion, whatever the outcome."""

    def __init__(
        self,
        repository: ResumeRepository,
        selector: ContentSelector,
        renderer: DocumentRenderer,
        compiler: DocumentCompiler,
        on_failure: Callable[[int, BaseException], None] | None = None,
        on_content: Callable[[Resume], None] | None = None,
        on_translate: Callable[[Resume, ResumeContent], None] | None = None,
    ) -> None:
        self._repository = repository
        self._selector = selector
        self._renderer = renderer
        self._compiler = compiler
        # Somebody upstream may need to know a generation died -- to refund the
        # credit it was charged, today. A callback rather than a port, because
        # this use case has no business knowing what a resume costs.
        self._on_failure = on_failure or (lambda resume_id, failure: None)
        # And the mirror of it: a posting that was answered is worth
        # remembering, so the next similar one arrives with a precedent. Also a
        # callback, for the same reason -- this use case has no business knowing
        # that a vector store exists.
        self._on_content = on_content or (lambda resume: None)
        # And the other mirror: the finished resume said again in the languages
        # it was not written in. A callback for the same reason as the other
        # two — this use case has no business knowing that a translator exists,
        # and a translation that fails must not fail a resume that did not.
        self._on_translate = on_translate or (lambda resume, content: None)

    def execute(self, resume_id: int) -> None:
        """Both halves, in order, with failures recorded rather than raised.

        This is the shape the synchronous and threaded paths want: nothing
        upstream of them can act on an exception, so an unhandled one would only
        become a stack trace in a log with the record left mid-flight.
        """
        try:
            self.choose_content(resume_id)
            self.compile(resume_id)
        except ResumeError as failure:
            self._fail(resume_id, failure)
        except Exception as failure:  # noqa: BLE001 - the failure belongs to the record, not the process
            log.exception('Resume %s failed', resume_id)
            self._fail(resume_id, failure)

    def choose_content(self, resume_id: int) -> bool:
        """Ask the model what goes in, and store it. The expensive half.

        Returns whether it did any work: ``False`` means the content was already
        there, which is what a redelivered task sees. Saving before compiling is
        deliberate -- if the model answered and only the compilation failed, the
        answer is still bought and paid for.
        """
        resume = self._repository.find(resume_id)

        if resume is None:
            return False

        if self._already_chosen(resume):
            log.info('Resume %s already has content; not calling a model again', resume_id)

            return False

        content = self._selector.select(
            resume.job_posting,
            resume.language,
            resume.notes,
            owner=resume.owner,
            resume_id=resume_id,
        )
        latex = self._renderer.render(content, resume.language, resume.template, resume.owner)

        self._repository.update(
            resume_id,
            title=(content.title or resume.title)[:MAX_TITLE_LENGTH],
            content=content,
            latex=latex,
        )

        # After the save, never before: a posting is only worth remembering once
        # the answer to it is durable, and this must not be able to fail a
        # generation that has already succeeded.
        try:
            self._on_content(resume)
        except Exception:  # noqa: BLE001 - bookkeeping, not the deliverable
            log.exception('The content hook for resume %s raised', resume_id)

        # Same rule, same reason: the resume is finished and stored before
        # anything is said again in another language, and a translator that
        # cannot be reached leaves a resume in one language rather than none.
        try:
            self._on_translate(resume, content)
        except Exception:  # noqa: BLE001 - a nicety, not the deliverable
            log.exception('Translating resume %s raised', resume_id)

        return True

    def compile(self, resume_id: int) -> bool:
        """Turn the stored LaTeX into a PDF. The slow half.

        Returns whether it compiled. A resume whose PDF is still on disk is left
        alone: recompiling would produce an identical file, because the model was
        never part of this step.
        """
        resume = self._repository.find(resume_id)

        if resume is None:
            return False

        if resume.token and self._compiler.find_pdf(resume.token) is not None:
            log.info('Resume %s already has a PDF on disk', resume_id)
            self._repository.update(resume_id, status=ResumeStatus.READY, error=None)

            return False

        if not resume.latex.strip():
            raise ResumeError('There is no LaTeX to compile; the content step has not run.')

        pdf = self._compiler.compile(resume.latex)

        self._repository.update(resume_id, token=pdf.parent.name, status=ResumeStatus.READY, error=None)

        return True

    def fail(self, resume_id: int, failure: BaseException) -> None:
        """Record a failure raised elsewhere -- a task that ran out of retries."""
        self._fail(resume_id, failure)

    @staticmethod
    def _already_chosen(resume: Resume) -> bool:
        # Content with a summary means a model answered and was paid for. That is
        # the whole of the idempotency check, and it is why the save happens
        # before the compilation rather than after both.
        return bool(resume.content.summary.strip())

    def _fail(self, resume_id: int, failure: BaseException) -> None:
        self._repository.mark(resume_id, ResumeStatus.FAILED, error=str(failure)[:MAX_ERROR_LENGTH])

        try:
            self._on_failure(resume_id, failure)
        except Exception:  # noqa: BLE001 - a refund that fails must not hide the failure it followed
            log.exception('The failure hook for resume %s raised', resume_id)
