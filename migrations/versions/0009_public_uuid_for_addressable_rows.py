"""Give every row a client can address a UUID of its own.

Three tables are reachable by id from outside: a resume (`/api/resumes/{id}`, its
state, its PDF), a purchase (polled while a Pix is paid) and a reading. Their ids
were sequential integers, and a sequential id in a URL says two things it should
not. It invites walking the range -- ownership scoping answers 404, but the
attempt is free and the log fills with it -- and it publishes volume: anybody who
buys twice a week can read the growth rate off their own purchase ids.

So each of those tables gets `public_id`, a UUID, unique, and that is what
crosses the boundary from now on.

**The primary key stays `bigint`.** This is the part worth explaining, because
the instinct is to swap the key itself. The internal id is what every join, every
foreign key and every index is built on, and 8 bytes indexes better than 16 --
`resume_translations`, `credit_entries.resume_id` and `model_calls.resume_id` all
point at it. Nothing outside sees it, so it earns nothing by being a UUID, and
re-keying it would rewrite every one of those references for no external gain.
What the outside sees is the UUID; what the database joins on is the integer.

Backfilled with ``gen_random_uuid()``, which is in core Postgres since 13 -- no
extension to install and nothing to remember on a new machine.

Revision ID: 0009_public_uuid
Revises: 0008_reading_reads_the_advert
"""

from __future__ import annotations

from alembic import op

revision = '0009_public_uuid'
down_revision = '0008_reading_reads_the_advert'
branch_labels = None
depends_on = None

#: The tables a client can name a row in. Everything else is addressed through
#: one of these or not at all.
ADDRESSABLE = ('resumes', 'purchases', 'job_insights')


def upgrade() -> None:
    for table in ADDRESSABLE:
        # Added nullable, filled, then made NOT NULL. Adding it NOT NULL with a
        # volatile default works on Postgres 13+ but rewrites the table under an
        # exclusive lock; this way the write lock is held only for the update.
        op.execute(f'ALTER TABLE {table} ADD COLUMN IF NOT EXISTS public_id uuid')
        # The interpolation is a name from the tuple above, never a value from
        # anywhere else -- the same reasoning the repositories use, where the
        # composition happens with ``Identifier``. Alembic takes strings.
        filled = f'UPDATE {table} SET public_id = gen_random_uuid() WHERE public_id IS NULL'  # noqa: S608
        op.execute(filled)
        op.execute(f'ALTER TABLE {table} ALTER COLUMN public_id SET DEFAULT gen_random_uuid()')
        op.execute(f'ALTER TABLE {table} ALTER COLUMN public_id SET NOT NULL')

        # Unique because it is an identifier, and indexed because every lookup
        # from the API now arrives as one of these rather than as the key.
        op.execute(
            f'CREATE UNIQUE INDEX IF NOT EXISTS {table}_by_public_id ON {table} (public_id)'
        )


def downgrade() -> None:
    for table in ADDRESSABLE:
        op.execute(f'DROP INDEX IF EXISTS {table}_by_public_id')
        op.execute(f'ALTER TABLE {table} DROP COLUMN IF EXISTS public_id')
