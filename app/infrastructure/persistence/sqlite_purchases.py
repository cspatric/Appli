"""Purchases waiting to be paid, and the ones that were.

A row is written when somebody is sent to a checkout and updated when the money
is confirmed. It exists because the two events arrive on different connections,
minutes apart, from different directions: one is a person clicking a button, the
other is Appmax calling this server about an order it knows and we do not.

The unique index on ``order_id`` is what makes settling idempotent. A webhook is
retried, sometimes enthusiastically, and granting a plan's credits twice for one
payment is the kind of bug that is only ever found by the person who benefited.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS purchases (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner      TEXT    NOT NULL,
    email      TEXT    NOT NULL DEFAULT '',
    plan       TEXT    NOT NULL,
    credits    INTEGER NOT NULL,
    cents      INTEGER NOT NULL,
    status     TEXT    NOT NULL DEFAULT 'awaiting_payment',
    order_id   TEXT,
    method     TEXT    NOT NULL DEFAULT 'link',
    checkout   TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL,
    settled_at TEXT
);

CREATE INDEX IF NOT EXISTS purchases_by_owner ON purchases (owner, id DESC);
CREATE INDEX IF NOT EXISTS purchases_pending ON purchases (status, email);
CREATE UNIQUE INDEX IF NOT EXISTS purchases_one_per_order ON purchases (order_id)
    WHERE order_id IS NOT NULL;
"""


@dataclass(frozen=True)
class Purchase:
    id: int
    owner: str
    email: str
    plan: str
    credits: int
    cents: int
    status: str
    order_id: str | None
    method: str
    checkout: str
    created_at: str
    settled_at: str | None

    @property
    def is_settled(self) -> bool:
        return self.status == 'paid'

    def as_dict(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'plan': self.plan,
            'credits': self.credits,
            'cents': self.cents,
            'status': self.status,
            'method': self.method,
            'checkout': self.checkout,
            'created_at': self.created_at,
        }


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


class SqlitePurchases:
    """Where a purchase waits between the click and the money."""

    def __init__(self, database: Path) -> None:
        self._database = database

        database.parent.mkdir(parents=True, exist_ok=True)

        connection = sqlite3.connect(database, timeout=15)

        try:
            connection.executescript(SCHEMA)
            self._add_missing_columns(connection)
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _add_missing_columns(connection: sqlite3.Connection) -> None:
        present = {row[1] for row in connection.execute('PRAGMA table_info(purchases)')}

        for column, kind in (('method', "TEXT NOT NULL DEFAULT 'link'"),):
            if column not in present:
                connection.execute(f'ALTER TABLE purchases ADD COLUMN {column} {kind}')  # noqa: S608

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

    def start(
        self,
        *,
        owner: str,
        email: str,
        plan: str,
        credits: int,
        cents: int,
        checkout: str = '',
        method: str = 'link',
        order_id: str | None = None,
    ) -> int:
        """Record what is being bought, before anybody pays for it.

        ``order_id`` is known up front for Pix — we open the order ourselves —
        and unknown for a hosted link, where Appmax creates the order only once
        somebody actually pays. That asymmetry is why settling has two ways in.
        """
        with self._open() as connection:
            cursor = connection.execute(
                """
                INSERT INTO purchases
                    (owner, email, plan, credits, cents, checkout, method, order_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (owner, email.lower(), plan, credits, cents, checkout, method, order_id, utc_now()),
            )

            return int(cursor.lastrowid or 0)

    def by_order(self, order_id: str) -> Purchase | None:
        """The purchase this order belongs to, when we opened the order ourselves."""
        with self._open() as connection:
            row = connection.execute(
                'SELECT * FROM purchases WHERE order_id = ? LIMIT 1', (str(order_id),)
            ).fetchone()

        return self._to_purchase(row) if row else None

    def find(self, purchase_id: int, owner: str) -> Purchase | None:
        with self._open() as connection:
            row = connection.execute(
                'SELECT * FROM purchases WHERE id = ? AND owner = ?', (purchase_id, owner)
            ).fetchone()

        return self._to_purchase(row) if row else None

    def mark_paid(self, purchase_id: int) -> bool:
        """Settle a purchase whose order id was known from the start."""
        with self._open() as connection:
            changed = connection.execute(
                """
                UPDATE purchases SET status = 'paid', settled_at = ?
                WHERE id = ? AND status = 'awaiting_payment'
                """,
                (utc_now(), purchase_id),
            ).rowcount

        return changed == 1

    def awaiting(self, *, email: str, cents: int) -> Purchase | None:
        """The purchase a confirmed payment most likely belongs to.

        Matched on the buyer's address and the amount, because a hosted checkout
        link carries no reference of ours back through the order. It is the
        weakest join in this flow and it is deliberate: the alternative is
        building customers and orders through the API for a page that only needs
        a URL. If somebody pays from a different address than they signed in
        with, this finds nothing and an operator settles it by hand.
        """
        with self._open() as connection:
            row = connection.execute(
                """
                SELECT * FROM purchases
                WHERE status = 'awaiting_payment' AND email = ? AND cents = ?
                ORDER BY id ASC LIMIT 1
                """,
                (email.lower(), cents),
            ).fetchone()

        return self._to_purchase(row) if row else None

    def settle(self, purchase_id: int, order_id: str) -> bool:
        """Mark it paid. Returns whether this call was the one that did it."""
        with self._open() as connection:
            try:
                changed = connection.execute(
                    """
                    UPDATE purchases SET status = 'paid', order_id = ?, settled_at = ?
                    WHERE id = ? AND status = 'awaiting_payment'
                    """,
                    (str(order_id), utc_now(), purchase_id),
                ).rowcount
            except sqlite3.IntegrityError:
                # Another order already claimed this row, or this order already
                # settled another one. Either way, not this call's doing.
                return False

        return changed == 1

    def already_settled(self, order_id: str) -> bool:
        with self._open() as connection:
            row = connection.execute(
                'SELECT 1 FROM purchases WHERE order_id = ? LIMIT 1', (str(order_id),)
            ).fetchone()

        return row is not None

    def latest(self, owner: str, limit: int = 20) -> list[Purchase]:
        with self._open() as connection:
            rows = connection.execute(
                'SELECT * FROM purchases WHERE owner = ? ORDER BY id DESC LIMIT ?',
                (owner, max(1, min(limit, 100))),
            ).fetchall()

        return [self._to_purchase(row) for row in rows]

    @staticmethod
    def _to_purchase(row: sqlite3.Row) -> Purchase:
        return Purchase(
            id=row['id'],
            owner=row['owner'],
            email=row['email'],
            plan=row['plan'],
            credits=row['credits'],
            cents=row['cents'],
            status=row['status'],
            order_id=row['order_id'],
            method=row['method'],
            checkout=row['checkout'],
            created_at=row['created_at'],
            settled_at=row['settled_at'],
        )
