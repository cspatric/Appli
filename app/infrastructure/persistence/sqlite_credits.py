"""The credit ledger.

Append-only, and the balance is a `SUM` over it. A stored balance would be one
number that can disagree with its own history, and reconciling the two is a job
nobody wants at the moment a customer is asking where their credits went. At this
volume — a few hundred rows per account, ever — the sum costs nothing.

The refusal to overdraw is the interesting part. Two requests arriving together
would both read a balance of one and both spend it, so the balance is read and
the row written **inside one transaction**, and SQLite's write lock is what makes
the second one wait and then see the first. Getting this wrong gives away free
generations to whoever clicks twice.

Implements ``CreditLedger``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ...domain.errors import InsufficientCredits
from ...domain.models import CreditEntry, CreditReason

SCHEMA = """
CREATE TABLE IF NOT EXISTS credit_entries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner      TEXT    NOT NULL,
    amount     INTEGER NOT NULL,
    reason     TEXT    NOT NULL,
    note       TEXT    NOT NULL DEFAULT '',
    resume_id  INTEGER,
    created_at TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS credit_entries_by_owner ON credit_entries (owner, id DESC);

-- One spend and at most one refund per resume. The refund path can be reached
-- twice — a retried task, a person hitting the endpoint again — and paying
-- somebody back twice is the same bug as charging them twice, in reverse.
CREATE UNIQUE INDEX IF NOT EXISTS credit_entries_one_per_resume
    ON credit_entries (resume_id, reason) WHERE resume_id IS NOT NULL;
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


class SqliteCreditLedger:
    """Credits, as a list of movements nobody can rewrite."""

    def __init__(self, database: Path) -> None:
        self._database = database

        database.parent.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    def _create_schema(self) -> None:
        """On its own connection, outside the transaction discipline below.

        ``executescript`` commits implicitly before it runs, which would end the
        transaction ``_open`` had just begun and leave its COMMIT with nothing to
        commit.
        """
        connection = sqlite3.connect(self._database, timeout=15)

        try:
            connection.executescript(SCHEMA)
            connection.commit()
        finally:
            connection.close()

    @contextmanager
    def _open(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._database, timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA busy_timeout=15000')

        # BEGIN IMMEDIATE takes the write lock up front. Without it, two spends
        # both read the balance under a shared lock and only collide when they
        # try to write — by which point both have decided they could afford it.
        connection.execute('BEGIN IMMEDIATE' if immediate else 'BEGIN')

        try:
            yield connection
            connection.execute('COMMIT')
        except BaseException:
            connection.execute('ROLLBACK')
            raise
        finally:
            connection.close()

    def balance(self, owner: str) -> int:
        with self._open() as connection:
            return self._balance(connection, owner)

    @staticmethod
    def _balance(connection: sqlite3.Connection, owner: str) -> int:
        row = connection.execute(
            'SELECT COALESCE(SUM(amount), 0) AS total FROM credit_entries WHERE owner = ?', (owner,)
        ).fetchone()

        return int(row['total'])

    def grant(self, owner: str, amount: int, reason: CreditReason, note: str = '') -> int:
        if amount <= 0:
            raise ValueError('A grant adds credits; use spend to take them.')

        with self._open(immediate=True) as connection:
            self._write(connection, owner, amount, reason, note, None)

            return self._balance(connection, owner)

    def spend(self, owner: str, resume_id: int, amount: int = 1) -> int:
        with self._open(immediate=True) as connection:
            current = self._balance(connection, owner)

            if current < amount:
                raise InsufficientCredits(balance=current, needed=amount)

            self._write(
                connection, owner, -amount, CreditReason.GENERATION, 'Geração de currículo', resume_id
            )

            return current - amount

    def refund(self, owner: str, resume_id: int, note: str = '') -> int:
        """Give back what a generation took, at most once.

        The unique index does the deduplicating, and the exception it raises is
        the answer rather than a problem: a second refund attempt means the first
        one already happened.
        """
        with self._open(immediate=True) as connection:
            spent = connection.execute(
                'SELECT amount FROM credit_entries WHERE resume_id = ? AND reason = ?',
                (resume_id, CreditReason.GENERATION.value),
            ).fetchone()

            if spent is None:
                return self._balance(connection, owner)

            try:
                self._write(
                    connection, owner, -int(spent['amount']), CreditReason.REFUND,
                    note or 'Geração falhou', resume_id,
                )
            except sqlite3.IntegrityError:
                return self._balance(connection, owner)

            return self._balance(connection, owner)

    def history(self, owner: str, limit: int = 50) -> list[CreditEntry]:
        with self._open() as connection:
            rows = connection.execute(
                'SELECT * FROM credit_entries WHERE owner = ? ORDER BY id DESC LIMIT ?',
                (owner, max(1, min(limit, 200))),
            ).fetchall()

        return [
            CreditEntry(
                id=row['id'],
                owner=row['owner'],
                amount=row['amount'],
                reason=CreditReason(row['reason']),
                note=row['note'],
                resume_id=row['resume_id'],
                created_at=row['created_at'],
            )
            for row in rows
        ]

    def has_been_welcomed(self, owner: str) -> bool:
        with self._open() as connection:
            row = connection.execute(
                'SELECT 1 FROM credit_entries WHERE owner = ? AND reason = ? LIMIT 1',
                (owner, CreditReason.WELCOME.value),
            ).fetchone()

        return row is not None

    @staticmethod
    def _write(
        connection: sqlite3.Connection,
        owner: str,
        amount: int,
        reason: CreditReason,
        note: str,
        resume_id: int | None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO credit_entries (owner, amount, reason, note, resume_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (owner, amount, reason.value, note, resume_id, utc_now()),
        )
