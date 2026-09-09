"""The credit ledger.

Append-only, and the balance is a ``SUM`` over it. A stored balance would be one
number that can disagree with its own history, and reconciling the two is a job
nobody wants at the moment a customer is asking where their credits went. At
this volume -- a few hundred rows per account, ever -- the sum costs nothing.

The refusal to overdraw is the interesting part. Two requests arriving together
would both read a balance of one and both spend it, so the balance is read and
the row written inside one transaction that holds an advisory lock on the owner.
Under SQLite this was ``BEGIN IMMEDIATE``, which took the write lock on the whole
database: correct, and it made every unrelated write in the application queue
behind a credit spend. The lock here is on the account, so two people spending
their own credits no longer wait on each other.

Implements ``CreditLedger``.
"""

from __future__ import annotations

from psycopg import Connection
from psycopg.rows import DictRow

from ...domain.errors import InsufficientCredits
from ...domain.models import CreditEntry, CreditReason
from .postgres import Database, stamp


class PostgresCreditLedger:
    """Credits, as a list of movements nobody can rewrite."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def balance(self, owner: str) -> int:
        with self._db.connect() as connection:
            return self._balance(connection, owner)

    @staticmethod
    def _balance(connection: Connection[DictRow], owner: str) -> int:
        row = connection.execute(
            'SELECT COALESCE(SUM(amount), 0) AS total FROM credit_entries WHERE owner = %s',
            (owner,),
        ).fetchone()

        return int(row['total']) if row else 0

    def grant(self, owner: str, amount: int, reason: CreditReason, note: str = '') -> int:
        if amount <= 0:
            raise ValueError('A grant adds credits; use spend to take them.')

        with self._db.locked(owner) as connection:
            self._write(connection, owner, amount, reason, note, None)

            return self._balance(connection, owner)

    def spend(self, owner: str, resume_id: int, amount: int = 1) -> int:
        with self._db.locked(owner) as connection:
            current = self._balance(connection, owner)

            if current < amount:
                raise InsufficientCredits(balance=current, needed=amount)

            self._write(
                connection, owner, -amount, CreditReason.GENERATION, 'Resume generation', resume_id
            )

            return current - amount

    def refund(self, owner: str, resume_id: int, note: str = '') -> int:
        """Give back what a generation took, at most once.

        ``ON CONFLICT DO NOTHING`` names the partial unique index, so a second
        refund is a write that lands on nothing rather than an error to catch.
        That difference is not cosmetic in Postgres: a raised integrity error
        aborts the transaction, and the balance this method still has to return
        could not be read on the same connection afterwards.
        """
        with self._db.locked(owner) as connection:
            spent = connection.execute(
                'SELECT amount FROM credit_entries WHERE resume_id = %s AND reason = %s',
                (resume_id, CreditReason.GENERATION.value),
            ).fetchone()

            if spent is None:
                return self._balance(connection, owner)

            self._write(
                connection, owner, -int(spent['amount']), CreditReason.REFUND,
                note or 'Geração falhou', resume_id,
            )

            return self._balance(connection, owner)

    def history(self, owner: str, limit: int = 50) -> list[CreditEntry]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT * FROM credit_entries WHERE owner = %s ORDER BY id DESC LIMIT %s',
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
                created_at=stamp(row['created_at']),
            )
            for row in rows
        ]

    def has_been_welcomed(self, owner: str) -> bool:
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT 1 FROM credit_entries WHERE owner = %s AND reason = %s LIMIT 1',
                (owner, CreditReason.WELCOME.value),
            ).fetchone()

        return row is not None

    def forget(self, owner: str) -> int:
        """Delete an account's movements. The balance is the sum of them, so it goes too."""
        with self._db.connect() as connection:
            rows = connection.execute(
                'DELETE FROM credit_entries WHERE owner = %s RETURNING id', (owner,)
            ).fetchall()

        return len(rows)

    @staticmethod
    def _write(
        connection: Connection[DictRow],
        owner: str,
        amount: int,
        reason: CreditReason,
        note: str,
        resume_id: int | None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO credit_entries (owner, amount, reason, note, resume_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (resume_id, reason) WHERE resume_id IS NOT NULL DO NOTHING
            """,
            (owner, amount, reason.value, note, resume_id),
        )
