"""Hand the pre-account profile to the account that inherited everything else.

``0001`` gave the profile tables an owner and left the rows that were already
there with NULL, because that is what ``ADD COLUMN`` does. NULL was documented
as "the single account of a deployment with no sign-in", and while that was the
only kind of deployment it was true.

It stopped being true in the same release. Signing in is no longer optional, and
a fresh database seeds one account whose id is fixed to ``local`` precisely so
that everything written before accounts existed — resumes, credit movements,
purchases — belongs to it with nothing re-keyed. The profile was the one thing
left out of that inheritance: the person who has been using this would sign in
as themselves and find their own name, jobs and roadmap gone, sitting under an
owner no session can ever hold.

So the rows move, and only the rows that were there before: ``owner IS NULL``.
Anything an account has written since carries its id already and is not touched.

**Guarded on the account existing.** A deployment that never seeded ``local`` —
one that set no ``DEFAULT_ACCOUNT_PASSWORD`` and registered its way in — has no
such account, and filing a profile under an id nobody holds would be inventing
an owner rather than finding one. There, the orphaned rows stay orphaned and
unreachable, which is the honest outcome: unreachable is not the same as
somebody else's.

**No downgrade.** Going back would mean deciding which of ``local``'s profile
rows were once NULL, and that is not recorded anywhere. The way back is a
restore.

Revision ID: 0002_profile_owner
Revises: 0001_baseline
"""

from __future__ import annotations

from alembic import op

revision = '0002_profile_owner'
down_revision = '0001_baseline'
branch_labels = None
depends_on = None

#: The id ``ensure_default`` fixes the seeded account to. Written out rather
#: than imported from ``config``: a migration describes what the database did on
#: a particular day, and a constant it reads from the application is a constant
#: that can change under it.
DEFAULT_ACCOUNT = 'local'

TABLES = (
    'profile_header',
    'profile_skills',
    'profile_languages',
    'profile_entries',
    'profile_projects',
    'profile_roadmap',
)


def upgrade() -> None:
    claimed = op.get_bind().exec_driver_sql(
        'SELECT 1 FROM users WHERE id = %s', (DEFAULT_ACCOUNT,)
    ).fetchone()

    if claimed is None:
        return

    for table in TABLES:
        op.execute(
            f"UPDATE {table} SET owner = '{DEFAULT_ACCOUNT}' WHERE owner IS NULL"  # noqa: S608
        )


def downgrade() -> None:
    """See the module docstring: there is no way back that is not a restore."""
