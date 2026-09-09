"""Codes, attributions and pay-outs.

Every rule that protects the pay-out is a constraint rather than a check in
Python, and the methods here are written to let the database enforce them:

- ``attribute`` inserts and lets ``UNIQUE (referred_id)`` refuse a second one.
  Asking first would be a race -- two requests, both find nothing, both insert;
- ``claim_reward`` is one ``UPDATE ... WHERE rewarded_at IS NULL RETURNING``, so
  a second call updates nothing and returns nothing. The Appmax poll and the
  webhook both reach it for the same purchase, by design;
- self-referral is a ``CHECK``, so a caller cannot forget it.

What is *not* here is granting credits. This module says who is owed; the ledger
is the only thing that moves a balance, and keeping that in one place is what
makes "where did these credits come from" answerable.

Implements ``ReferralStore``.
"""

from __future__ import annotations

import logging

from psycopg import errors

from ...domain.referrals import Invited, ReferralSummary, make_code, normalise
from .postgres import Database, stamp

log = logging.getLogger(__name__)

#: How many times to retry a colliding code before giving up. A collision is one
#: in 8.5e11, so two attempts is already superstition -- but a UNIQUE violation
#: that propagates would fail the request that opened the invite page.
MINT_ATTEMPTS = 5


class PostgresReferrals:
    """Referral state in Postgres."""

    def __init__(self, database: Database) -> None:
        self._db = database

    # -- The code ------------------------------------------------------------

    def code_for(self, owner: str) -> str:
        """This account's code, minted on first use.

        Not minted at registration: most accounts never open the invite page,
        and that would be a write and a unique index entry per account for a
        feature they will not use. It also leaves room to regenerate one whose
        link ended up somewhere it should not have.
        """
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT referral_code FROM users WHERE id = %s', (owner,)
            ).fetchone()

            if row is None:
                return ''

            if row['referral_code']:
                return str(row['referral_code'])

        for _ in range(MINT_ATTEMPTS):
            candidate = make_code()

            try:
                with self._db.connect() as connection:
                    # `WHERE referral_code IS NULL` rather than a bare update:
                    # two requests from the same account racing here would
                    # otherwise leave the second code, and the first one is
                    # already in whatever the person copied.
                    written = connection.execute(
                        'UPDATE users SET referral_code = %s '
                        'WHERE id = %s AND referral_code IS NULL '
                        'RETURNING referral_code',
                        (candidate, owner),
                    ).fetchone()

                if written:
                    return str(written['referral_code'])

                # Somebody else minted one first. Read theirs.
                return self.code_for(owner)
            except errors.UniqueViolation:
                log.info('Referral code %s was taken; drawing another', candidate)

        raise RuntimeError('Could not mint a referral code that was not already taken.')

    def owner_of(self, code: str) -> str | None:
        """Whose code this is, or ``None``.

        The code is normalised before it reaches the database, so a malformed
        one never becomes a query.
        """
        cleaned = normalise(code)

        if not cleaned:
            return None

        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT id FROM users WHERE referral_code = %s', (cleaned,)
            ).fetchone()

        return str(row['id']) if row else None

    # -- Attribution ---------------------------------------------------------

    def attribute(self, *, referred_id: str, code: str) -> str | None:
        """Record who invited this account. Returns the referrer, or ``None``.

        Called once, at account creation. Every way this can fail is a normal
        outcome rather than an error: an unknown code, somebody's own code, an
        account that is already attributed. All of them mean the same thing to
        the caller -- this sign-up has no referrer -- and none of them should
        stop a registration that is otherwise fine.
        """
        referrer = self.owner_of(code)

        if referrer is None or referrer == referred_id:
            return None

        try:
            with self._db.connect() as connection:
                connection.execute(
                    'INSERT INTO referrals (referrer_id, referred_id) VALUES (%s, %s)',
                    (referrer, referred_id),
                )
        except (errors.UniqueViolation, errors.CheckViolation, errors.ForeignKeyViolation) as known:
            # Already attributed, self-referral that got past the check above, or
            # an account that vanished between the two statements.
            log.info('Not attributing %s to %s: %s', referred_id, referrer, type(known).__name__)

            return None

        log.info('Account %s was invited by %s', referred_id, referrer)

        return referrer

    # -- The pay-out ---------------------------------------------------------

    def claim_reward(self, referred_id: str) -> str | None:
        """Mark this account's referral as paid, once. Returns who to pay.

        The whole idempotency is the ``WHERE rewarded_at IS NULL``: whichever
        caller gets there first takes the row, and every later one gets nothing
        back and grants nothing.
        """
        with self._db.connect() as connection:
            row = connection.execute(
                'UPDATE referrals SET rewarded_at = now() '
                'WHERE referred_id = %s AND rewarded_at IS NULL '
                'RETURNING referrer_id',
                (referred_id,),
            ).fetchone()

        return str(row['referrer_id']) if row else None

    # -- Reading -------------------------------------------------------------

    def summary(self, owner: str) -> ReferralSummary:
        """Everything the invite page shows."""
        with self._db.connect() as connection:
            rows = connection.execute(
                """
                SELECT users.name, users.email, referrals.created_at, referrals.rewarded_at
                FROM referrals
                JOIN users ON users.id = referrals.referred_id
                WHERE referrals.referrer_id = %s
                ORDER BY referrals.created_at DESC
                LIMIT 200
                """,
                (owner,),
            ).fetchall()

        return ReferralSummary(
            code=self.code_for(owner),
            invited=[
                Invited(
                    # A name if they gave one, and the address's first part if
                    # not. Never the whole address: this is a list of other
                    # people, shown to somebody who only knows they clicked a
                    # link, and their inbox is not part of the deal.
                    name=str(row['name'] or '').strip() or str(row['email'] or '').split('@')[0],
                    joined_at=stamp(row['created_at']),
                    rewarded_at=stamp(row['rewarded_at']) if row['rewarded_at'] else '',
                )
                for row in rows
            ],
        )
