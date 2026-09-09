"""Somewhere to put a password-reset token.

The account tables grew a password column before there was any way to recover
one: a person who forgot theirs had no route back that did not involve an
operator running SQL. This is the table that closes that hole.

**Only a hash is stored.** The row is a live way into somebody's account until
it is spent, so keeping the token in the clear would make a database dump a list
of open doors. The token goes in the email; `token_hash` is SHA-256 of it, and
lookups hash the incoming value and compare.

**`used_at` rather than a delete**, so that a token presented twice can be told
apart from a token that never existed — the first is worth logging, the second
is noise. The rows are small and the sweep is a one-line delete whenever
somebody wants one.

**Unique on the hash**, which is what makes claiming a token one statement: two
requests racing with the same token both run `UPDATE ... WHERE used_at IS NULL`
and exactly one of them changes a row.

Revision ID: 0004_password_resets
Revises: 0003_referrals
"""

from __future__ import annotations

from alembic import op

revision = '0004_password_resets'
down_revision = '0003_referrals'
branch_labels = None
depends_on = None

TABLE = """
CREATE TABLE IF NOT EXISTS password_resets (
    id         bigserial PRIMARY KEY,
    user_id    text        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    token_hash text        NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at    timestamptz
);

-- Every lookup is "the live tokens for this account", which is what the request
-- path spends and what closing an account clears.
CREATE INDEX IF NOT EXISTS password_resets_by_user ON password_resets (user_id, used_at);
"""


def upgrade() -> None:
    op.execute(TABLE)


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS password_resets')
