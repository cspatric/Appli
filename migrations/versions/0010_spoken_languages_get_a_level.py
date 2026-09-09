"""Spoken languages stop being a sentence and become a name and a level.

The table held one row per interface language per entry: three rows saying
"Português: Nativo", "Portuguese: Native" and "Portugués: Nativo", each a line
of prose with the level buried in it after a colon. That shape came from the
YAML file this profile was seeded from, and it has two costs.

**There was nowhere to put a level.** A page cannot offer "add a language and
pick A1 to C2" against a column called `line`; it would have to compose the
sentence, and read it back by splitting on a colon and hoping.

**Adding one language meant writing three rows** the person never typed — one
per interface language — because the name is the only part that is translated.

So a row is now one spoken language: `name` as a `jsonb` map of interface
language to the name in it (the same shape `profile_entries` already uses for
translated fields) and `level` as a plain code. A CEFR level is the same string
in every language, which is exactly why it does not belong inside the
translated half.

**The conversion keeps what is there, including what is not CEFR.** Each line is
split on its last colon: the left side becomes the name for that interface
language, the right side the level. "Nativo" is not a CEFR level and is kept
anyway — it is what somebody wrote about themselves, and dropping it to fit a
dropdown would be losing data to tidy a menu. Rows are grouped by position,
which is what made three lines one entry.

Revision ID: 0010_language_levels
Revises: 0009_public_uuid
"""

from __future__ import annotations

from alembic import op

revision = '0010_language_levels'
down_revision = '0009_public_uuid'
branch_labels = None
depends_on = None

CONVERT = """
ALTER TABLE profile_languages ADD COLUMN IF NOT EXISTS name  jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE profile_languages ADD COLUMN IF NOT EXISTS level text  NOT NULL DEFAULT '';

-- One row per spoken language, from however many lines described it.
--
-- `split_part` cannot take the *last* colon, and a name may contain one, so the
-- split is done with a regex that is greedy up to the final ': '. A line with no
-- colon keeps the whole of itself as the name and no level, which is the honest
-- reading of "Português" written on its own.
CREATE TEMP TABLE converted_languages AS
SELECT
    owner,
    position,
    jsonb_object_agg(
        language,
        btrim(regexp_replace(line, '^(.*):\\s*([^:]*)$', '\\1'))
    ) AS name,
    max(btrim(regexp_replace(line, '^(.*):\\s*([^:]*)$', '\\2'))) FILTER (
        WHERE line LIKE '%:%'
    ) AS level
FROM profile_languages
GROUP BY owner, position;

DELETE FROM profile_languages;

ALTER TABLE profile_languages ALTER COLUMN language DROP NOT NULL;

INSERT INTO profile_languages (owner, language, line, name, level, position)
SELECT owner, '', '', name, COALESCE(level, ''), position
FROM converted_languages;

DROP TABLE converted_languages;

-- `line` and `language` are what the old shape was made of. Dropped rather than
-- left: a column nothing writes is a column somebody reads by mistake.
ALTER TABLE profile_languages DROP COLUMN IF EXISTS line;
ALTER TABLE profile_languages DROP COLUMN IF EXISTS language;

DROP INDEX IF EXISTS profile_languages_by_owner;
CREATE INDEX IF NOT EXISTS profile_languages_by_owner ON profile_languages (owner, position);
"""


def upgrade() -> None:
    op.execute(CONVERT)


def downgrade() -> None:
    """There is no way back that keeps the levels. The way back is a restore."""
    raise NotImplementedError('0009 rewrites profile_languages; restore instead.')
