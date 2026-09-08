"""Sign-ins this server started, waiting for their callback.

SQLite rather than memory for one concrete reason: under gunicorn the
authorization request and the callback can land on different workers, and a
state kept in one process's memory would make every other worker reject a
perfectly good sign-in. The database is the only thing all workers share.

Single use is enforced by the delete, not by a flag: ``DELETE ... WHERE
state_hash=?`` reports how many rows it removed, so finding and consuming the
attempt is one atomic step and two callbacks racing on the same state cannot both
win.

The state is stored as a SHA-256 digest rather than in the clear. The value is
short-lived and low-value, so this is not a big lever -- but anyone holding a copy
of the database file would otherwise be able to complete a sign-in that is
currently in flight, and hashing a lookup key costs nothing.

Implements ``LoginAttemptStore``.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ...domain.models import LoginAttempt

SCHEMA = """
CREATE TABLE IF NOT EXISTS login_attempts (
    state_hash  TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,
    nonce       TEXT NOT NULL,
    verifier    TEXT NOT NULL,
    redirect_to TEXT NOT NULL DEFAULT '/',
    expires_at  TEXT NOT NULL
);
"""


def fingerprint(state: str) -> str:
    """What is stored in place of the state itself."""
    return hashlib.sha256(state.encode('utf-8')).hexdigest()


class SqliteLoginAttemptStore:
    """Short-lived sign-in state, in the application's own database."""

    def __init__(self, database: Path) -> None:
        self._database = database

        database.parent.mkdir(parents=True, exist_ok=True)

        with self._open() as connection:
            # An earlier version keyed this table on the state itself. The rows
            # are worthless after ten minutes, so the old table is dropped rather
            # than migrated -- the cost is that a sign-in in flight during the
            # upgrade has to be started again.
            columns = {row['name'] for row in connection.execute('PRAGMA table_info(login_attempts)')}

            if columns and 'state_hash' not in columns:
                connection.execute('DROP TABLE login_attempts')

            connection.executescript(SCHEMA)

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._database, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA busy_timeout=15000')

        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def issue(self, attempt: LoginAttempt, ttl_seconds: int) -> None:
        expires_at = (datetime.now(UTC) + timedelta(seconds=ttl_seconds)).isoformat()

        with self._open() as connection:
            # Abandoned attempts are swept here rather than on a timer: this is
            # the only moment the table is written, and there is nothing else in
            # this application that would run a scheduled job.
            connection.execute(
                'DELETE FROM login_attempts WHERE expires_at < ?',
                (datetime.now(UTC).isoformat(),),
            )
            connection.execute(
                """
                INSERT OR REPLACE INTO login_attempts
                    (state_hash, provider, nonce, verifier, redirect_to, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    fingerprint(attempt.state),
                    attempt.provider,
                    attempt.nonce,
                    attempt.verifier,
                    attempt.redirect_to,
                    expires_at,
                ),
            )

    def consume(self, state: str) -> LoginAttempt | None:
        if not state:
            return None

        digest = fingerprint(state)

        with self._open() as connection:
            row = connection.execute(
                'SELECT * FROM login_attempts WHERE state_hash = ?', (digest,)
            ).fetchone()

            if row is None:
                return None

            # The delete is what makes it single use, and its row count is what
            # makes the check atomic: a second caller finds nothing to remove.
            removed = connection.execute(
                'DELETE FROM login_attempts WHERE state_hash = ?', (digest,)
            ).rowcount

        if removed != 1:
            return None

        if datetime.fromisoformat(row['expires_at']) < datetime.now(UTC):
            return None

        return LoginAttempt(
            state=state,
            provider=row['provider'],
            nonce=row['nonce'],
            verifier=row['verifier'],
            redirect_to=row['redirect_to'],
        )
