"""Sign-ins this server started, waiting for their callback.

In the database rather than in memory for one concrete reason: under gunicorn
the authorization request and the callback can land on different workers, and a
state kept in one process's memory would make every other worker reject a
perfectly good sign-in. The database is the only thing all workers share.

Single use is enforced by the delete rather than by a flag, and here it is one
statement: ``DELETE ... RETURNING *`` finds the attempt and consumes it at the
same time. The SQLite version needed a SELECT, then a DELETE, then a check on
the row count to establish that this caller was the one that won; a delete that
returns what it deleted collapses all three, and there is no window between the
read and the write for a second callback to fit into.

The state is stored as a SHA-256 digest rather than in the clear. The value is
short-lived and low-value, so this is not a big lever -- but anyone holding a
copy of the database would otherwise be able to complete a sign-in that is
currently in flight, and hashing a lookup key costs nothing.

Implements ``LoginAttemptStore``.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from ...domain.models import LoginAttempt
from .postgres import Database


def fingerprint(state: str) -> str:
    """What is stored in place of the state itself."""
    return hashlib.sha256(state.encode('utf-8')).hexdigest()


class PostgresLoginAttemptStore:
    """Short-lived sign-in state, in the application's own database."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def issue(self, attempt: LoginAttempt, ttl_seconds: int) -> None:
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)

        with self._db.connect() as connection:
            # Abandoned attempts are swept here rather than on a timer: this is
            # the only moment the table is written, and there is nothing else in
            # this application that would run a scheduled job.
            connection.execute('DELETE FROM login_attempts WHERE expires_at < now()')
            connection.execute(
                """
                INSERT INTO login_attempts
                    (state_hash, provider, nonce, verifier, redirect_to, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (state_hash) DO UPDATE SET
                    provider    = EXCLUDED.provider,
                    nonce       = EXCLUDED.nonce,
                    verifier    = EXCLUDED.verifier,
                    redirect_to = EXCLUDED.redirect_to,
                    expires_at  = EXCLUDED.expires_at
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

        with self._db.connect() as connection:
            row = connection.execute(
                'DELETE FROM login_attempts WHERE state_hash = %s RETURNING *',
                (fingerprint(state),),
            ).fetchone()

        if row is None:
            return None

        # Expiry is checked after the delete, not instead of it. An attempt that
        # arrives too late is still spent, so a state cannot be retried until it
        # happens to be accepted.
        if row['expires_at'] < datetime.now(UTC):
            return None

        return LoginAttempt(
            state=state,
            provider=row['provider'],
            nonce=row['nonce'],
            verifier=row['verifier'],
            redirect_to=row['redirect_to'],
        )
