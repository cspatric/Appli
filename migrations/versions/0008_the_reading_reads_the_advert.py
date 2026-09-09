"""The posting reading stops judging the candidate; the generation starts.

``job_insights`` carried a match score, a sentence about it, a list of strengths
and a list of gaps. All four compare the candidate *against* the posting, which
means all four need the profile in the prompt and a model good enough to weigh
it — on a call that fires while somebody is still pasting an advert, on the
cheapest chain, and costs them nothing.

It was also answering a question nobody had asked yet. Nothing is decided from a
match score before the page exists; what somebody wants at that moment is what
the job is and what it pays, which is what the reading keeps.

So the four move onto the generated content, where they sit in ``resumes.content``
with the coverage areas — a `jsonb` blob, so there is nothing to add here. This
only drops what is no longer written. The profile no longer reaches the cheap
model at all, which is one fewer place it goes.

**The rows are not migrated.** A score written by the reading and a score
written by the generation are different judgements made from different prompts
by different models; copying the first into the second would put a number under
a heading that did not produce it.

Revision ID: 0008_reading_reads_the_advert
Revises: 0007_coverage_on_resume
"""

from __future__ import annotations

from alembic import op

revision = '0008_reading_reads_the_advert'
down_revision = '0007_coverage_on_resume'
branch_labels = None
depends_on = None

GONE = ('match_score', 'match_summary', 'strengths', 'gaps')


def upgrade() -> None:
    for column in GONE:
        op.execute(f'ALTER TABLE job_insights DROP COLUMN IF EXISTS {column}')


def downgrade() -> None:
    """The columns come back empty. What was in them is not recoverable."""
    op.execute('ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS match_score integer DEFAULT 0')
    op.execute("ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS match_summary text DEFAULT ''")
    op.execute("ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS strengths jsonb DEFAULT '[]'")
    op.execute("ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS gaps jsonb DEFAULT '[]'")
