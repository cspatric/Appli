"""The scored areas move off the reading and onto the resume that paid for them.

``0006`` put them on ``job_insights``, which was the wrong side of the price.
That reading is the cheap one: it runs on the gate chain, it fires while
somebody is still pasting an advert, and it is free to them. Asking a model for
six scored areas on each of those keystrokes is a bill nobody agreed to, and the
chart it feeds is not something anybody looks at before deciding — it is read
next to the finished page.

So the areas are produced by the generation instead, the call a credit pays for,
and they live in ``resumes.content`` with the rest of what that call returned.
That is a `jsonb` blob, so there is no column to add here — only one to drop.

**Nothing is migrated across.** The column was written for a few hours on one
machine and never on a deployment; copying values from a reading onto a resume
would mean guessing which resume a reading became, and the answer for most of
them is "none".

Revision ID: 0007_coverage_on_resume
Revises: 0006_insight_dimensions
"""

from __future__ import annotations

from alembic import op

revision = '0007_coverage_on_resume'
down_revision = '0006_insight_dimensions'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('ALTER TABLE job_insights DROP COLUMN IF EXISTS dimensions')


def downgrade() -> None:
    op.execute("ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS dimensions jsonb DEFAULT '[]'")
