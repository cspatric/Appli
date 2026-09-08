"""Where generated resumes live.

It keeps the job posting next to the result on purpose: six months later, the
thing that explains a resume's choices is the posting that prompted it, and
without it you are left with a PDF and no context. It also keeps the ``.tex``,
which is what allows recompiling without spending another model call.

Two processes write here -- the API creates the record and charges for it, a
Celery worker fills in the content -- and that is what SQLite was never
comfortable with. It serialises at the file, which is why the old version needed
WAL and a busy timeout to stop answering "database is locked" mid-generation.
Postgres locks the row.

``content`` is ``jsonb`` rather than a serialised string. The dictionary goes in
as a dictionary and comes back as one, so the two ``json.dumps``/``json.loads``
pairs this module used to carry -- including the ``except ValueError`` that
existed because a text column can hold something that is not JSON -- are gone.

Implements ``ResumeRepository`` -- both the reader and the writer halves.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from ...domain.models import Resume, ResumeContent, ResumeStatus
from .postgres import Database, stamp


class PostgresResumeRepository:
    """Resume storage on Postgres."""

    def __init__(self, database: Database, running_timeout: int) -> None:
        self._db = database
        self._running_timeout = running_timeout

    def create(
        self,
        *,
        title: str,
        language: str,
        job_posting: str,
        notes: str | None,
        owner: str | None = None,
    ) -> int:
        with self._db.connect() as connection:
            # RETURNING rather than a last-inserted-id lookup: the id comes back
            # from the statement that generated it, so there is no second query
            # and no assumption about which connection ran the first one.
            row = connection.execute(
                """
                INSERT INTO resumes (owner, title, language, status, job_posting, notes)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (owner, title, language, ResumeStatus.RUNNING.value, job_posting, notes),
            ).fetchone()

        return int(row['id']) if row else 0

    def update(self, resume_id: int, **fields: Any) -> None:
        if 'content' in fields:
            content = fields['content']
            fields['content'] = Jsonb(
                content.as_dict() if isinstance(content, ResumeContent) else content
            )

        if isinstance(fields.get('status'), ResumeStatus):
            fields['status'] = fields['status'].value

        assignments = ', '.join(f'{column} = %s' for column in fields)

        with self._db.connect() as connection:
            connection.execute(
                # ``updated_at`` is set by the database's clock, not the
                # caller's. Two processes write these rows and their clocks are
                # not the same clock.
                f'UPDATE resumes SET {assignments}, updated_at = now() WHERE id = %s',  # noqa: S608
                (*fields.values(), resume_id),
            )

    def mark(self, resume_id: int, status: ResumeStatus, *, error: str | None = None) -> None:
        self.update(resume_id, status=status, error=error)

    def find(self, resume_id: int, *, owner: str | None = None) -> Resume | None:
        """One resume, or nothing.

        The owner is part of the WHERE clause rather than a check on the way
        out. That difference matters: a caller that forgets to compare cannot
        leak a row, and "not yours" and "does not exist" answer identically,
        which is what keeps ids from being enumerable.
        """
        query = 'SELECT * FROM resumes WHERE id = %s'
        parameters: list[Any] = [resume_id]

        if owner is not None:
            query += ' AND owner = %s'
            parameters.append(owner)

        with self._db.connect() as connection:
            row = connection.execute(query, parameters).fetchone()

        if row is None:
            return None

        return self._settle(self._to_resume(row))

    def latest(self, how_many: int = 20, *, owner: str | None = None) -> list[Resume]:
        query = 'SELECT * FROM resumes'
        parameters: list[Any] = []

        if owner is not None:
            query += ' WHERE owner = %s'
            parameters.append(owner)

        query += ' ORDER BY id DESC LIMIT %s'
        parameters.append(how_many)

        with self._db.connect() as connection:
            rows = connection.execute(query, parameters).fetchall()

        return [self._settle(self._to_resume(row)) for row in rows]

    def _settle(self, resume: Resume) -> Resume:
        """Fail whatever was orphaned, and say why.

        A restart drops the thread that was mid-flight. With nobody left to write
        the outcome the record would sit in ``running`` forever and the page would
        wait on work that no longer exists.
        """
        if not resume.is_orphaned(self._running_timeout):
            return resume

        resume.status = ResumeStatus.FAILED
        resume.error = 'The generation was interrupted before it finished. Try again.'

        self.mark(resume.id, resume.status, error=resume.error)

        return resume

    @staticmethod
    def _to_resume(row: dict[str, Any]) -> Resume:
        stored = row['content'] if isinstance(row['content'], dict) else {}

        try:
            status = ResumeStatus(row['status'])
        except ValueError:
            status = ResumeStatus.FAILED

        return Resume(
            id=row['id'],
            owner=row['owner'],
            title=row['title'],
            language=row['language'],
            status=status,
            job_posting=row['job_posting'],
            notes=row['notes'],
            content=ResumeContent.from_dict(stored),
            latex=row['latex'],
            token=row['token'],
            error=row['error'],
            created_at=stamp(row['created_at']),
            updated_at=stamp(row['updated_at']),
        )
