"""The credits a plan owes over time, rather than all at once.

The annual plan is one sale -- twelve card instalments, one payment to
reconcile -- that delivers forty credits a month for a year. So the money is
settled once and the credits are owed on a schedule, and this table is that
schedule: one row per purchase that is still delivering.

**Released lazily, not by a scheduler.** Nothing runs monthly. The next time the
account's balance is read, every month that has come due is granted at once. A
cron would need deploying, would need to be running, and would grant credits to
somebody who is not there to use them; this grants them the moment they are
looked at, which is the only moment they matter. Somebody who does not come back
for three months finds three months waiting.

**The claim is one atomic UPDATE per due month**, guarded on ``months_left > 0``
and ``next_grant_at <= now()`` and returning the row it took. Two tabs reading
the balance together cannot both grant the same month: whichever statement gets
there first moves the date, and the second matches nothing. That is the same
shape as the referral pay-out, and for the same reason -- this mints credits.

Revision ID: 0011_credit_grants
Revises: 0010_language_levels
"""

from __future__ import annotations

from alembic import op

revision = '0011_credit_grants'
down_revision = '0010_language_levels'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS credit_grants (
            id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            owner         text        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            -- Which plan owes this, for the ledger note and for support.
            plan          text        NOT NULL,
            -- Per month, not in total: the total is this times what is left.
            credits       integer     NOT NULL CHECK (credits > 0),
            months_left   integer     NOT NULL CHECK (months_left >= 0),
            next_grant_at timestamptz NOT NULL,
            created_at    timestamptz NOT NULL DEFAULT now()
        )
    """)

    # The only query that matters: what does this account have coming, now.
    # Partial, because a schedule that has finished delivering is never read
    # again by it.
    op.execute(
        'CREATE INDEX IF NOT EXISTS credit_grants_due '
        'ON credit_grants (owner, next_grant_at) WHERE months_left > 0'
    )


def downgrade() -> None:
    # The credits already released stay released: they are in the ledger, which
    # is append-only and not this migration's to rewrite. What goes is the
    # promise of the months that had not been delivered yet.
    op.execute('DROP TABLE IF EXISTS credit_grants')
