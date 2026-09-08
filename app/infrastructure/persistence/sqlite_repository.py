"""Where generated resumes live.

It keeps the job posting next to the result on purpose: six months later, the
thing that explains a resume's choices is the posting that prompted it, and
without it you are left with a PDF and no context. It also keeps the ``.tex``,
which is what allows recompiling without spending another model call.

SQLite is enough because writes are rare (one per generation) and never truly
concurrent. WAL is on because the generating thread writes while the page reads
the state; without it the reader would hit ``database is locked`` at the worst
moment.

Implements ``ResumeRepository`` -- both the reader and the writer halves.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...domain.models import Resume, ResumeContent, ResumeStatus

TABLE = """
CREATE TABLE IF NOT EXISTS resumes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    owner       TEXT,
    title       TEXT    NOT NULL,
    language    TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'running',
    job_posting TEXT    NOT NULL,
    notes       TEXT,
    content     TEXT    NOT NULL DEFAULT '{}',
    latex       TEXT    NOT NULL DEFAULT '',
    token       TEXT,
    error       TEXT,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);
"""

#: Created after the late columns, never with the table. An index naming a column
#: that an older database has not been given yet fails the whole script, and the
#: application would not start against a database created before ``owner``
#: existed -- which is precisely the case this migration is here to handle.
INDEXES = """
CREATE INDEX IF NOT EXISTS resumes_by_date ON resumes (created_at DESC);
CREATE INDEX IF NOT EXISTS resumes_by_owner ON resumes (owner, created_at DESC);
"""

#: Columns added after the table first shipped. SQLite has no ``ADD COLUMN IF
#: NOT EXISTS``, and a table created before ``owner`` existed will not be
#: recreated by ``CREATE TABLE IF NOT EXISTS`` -- so the missing ones are added
#: on startup. One dictionary is cheaper than a migration tool for a schema this
#: size, and it keeps an existing database from having to be thrown away.
LATE_COLUMNS = {'owner': 'TEXT'}


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


class SqliteResumeRepository:
    """Resume storage on SQLite."""

    def __init__(self, database: Path, running_timeout: int) -> None:
        self._database = database
        self._running_timeout = running_timeout

        database.parent.mkdir(parents=True, exist_ok=True)

        with self._open() as connection:
            connection.executescript(TABLE)
            self._add_missing_columns(connection)
            connection.executescript(INDEXES)

    @staticmethod
    def _add_missing_columns(connection: sqlite3.Connection) -> None:
        present = {row['name'] for row in connection.execute('PRAGMA table_info(resumes)')}

        for column, kind in LATE_COLUMNS.items():
            if column not in present:
                connection.execute(f'ALTER TABLE resumes ADD COLUMN {column} {kind}')  # noqa: S608

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        """Open, commit on a clean exit, and always close."""
        # A connection per operation rather than one shared: sqlite3 ties a
        # connection to the thread that created it, and here the writer is the
        # background thread while the reader is the request.
        connection = sqlite3.connect(self._database, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA busy_timeout=15000')

        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def create(
        self,
        *,
        title: str,
        language: str,
        job_posting: str,
        notes: str | None,
        owner: str | None = None,
    ) -> int:
        stamp = utc_now()

        with self._open() as connection:
            cursor = connection.execute(
                """
                INSERT INTO resumes
                    (owner, title, language, status, job_posting, notes, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (owner, title, language, ResumeStatus.RUNNING.value, job_posting, notes, stamp, stamp),
            )
            # Read inside the block: the attribute belongs to a cursor whose
            # connection is closed on the way out.
            return int(cursor.lastrowid or 0)

    def update(self, resume_id: int, **fields: Any) -> None:
        if 'content' in fields:
            content = fields['content']
            fields['content'] = json.dumps(
                content.as_dict() if isinstance(content, ResumeContent) else content,
                ensure_ascii=False,
            )

        if isinstance(fields.get('status'), ResumeStatus):
            fields['status'] = fields['status'].value

        fields['updated_at'] = utc_now()
        assignments = ', '.join(f'{column} = ?' for column in fields)

        with self._open() as connection:
            connection.execute(
                f'UPDATE resumes SET {assignments} WHERE id = ?',  # noqa: S608 - columns come from code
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
        query = 'SELECT * FROM resumes WHERE id = ?'
        parameters: list[Any] = [resume_id]

        if owner is not None:
            query += ' AND owner = ?'
            parameters.append(owner)

        with self._open() as connection:
            row = connection.execute(query, parameters).fetchone()

        if row is None:
            return None

        return self._settle(self._to_resume(row))

    def latest(self, how_many: int = 20, *, owner: str | None = None) -> list[Resume]:
        query = 'SELECT * FROM resumes'
        parameters: list[Any] = []

        if owner is not None:
            query += ' WHERE owner = ?'
            parameters.append(owner)

        query += ' ORDER BY id DESC LIMIT ?'
        parameters.append(how_many)

        with self._open() as connection:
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
    def _to_resume(row: sqlite3.Row) -> Resume:
        try:
            stored = json.loads(row['content'] or '{}')
        except ValueError:
            stored = {}

        try:
            status = ResumeStatus(row['status'])
        except ValueError:
            status = ResumeStatus.FAILED

        return Resume(
            id=row['id'],
            owner=row['owner'] if 'owner' in row.keys() else None,  # noqa: SIM118 - sqlite3.Row
            title=row['title'],
            language=row['language'],
            status=status,
            job_posting=row['job_posting'],
            notes=row['notes'],
            content=ResumeContent.from_dict(stored if isinstance(stored, dict) else {}),
            latex=row['latex'],
            token=row['token'],
            error=row['error'],
            created_at=row['created_at'],
            updated_at=row['updated_at'],
        )
