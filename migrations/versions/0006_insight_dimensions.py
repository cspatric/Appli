"""The scored areas behind a posting reading, for the radar beside it.

A reading already carried one number for the whole fit — the match score — and
a list of strengths and a list of gaps. None of those says *where* the fit is
and where it is not, which is the question somebody is actually asking while
they decide whether to spend a credit on this vacancy.

So the reading now also carries four to six areas, each scored twice: how hard
the posting leans on it, and how much the profile shows of it. Two numbers
rather than one, because the useful picture is where they differ — a single
"fit per area" score is the match score again, cut into pieces.

**`jsonb` and not a table.** These rows are read whole, written once and never
queried across: they belong to one reading the way `strengths` and `gaps`
already do, and a `job_insight_dimensions` table would be a join to reassemble
something that is never wanted apart.

**Nullable, with no backfill.** Every reading taken before this exists keeps its
score and its lists and simply draws no chart. Inventing axes for them would
mean putting numbers on screen that no model ever produced.

Revision ID: 0006_insight_dimensions
Revises: 0005_profile_photo
"""

from __future__ import annotations

from alembic import op

revision = '0006_insight_dimensions'
down_revision = '0005_profile_photo'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS dimensions jsonb DEFAULT '[]'")


def downgrade() -> None:
    op.execute('ALTER TABLE job_insights DROP COLUMN IF EXISTS dimensions')
