"""Invite a friend: a code per account, and one attribution per person.

Two things, and the second one is where the correctness lives.

``users.referral_code`` is the code somebody shares. Nullable, because an account
that existed before this migration has none yet and minting one for every row
here would be a write per user for a feature most of them will never open. The
code is created on first use instead, which is also what makes regenerating one
possible later.

``referrals`` is the attribution, and the constraint that matters is
``UNIQUE (referred_id)``: an account is attributed to exactly one referrer, at
creation, forever. Written as a check in Python it would be a race -- two
requests, both find no row, both insert -- and the pay-out reads this table.

``rewarded_at`` is the pay-out, and it is a timestamp rather than a boolean so
that the pay-out is one atomic statement:

    UPDATE referrals SET rewarded_at = now()
    WHERE referred_id = %s AND rewarded_at IS NULL
    RETURNING referrer_id

A second call updates nothing and returns nothing, which is the whole idempotency
of paying somebody real credits from a path -- the Appmax poll and the webhook --
that is reached more than once by design.

**ON DELETE CASCADE on both sides.** Closing an account has to take its
referrals with it: a row pointing at a user id nobody holds is a pay-out that can
never resolve, and the account-deletion path already exists.

Revision ID: 0003_referrals
Revises: 0002_profile_owner
"""

from __future__ import annotations

from alembic import op

revision = '0003_referrals'
down_revision = '0002_profile_owner'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('ALTER TABLE users ADD COLUMN IF NOT EXISTS referral_code text')

    # Partial, because the column is null for every account that has not opened
    # the invite page. A plain unique index would allow exactly one of them.
    op.execute(
        'CREATE UNIQUE INDEX IF NOT EXISTS users_by_referral_code '
        'ON users (referral_code) WHERE referral_code IS NOT NULL'
    )

    op.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            referrer_id text        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            -- One row per referred account, ever. This is the anti-abuse rule
            -- and it is the database's job rather than the application's.
            referred_id text        NOT NULL UNIQUE REFERENCES users (id) ON DELETE CASCADE,
            created_at  timestamptz NOT NULL DEFAULT now(),
            -- Null until the referred account's first purchase settles.
            rewarded_at timestamptz,
            -- Nobody refers themselves. Cheap to check here, and here it cannot
            -- be forgotten by a caller.
            CONSTRAINT referrals_not_self CHECK (referrer_id <> referred_id)
        )
    """)

    # The invite page reads every row for one referrer, newest first.
    op.execute(
        'CREATE INDEX IF NOT EXISTS referrals_by_referrer '
        'ON referrals (referrer_id, created_at DESC)'
    )

    # The pay-out looks up the unrewarded row for one referred account. Partial,
    # because a rewarded row is never read by that query again.
    op.execute(
        'CREATE INDEX IF NOT EXISTS referrals_unrewarded '
        'ON referrals (referred_id) WHERE rewarded_at IS NULL'
    )


def downgrade() -> None:
    # The credits already granted stay granted. They are in the ledger under
    # `referral`, which is append-only and is not this migration's to rewrite --
    # taking them back would leave accounts whose balance disagrees with their
    # own history.
    op.execute('DROP TABLE IF EXISTS referrals')
    op.execute('DROP INDEX IF EXISTS users_by_referral_code')
    op.execute('ALTER TABLE users DROP COLUMN IF EXISTS referral_code')
