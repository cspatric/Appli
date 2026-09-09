"""The photograph on a profile, as bytes this application serves itself.

Stored here rather than as a URL, and that is the whole design decision.

A Google account arrives carrying a `picture` claim, which is a link to
`lh3.googleusercontent.com`. Pointing an `<img>` at it would mean three things,
all bad: the content security policy would have to allow images from a Google
host, every page view would tell Google who is looking at what, and the link
expires -- so a profile would quietly lose its face months later. Fetching it
once at sign-in and keeping the bytes costs a few kilobytes and none of that.

**One row per account.** `UNIQUE NULLS NOT DISTINCT` because `owner` is null in a
deployment with no sign-in -- one account, not "everybody" -- and a plain unique
index would treat every null as different and allow a second row for it.

**`source` is kept.** It says whether the picture came from the provider or was
chosen, which is what lets a sign-in refresh a photo nobody has replaced without
overwriting one somebody uploaded on purpose.

Revision ID: 0005_profile_photo
Revises: 0004_password_resets
"""

from __future__ import annotations

from alembic import op

revision = '0005_profile_photo'
down_revision = '0004_password_resets'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS profile_photo (
            owner      text,
            -- Checked on the way in against a closed list; kept so the file is
            -- served back with the type it actually is.
            mime       text        NOT NULL,
            bytes      bytea       NOT NULL,
            -- 'google' or 'upload'. See the module docstring.
            source     text        NOT NULL DEFAULT 'upload',
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT profile_photo_one_per_owner UNIQUE NULLS NOT DISTINCT (owner)
        )
    """)


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS profile_photo')
