"""Resumes in the languages they were not written in.

One row per resume per language, holding the translated content and the LaTeX
rendered from it. Written after the resume is finished and never as part of it:
a translation that fails leaves a resume that works, in the language it was
asked for.

``ON CONFLICT DO UPDATE`` rather than ``DO NOTHING``: a translation can be
retried, and a retry exists precisely because the stored one was wrong or
missing pieces. The other way round, the bad one would be permanent.

Implements ``TranslationStore``.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from ...domain.models import ResumeContent
from .postgres import Database


class PostgresTranslations:
    """The translated half of the resume table."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def save(self, resume_id: int, language: str, content: ResumeContent, latex: str,
             provider: str = '') -> None:
        """Write one translation, replacing whatever was there for that language."""
        with self._db.connect() as connection:
            connection.execute(
                """
                INSERT INTO resume_translations
                    (resume_id, language, content, latex, provider)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (resume_id, language) DO UPDATE SET
                    content    = EXCLUDED.content,
                    latex      = EXCLUDED.latex,
                    provider   = EXCLUDED.provider,
                    created_at = now()
                """,
                (resume_id, language, Jsonb(content.as_dict()), latex, provider),
            )

    def find(self, resume_id: int, language: str) -> tuple[ResumeContent, str] | None:
        """The content and the LaTeX for one language, or ``None``."""
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT content, latex FROM resume_translations'
                ' WHERE resume_id = %s AND language = %s',
                (resume_id, language),
            ).fetchone()

        if row is None:
            return None

        stored: dict[str, Any] = row['content'] if isinstance(row['content'], dict) else {}

        return ResumeContent.from_dict(stored), row['latex']

    def languages(self, resume_id: int) -> list[str]:
        """Which languages this resume has been translated into, in order."""
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT language FROM resume_translations WHERE resume_id = %s ORDER BY language',
                (resume_id,),
            ).fetchall()

        return [row['language'] for row in rows]
