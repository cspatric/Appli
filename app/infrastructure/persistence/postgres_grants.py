"""The months a plan still owes, and the one statement that hands one over.

Written to be read alongside `migrations/0011_credit_grants`, which carries the
reasoning: an annual plan is one sale that delivers over a year, so the money is
settled once and the credits are owed on a schedule.

``claim_due`` is the whole file. It is a single conditional ``UPDATE`` per month
that moves the date and returns the row it moved, so two readers arriving at the
same instant cannot both take the same month -- the second one matches nothing.
The same shape as the referral pay-out, for the same reason: both mint credits,
and both are reached from more than one place.

Implements ``GrantStore``.
"""

from __future__ import annotations

import logging

from .postgres import Database

log = logging.getLogger(__name__)

#: How many months one release may hand over at once. A guard against an absurd
#: row -- a schedule with a thousand months in it would otherwise be a thousand
#: statements inside a page load. Twelve is the longest plan sold; a hundred is
#: room for a decade of them and still a bounded loop.
MAX_MONTHS_AT_ONCE = 100


class PostgresGrants:
    """Scheduled credit grants in Postgres."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def open(self, owner: str, plan: str, credits: int, months: int) -> None:
        """Promise ``credits`` a month for ``months`` more months.

        Called with the months that remain *after* the one handed over at the
        till: somebody who buys the annual plan gets January immediately and is
        owed eleven, not twelve. Nothing is written for a plan that owes
        nothing, so a one-off purchase leaves no row behind to sweep.
        """
        if months <= 0 or credits <= 0:
            return

        with self._db.connect() as connection:
            connection.execute(
                'INSERT INTO credit_grants (owner, plan, credits, months_left, next_grant_at) '
                "VALUES (%s, %s, %s, %s, now() + interval '1 month')",
                (owner, plan, credits, months),
            )

        log.info('Opened a grant schedule for %s: %s x %s months', owner, credits, months)

    def claim_due(self, owner: str) -> list[tuple[str, int]]:
        """Take every month this account has come due for. Plan and credits, each.

        Returns what was taken rather than granting it: this module says who is
        owed what, and the ledger is the only thing that moves a balance. That
        split is what keeps "where did these credits come from" answerable.
        """
        taken: list[tuple[str, int]] = []

        for _ in range(MAX_MONTHS_AT_ONCE):
            with self._db.connect() as connection:
                row = connection.execute(
                    """
                    UPDATE credit_grants
                       SET months_left = months_left - 1,
                           next_grant_at = next_grant_at + interval '1 month'
                     WHERE id = (
                         SELECT id FROM credit_grants
                          WHERE owner = %s AND months_left > 0 AND next_grant_at <= now()
                          ORDER BY next_grant_at
                          LIMIT 1
                          FOR UPDATE SKIP LOCKED
                     )
                     RETURNING plan, credits
                    """,
                    (owner,),
                ).fetchone()

            if row is None:
                return taken

            taken.append((str(row['plan']), int(row['credits'])))

        log.warning('Stopped releasing grants for %s at the cap', owner)

        return taken

    def pending(self, owner: str) -> int:
        """How many months are still owed. For the page, and for support."""
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT COALESCE(SUM(months_left), 0) AS months '
                'FROM credit_grants WHERE owner = %s',
                (owner,),
            ).fetchone()

        return int(row['months']) if row else 0

    def forget(self, owner: str) -> int:
        with self._db.connect() as connection:
            rows = connection.execute(
                'DELETE FROM credit_grants WHERE owner = %s RETURNING 1', (owner,)
            ).fetchall()

        return len(rows)
