"""Purchases waiting to be paid, and the ones that were.

A row is written when somebody is sent to a checkout and updated when the money
is confirmed. It exists because the two events arrive on different connections,
minutes apart, from different directions: one is a person clicking a button, the
other is this server asking Appmax about an order it knows and we do not.

The unique index on ``order_id`` is what makes settling idempotent. A payment
confirmation can be observed more than once -- a poll and a retry arriving
together -- and granting a plan's credits twice for one payment is the kind of
bug that is only ever found by the person who benefited.

``settle`` proves that with its WHERE clause rather than by catching the index's
error. Under SQLite it wrote the row and caught ``IntegrityError`` to find out
whether it had won, which does not translate: in Postgres a failed statement
poisons the whole transaction, so the answer would have to be read on a
connection that can no longer be read from. Asking first, in the same statement,
is both portable and clearer about the rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from ...domain.models import Created
from .postgres import Database, stamp


@dataclass(frozen=True)
class Purchase:
    id: int
    #: What the client polls with. See ``domain.models.Created`` for why the key
    #: and the public name are two different things.
    public_id: str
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


class PostgresPurchases:
    """Where a purchase waits between the click and the money."""

    def __init__(self, database: Database) -> None:
        self._db = database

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
    ) -> Created:
        """Record what is being bought, before anybody pays for it.

        ``order_id`` is known up front for Pix -- we open the order ourselves --
        and unknown for a hosted link, where Appmax creates the order only once
        somebody actually pays. That asymmetry is why settling has two ways in.
        """
        with self._db.connect() as connection:
            row = connection.execute(
                """
                INSERT INTO purchases
                    (owner, email, plan, credits, cents, checkout, method, order_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, public_id
                """,
                (owner, email.lower(), plan, credits, cents, checkout, method, order_id),
            ).fetchone()

        if row is None:  # pragma: no cover - an INSERT ... RETURNING that returns nothing
            raise RuntimeError('The purchase was not recorded.')

        return Created(id=int(row['id']), public_id=str(row['public_id']))

    def by_order(self, order_id: str) -> Purchase | None:
        """The purchase this order belongs to, when we opened the order ourselves."""
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT * FROM purchases WHERE order_id = %s LIMIT 1', (str(order_id),)
            ).fetchone()

        return self._to_purchase(row) if row else None

    def find_public(self, public_id: str, owner: str) -> Purchase | None:
        """One purchase by the id the page polls with.

        The uuid is parsed first: Postgres raises on a malformed literal, and a
        typo in a URL deserves a 404 rather than a 500.
        """
        try:
            wanted = UUID(str(public_id))
        except (ValueError, AttributeError, TypeError):
            return None

        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT * FROM purchases WHERE public_id = %s AND owner = %s', (str(wanted), owner)
            ).fetchone()

        return self._to_purchase(row) if row else None

    def by_public(self, public_id: str) -> Purchase | None:
        """One purchase by its public id, with no owner to check it against.

        The owner is deliberately absent, and this is the only lookup where it
        is. A webhook arrives with no session on it, so there is nobody to scope
        the query to -- but the id did not come from the caller either: it came
        from the provider, quoting back a uuid this server generated and sent it
        when the charge was opened. Guessing one is guessing a uuid4.

        Never reachable from a request that carries a user. ``find_public`` is
        the one the page polls with, and it takes an owner.
        """
        try:
            wanted = UUID(str(public_id))
        except (ValueError, AttributeError, TypeError):
            return None

        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT * FROM purchases WHERE public_id = %s', (str(wanted),)
            ).fetchone()

        return self._to_purchase(row) if row else None

    def find(self, purchase_id: int, owner: str) -> Purchase | None:
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT * FROM purchases WHERE id = %s AND owner = %s', (purchase_id, owner)
            ).fetchone()

        return self._to_purchase(row) if row else None

    def mark_paid(self, purchase_id: int) -> bool:
        """Settle a purchase whose order id was known from the start."""
        with self._db.connect() as connection:
            changed = connection.execute(
                """
                UPDATE purchases SET status = 'paid', settled_at = now()
                WHERE id = %s AND status = 'awaiting_payment'
                """,
                (purchase_id,),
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
        with self._db.connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM purchases
                WHERE status = 'awaiting_payment' AND email = %s AND cents = %s
                ORDER BY id ASC LIMIT 1
                """,
                (email.lower(), cents),
            ).fetchone()

        return self._to_purchase(row) if row else None

    def settle(self, purchase_id: int, order_id: str) -> bool:
        """Mark it paid. Returns whether this call was the one that did it.

        The ``NOT EXISTS`` is the unique index's rule, asked rather than
        violated: if this order already settled some row, this call did not
        settle anything and says so.
        """
        with self._db.connect() as connection:
            changed = connection.execute(
                """
                UPDATE purchases SET status = 'paid', order_id = %s, settled_at = now()
                WHERE id = %s AND status = 'awaiting_payment'
                  AND NOT EXISTS (SELECT 1 FROM purchases WHERE order_id = %s)
                """,
                (str(order_id), purchase_id, str(order_id)),
            ).rowcount

        return changed == 1

    def reference(self, purchase_id: int, order_id: str) -> bool:
        """Write down what the provider called this payment, without paying it.

        Separate from ``settle`` because the order of events differs by
        provider. Mercado Pago is told this row's own id and answers with its
        payment id, so the row exists first and learns the reference second;
        Appmax hands over an order id before there is anything to charge, and
        the row is written with it already in hand.

        Guarded on the row still awaiting payment, so a webhook that settles
        between the charge and this write cannot be overwritten back to
        unpaid -- the same reason ``settle`` is a conditional UPDATE.
        """
        with self._db.connect() as connection:
            changed = connection.execute(
                """
                UPDATE purchases SET order_id = %s
                WHERE id = %s AND status = 'awaiting_payment' AND order_id IS NULL
                """,
                (str(order_id), purchase_id),
            ).rowcount

        return changed == 1

    def abandon(self, purchase_id: int, owner: str) -> bool:
        """Close a purchase nobody is going to pay. True if this call closed it.

        Scoped to the owner because this one *is* reachable from a request
        that carries a user -- somebody switching payment method, or closing
        the page. Guarded on ``awaiting_payment`` so a payment that arrived
        between the buyer changing their mind and this landing is not thrown
        away: money that came in stays paid.
        """
        with self._db.connect() as connection:
            changed = connection.execute(
                """
                UPDATE purchases SET status = 'abandoned'
                WHERE id = %s AND owner = %s AND status = 'awaiting_payment'
                """,
                (purchase_id, owner),
            ).rowcount

        return changed == 1

    def already_settled(self, order_id: str) -> bool:
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT 1 FROM purchases WHERE order_id = %s LIMIT 1', (str(order_id),)
            ).fetchone()

        return row is not None

    def latest(self, owner: str, limit: int = 20) -> list[Purchase]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT * FROM purchases WHERE owner = %s ORDER BY id DESC LIMIT %s',
                (owner, max(1, min(limit, 100))),
            ).fetchall()

        return [self._to_purchase(row) for row in rows]

    def forget(self, owner: str) -> int:
        """Delete an account's purchases.

        A settled purchase has already put its credits in the ledger, and both
        sides go together — leaving the payment behind would keep a name and an
        email against an account that no longer exists.
        """
        with self._db.connect() as connection:
            rows = connection.execute(
                'DELETE FROM purchases WHERE owner = %s RETURNING id', (owner,)
            ).fetchall()

        return len(rows)

    @staticmethod
    def _to_purchase(row: dict[str, Any]) -> Purchase:
        return Purchase(
            id=row['id'],
            public_id=str(row['public_id']),
            owner=row['owner'],
            email=row['email'],
            plan=row['plan'],
            credits=row['credits'],
            cents=row['cents'],
            status=row['status'],
            order_id=row['order_id'],
            method=row['method'],
            checkout=row['checkout'],
            created_at=stamp(row['created_at']),
            settled_at=stamp(row['settled_at']) if row['settled_at'] else None,
        )
