"""The layout catalogue, in the database.

The `.tex.j2` files stay on disk, where a diff can read them and a review can
argue with them. What lives here is which of them are offered, in what order,
under what name — so a layout can be retired or a blurb reworded without a
deploy, while the thing that actually renders somebody's resume stays under
review.

Seeding fills gaps and never argues, like the price table: these rows are
defaults, and a boot that overwrote an operator's edit would undo it silently.

Implements ``ResumeModelReader``.
"""

from __future__ import annotations

import logging

from ...domain.resume_templates import TEMPLATES, ResumeTemplate, template_of
from .postgres import Database

log = logging.getLogger(__name__)


class PostgresResumeModels:
    """What layouts this deployment offers."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def all(self) -> list[ResumeTemplate]:
        """Every enabled layout, in the order the picker should draw them.

        Falls back to the built-in list if the table is empty, which is the
        state a database that has just been created is in for the moment before
        it is seeded — and an empty picker is a page with nothing to choose.
        """
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT code, name, blurb, file, preview FROM resume_models'
                ' WHERE enabled ORDER BY position, code'
            ).fetchall()

        return [
            ResumeTemplate(
                code=row['code'],
                name=row['name'],
                blurb=row['blurb'],
                file=row['file'],
                preview=row['preview'],
            )
            for row in rows
        ] or list(TEMPLATES)

    def find(self, code: str | None) -> ResumeTemplate | None:
        """One layout by code, or ``None`` when the code names nothing offered."""
        if not code:
            return None

        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT code, name, blurb, file, preview FROM resume_models'
                ' WHERE code = %s AND enabled',
                (code,),
            ).fetchone()

        if row is None:
            return None

        return ResumeTemplate(
            code=row['code'],
            name=row['name'],
            blurb=row['blurb'],
            file=row['file'],
            preview=row['preview'],
        )

    def file_for(self, code: str | None) -> str:
        """The template file to render with, falling back rather than failing.

        A resume row can name a layout that has since been retired, and the
        honest answer to that is the default layout — not a 500 on a PDF
        somebody generated months ago.
        """
        found = self.find(code)

        return found.file if found else template_of(None).file


def seed_models(database: Database) -> None:
    """Put the built-in layouts in the table, without arguing with edits."""
    rows = [
        (template.code, template.name, template.blurb, template.file, template.preview, position)
        for position, template in enumerate(TEMPLATES)
    ]

    with database.connect() as connection, connection.cursor() as cursor:
        cursor.executemany(
            """
                INSERT INTO resume_models (code, name, blurb, file, preview, position)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (code) DO NOTHING
                """,
            rows,
        )

    log.debug('Seeded %s resume models', len(rows))
