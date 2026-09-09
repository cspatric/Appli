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
from uuid import UUID

from psycopg.sql import SQL, Identifier
from psycopg.types.json import Jsonb

from ...domain.models import Created, Resume, ResumeContent, ResumeStatus
from ...domain.resume_templates import template_of
from .postgres import Database, stamp

#: Every read of a resume brings the reading's public name along. A LEFT JOIN
#: rather than a second query per row: the detail page publishes the UUID of the
#: reading a resume was decided from, and the row itself only knows the key.
SELECT_RESUME = (
    'SELECT r.*, j.public_id AS insight_public_id'
    ' FROM resumes r LEFT JOIN job_insights j ON j.id = r.insight_id'
)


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
        template: str | None = None,
        insight_id: int | None = None,
    ) -> Created:
        with self._db.connect() as connection:
            # RETURNING rather than a last-inserted-id lookup: the id comes back
            # from the statement that generated it, so there is no second query
            # and no assumption about which connection ran the first one.
            row = connection.execute(
                """
                INSERT INTO resumes
                    (owner, title, language, status, job_posting, notes, template, insight_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, public_id
                """,
                (
                    owner, title, language, ResumeStatus.RUNNING.value, job_posting, notes,
                    template_of(template).code, insight_id,
                ),
            ).fetchone()

        if row is None:  # pragma: no cover - an INSERT ... RETURNING that returns nothing
            raise RuntimeError('The resume was not created.')

        return Created(id=int(row['id']), public_id=str(row['public_id']))

    def update(self, resume_id: int, **fields: Any) -> None:
        if 'content' in fields:
            content = fields['content']
            fields['content'] = Jsonb(
                content.as_dict() if isinstance(content, ResumeContent) else content
            )

        if isinstance(fields.get('status'), ResumeStatus):
            fields['status'] = fields['status'].value

        # Composed, not interpolated. Every caller passes literal keyword names
        # today, so an f-string would be safe today -- and safe-by-inspection is
        # the kind of safety that lasts until somebody forwards a dictionary
        # from a request body into `**fields`. ``Identifier`` quotes the name,
        # so the worst a hostile column name can do is fail to exist.
        assignments = SQL(', ').join(
            SQL('{} = %s').format(Identifier(column)) for column in fields
        )
        statement = SQL(
            # ``updated_at`` is set by the database's clock, not the caller's.
            # Two processes write these rows and their clocks are not the same
            # clock.
            'UPDATE resumes SET {}, updated_at = now() WHERE id = %s'
        ).format(assignments)

        with self._db.connect() as connection:
            connection.execute(statement, (*fields.values(), resume_id))

    def mark(self, resume_id: int, status: ResumeStatus, *, error: str | None = None) -> None:
        self.update(resume_id, status=status, error=error)

    def find(self, resume_id: int, *, owner: str | None = None) -> Resume | None:
        """One resume by its internal key, or nothing.

        For callers that already hold the key -- the queue, which was handed it
        when the row was made. Anything arriving from a client comes through
        ``find_public`` instead.
        """
        return self._one('r.id = %s', resume_id, owner=owner)

    def find_public(self, public_id: str, *, owner: str | None = None) -> Resume | None:
        """One resume by the id a client knows it as.

        The UUID is parsed before it reaches the query: Postgres raises on a
        malformed uuid literal, and a 500 for a typo in a URL is worse than the
        404 it should be.
        """
        try:
            wanted = UUID(str(public_id))
        except (ValueError, AttributeError, TypeError):
            return None

        return self._one('r.public_id = %s', str(wanted), owner=owner)

    def _one(self, where: str, value: Any, *, owner: str | None) -> Resume | None:
        """One row, scoped.

        The owner is part of the WHERE clause rather than a check on the way
        out. That difference matters: a caller that forgets to compare cannot
        leak a row, and "not yours" and "does not exist" answer identically.
        """
        query = SQL(SELECT_RESUME + ' WHERE {}').format(SQL(where))
        parameters: list[Any] = [value]

        if owner is not None:
            query = SQL('{} AND r.owner = %s').format(query)
            parameters.append(owner)

        with self._db.connect() as connection:
            row = connection.execute(query, parameters).fetchone()

        if row is None:
            return None

        return self._settle(self._to_resume(row))

    def for_insight(self, insight_id: int, *, owner: str | None = None) -> Resume | None:
        """A resume already generated from this reading, if there is one.

        The guard behind "the button is inactive once the résumé exists". A
        second POST carrying the same reading is a double-click, a refreshed tab
        or a retried request, and each of those would spend another credit on a
        decision that was made once.

        Failed rows are skipped on purpose: a generation that did not produce a
        document is exactly the case where asking again is right, and its credit
        has already been refunded.
        """
        with self._db.connect() as connection:
            row = connection.execute(
                SELECT_RESUME
                + ' WHERE r.insight_id = %s AND r.owner IS NOT DISTINCT FROM %s AND r.status <> %s'
                ' ORDER BY r.id DESC LIMIT 1',
                (insight_id, owner, ResumeStatus.FAILED.value),
            ).fetchone()

        return self._to_resume(dict(row)) if row else None

    def latest(self, how_many: int = 20, *, owner: str | None = None) -> list[Resume]:
        query = SELECT_RESUME
        parameters: list[Any] = []

        if owner is not None:
            query += ' WHERE r.owner = %s'
            parameters.append(owner)

        query += ' ORDER BY r.id DESC LIMIT %s'
        parameters.append(how_many)

        with self._db.connect() as connection:
            rows = connection.execute(query, parameters).fetchall()

        return [self._settle(self._to_resume(row)) for row in rows]

    def forget(self, owner: str) -> int:
        """Delete an account's resumes, with the LaTeX and the content in them.

        The rows are the resumes: the PDF on disk is a cache keyed by the stored
        `.tex`, so a row that is gone is a resume that cannot be rebuilt, and
        what is left on disk ages off on its own.
        """
        with self._db.connect() as connection:
            rows = connection.execute(
                'DELETE FROM resumes WHERE owner = %s RETURNING id', (owner,)
            ).fetchall()

        return len(rows)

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
            public_id=str(row['public_id']),
            owner=row['owner'],
            title=row['title'],
            language=row['language'],
            status=status,
            job_posting=row['job_posting'],
            notes=row['notes'],
            content=ResumeContent.from_dict(stored),
            latex=row['latex'],
            template=template_of(row.get('template')).code,
            insight_id=row.get('insight_id'),
            insight_public_id=str(row.get('insight_public_id') or '') or None,
            token=row['token'],
            error=row['error'],
            created_at=stamp(row['created_at']),
            updated_at=stamp(row['updated_at']),
        )
