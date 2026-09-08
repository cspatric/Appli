"""The profile, in the database.

It used to live in ``profile.yaml``, and the argument for that was version
control: a file gets history, review and diffs. What it does not get is an edit
form, and a profile that can only be changed by opening an editor is a profile
that goes stale. The file is still here, as a seed — the first run imports it —
but the database is the source of truth from then on.

The shape follows what the domain already has. Experience, education, courses and
certificates are one table with a ``kind``, because they are the same record with
different labels: a title, an organisation, a period, a description. Projects
have their own, because they carry technologies and a link instead. Header is
key/value, and skills and spoken languages are small ordered lists.

Text fields are stored as JSON maps of language to string, the same ``{pt, en,
es}`` the YAML used, so a resume can still be generated in three languages from
one profile.

Implements ``ProfileReader`` and ``ProfileWriter``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ...config import LANGUAGES
from ...domain.models import ProfileMaterial

#: The four kinds of dated record, in the order a resume shows them.
ENTRY_KINDS = ('experience', 'education', 'course', 'certificate')

#: How a section name in the API maps onto a row kind.
SECTION_KINDS = {
    'experience': 'experience',
    'education': 'education',
    'courses': 'course',
    'certificates': 'certificate',
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_header (
    field TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS profile_skills (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    label        TEXT NOT NULL,
    technologies TEXT NOT NULL DEFAULT '',
    position     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_languages (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    language TEXT NOT NULL,
    line     TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_entries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '{}',
    organization TEXT NOT NULL DEFAULT '{}',
    period       TEXT NOT NULL DEFAULT '{}',
    description  TEXT NOT NULL DEFAULT '{}',
    tags         TEXT NOT NULL DEFAULT '[]',
    position     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_projects (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL DEFAULT '{}',
    description  TEXT NOT NULL DEFAULT '{}',
    technologies TEXT NOT NULL DEFAULT '[]',
    date         TEXT NOT NULL DEFAULT '',
    link         TEXT NOT NULL DEFAULT '',
    position     INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS profile_entries_by_kind ON profile_entries (kind, position);
"""


def _localise(value: Any, language: str) -> str:
    """Resolve a stored field into one language.

    The fallback order is the requested language, then English, then whatever
    exists. An untranslated field should come out in the wrong language, never
    blank: a hole in the PDF is worse than an English line among Portuguese.
    """
    if isinstance(value, str):
        return value.strip()

    if isinstance(value, dict):
        for key in (language, 'en', *LANGUAGES):
            found = value.get(key)

            if isinstance(found, str) and found.strip():
                return found.strip()

    return ''


def _loads(raw: str, fallback: Any) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


class SqliteProfileRepository:
    """The profile, read and written."""

    def __init__(self, database: Path) -> None:
        self._database = database

        database.parent.mkdir(parents=True, exist_ok=True)

        with self._open() as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._database, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA busy_timeout=15000')
        connection.execute('PRAGMA foreign_keys=ON')

        try:
            with connection:
                yield connection
        finally:
            connection.close()

    # -- Reading -------------------------------------------------------------

    def is_empty(self) -> bool:
        """Nothing has been imported or entered yet."""
        with self._open() as connection:
            filled = connection.execute('SELECT COUNT(*) FROM profile_header').fetchone()[0]
            entries = connection.execute('SELECT COUNT(*) FROM profile_entries').fetchone()[0]

        return filled == 0 and entries == 0

    def header(self, language: str = 'en') -> dict[str, str]:
        with self._open() as connection:
            rows = connection.execute('SELECT field, value FROM profile_header').fetchall()

        return {row['field']: _localise(_loads(row['value'], row['value']), language) for row in rows}

    def skills(self) -> dict[str, str]:
        with self._open() as connection:
            rows = connection.execute(
                'SELECT label, technologies FROM profile_skills ORDER BY position, id'
            ).fetchall()

        return {row['label']: row['technologies'] for row in rows}

    def spoken_languages(self, language: str) -> list[str]:
        with self._open() as connection:
            rows = connection.execute(
                'SELECT line FROM profile_languages WHERE language = ? ORDER BY position, id',
                (language,),
            ).fetchall()

            if not rows:
                rows = connection.execute(
                    'SELECT line FROM profile_languages WHERE language = ? ORDER BY position, id',
                    ('en',),
                ).fetchall()

        return [row['line'] for row in rows]

    def entries(self, kind: str, language: str = 'en') -> list[dict[str, Any]]:
        with self._open() as connection:
            rows = connection.execute(
                'SELECT * FROM profile_entries WHERE kind = ? ORDER BY position, id', (kind,)
            ).fetchall()

        return [self._entry(row, language) for row in rows]

    def projects(self, language: str = 'en') -> list[dict[str, Any]]:
        with self._open() as connection:
            rows = connection.execute(
                'SELECT * FROM profile_projects ORDER BY position, id'
            ).fetchall()

        return [self._project(row, language) for row in rows]

    def material(self, language: str) -> ProfileMaterial:
        return ProfileMaterial(
            experience=self.entries('experience', language),
            education=self.entries('education', language),
            courses=self.entries('course', language),
            certificates=self.entries('certificate', language),
            projects=self.projects(language),
        )

    def raw(self) -> dict[str, Any]:
        """The profile untranslated, which is what the fidelity check compares against.

        A period translated into another language is not an invention, and only
        the untranslated record can tell those two apart.
        """
        with self._open() as connection:
            entries = connection.execute('SELECT * FROM profile_entries ORDER BY position, id').fetchall()
            projects = connection.execute('SELECT * FROM profile_projects ORDER BY position, id').fetchall()

        def unpack(row: sqlite3.Row) -> dict[str, Any]:
            return {
                'title': _loads(row['title'], {}),
                'organization': _loads(row['organization'], {}),
                'period': _loads(row['period'], {}),
                'description': _loads(row['description'], {}),
                'tags': _loads(row['tags'], []),
            }

        by_kind: dict[str, list[dict[str, Any]]] = {kind: [] for kind in ENTRY_KINDS}

        for row in entries:
            by_kind.setdefault(row['kind'], []).append(unpack(row))

        return {
            'experience': by_kind['experience'],
            'education': by_kind['education'],
            # Merged for the check, as they are merged on the resume.
            'certificates': [*by_kind['certificate'], *by_kind['course']],
            'projects': [
                {
                    'title': _loads(row['title'], {}),
                    'description': _loads(row['description'], {}),
                    'technologies': _loads(row['technologies'], []),
                    'date': row['date'],
                    'link': row['link'],
                }
                for row in projects
            ],
        }

    @staticmethod
    def _entry(row: sqlite3.Row, language: str) -> dict[str, Any]:
        return {
            'id': row['id'],
            'title': _localise(_loads(row['title'], {}), language),
            'organization': _localise(_loads(row['organization'], {}), language),
            'period': _localise(_loads(row['period'], {}), language),
            'description': _localise(_loads(row['description'], {}), language),
            'tags': _loads(row['tags'], []),
        }

    @staticmethod
    def _project(row: sqlite3.Row, language: str) -> dict[str, Any]:
        return {
            'id': row['id'],
            'title': _localise(_loads(row['title'], {}), language),
            'description': _localise(_loads(row['description'], {}), language),
            'technologies': _loads(row['technologies'], []),
            'date': row['date'],
            'link': row['link'],
        }

    # -- Writing -------------------------------------------------------------

    def replace_section(self, section: str, content: Any, language: str = 'en') -> None:
        """Overwrite one section, in one transaction.

        ``language`` says which translation the incoming text is. A form edits
        one language at a time, and a plain string arriving from it is merged
        into whatever translations that record already had rather than replacing
        them — otherwise editing a Portuguese description would silently delete
        the English and Spanish ones, and the resume would come out in the wrong
        language a month later with nobody able to say why.

        Rows carry ids and keep them: an entry that arrives with an id is
        updated, one without is inserted, and one that is no longer in the list
        is deleted. Wiping the section and reinserting would be shorter and would
        renumber everything on every save, which is fine right up until anything
        else refers to a row.

        Order comes from the list itself. The client sends what it wants to see,
        top to bottom, and that becomes ``position``.
        """
        if section == 'header':
            self._replace_header(content)
        elif section == 'skills':
            self._replace_skills(content)
        elif section == 'languages':
            self._replace_languages(content)
        elif section == 'projects':
            self._replace_projects(content, language)
        elif section in SECTION_KINDS:
            self._replace_entries(SECTION_KINDS[section], content, language)
        else:
            raise ValueError(f'{section!r} is not a section of the profile.')

    def _replace_header(self, content: Any) -> None:
        fields = {str(key): str(value or '') for key, value in dict(content or {}).items()}

        with self._open() as connection:
            connection.execute('DELETE FROM profile_header')
            connection.executemany(
                'INSERT INTO profile_header (field, value) VALUES (?, ?)', fields.items()
            )

    def _replace_skills(self, content: Any) -> None:
        rows = [
            (str(item.get('label') or ''), str(item.get('technologies') or ''), position)
            for position, item in enumerate(content or [])
            if str(item.get('label') or '').strip()
        ]

        with self._open() as connection:
            connection.execute('DELETE FROM profile_skills')
            connection.executemany(
                'INSERT INTO profile_skills (label, technologies, position) VALUES (?, ?, ?)', rows
            )

    def _replace_languages(self, content: Any) -> None:
        rows = [
            (language, str(line), position)
            for language, lines in dict(content or {}).items()
            for position, line in enumerate(lines or [])
            if str(line).strip()
        ]

        with self._open() as connection:
            connection.execute('DELETE FROM profile_languages')
            connection.executemany(
                'INSERT INTO profile_languages (language, line, position) VALUES (?, ?, ?)', rows
            )

    def _replace_entries(self, kind: str, content: Any, language: str = 'en') -> None:
        existing = self._existing_translations('profile_entries')

        with self._open() as connection:
            keep = self._upsert(
                connection,
                table='profile_entries',
                columns=('title', 'organization', 'period', 'description', 'tags'),
                rows=[
                    (
                        item.get('id'),
                        (
                            self._merged(existing, item, 'title', language),
                            self._merged(existing, item, 'organization', language),
                            self._merged(existing, item, 'period', language),
                            self._merged(existing, item, 'description', language),
                            json.dumps(list(item.get('tags') or []), ensure_ascii=False),
                        ),
                        position,
                    )
                    for position, item in enumerate(content or [])
                ],
                extra_insert={'kind': kind},
            )

            self._delete_missing(connection, 'profile_entries', keep, where='kind = ?', args=(kind,))

    def _replace_projects(self, content: Any, language: str = 'en') -> None:
        existing = self._existing_translations('profile_projects')

        with self._open() as connection:
            keep = self._upsert(
                connection,
                table='profile_projects',
                columns=('title', 'description', 'technologies', 'date', 'link'),
                rows=[
                    (
                        item.get('id'),
                        (
                            self._merged(existing, item, 'title', language),
                            self._merged(existing, item, 'description', language),
                            json.dumps(list(item.get('technologies') or []), ensure_ascii=False),
                            str(item.get('date') or ''),
                            str(item.get('link') or ''),
                        ),
                        position,
                    )
                    for position, item in enumerate(content or [])
                ],
            )

            self._delete_missing(connection, 'profile_projects', keep)

    def _existing_translations(self, table: str) -> dict[int, dict[str, Any]]:
        """What each row says today, so an edit can be merged into it."""
        with self._open() as connection:
            rows = connection.execute(f'SELECT * FROM {table}').fetchall()  # noqa: S608 - fixed names

        # `.keys()` is sqlite3.Row's column list, not a dict's.
        return {row['id']: dict(zip(row.keys(), row, strict=True)) for row in rows}

    @classmethod
    def _merged(
        cls,
        existing: dict[int, dict[str, Any]],
        item: dict[str, Any],
        field: str,
        language: str,
    ) -> str:
        """The stored value for one field, with this edit folded in.

        A map arriving from the client replaces everything -- that is a caller
        that knows about translations. A plain string only touches the language
        being edited.
        """
        value = item.get(field)

        if isinstance(value, dict):
            return json.dumps(
                {key: str(text) for key, text in value.items() if str(text).strip()},
                ensure_ascii=False,
            )

        current = _loads((existing.get(int(item.get('id') or 0)) or {}).get(field, '{}'), {})
        translations = dict(current) if isinstance(current, dict) else {}
        text = str(value or '').strip()

        if text:
            translations[language] = text
        else:
            translations.pop(language, None)

        return json.dumps(translations, ensure_ascii=False)

    @staticmethod
    def _upsert(
        connection: sqlite3.Connection,
        *,
        table: str,
        columns: tuple[str, ...],
        rows: list[tuple[Any, tuple[Any, ...], int]],
        extra_insert: dict[str, Any] | None = None,
    ) -> list[int]:
        """Update the rows that have an id, insert the ones that do not."""
        kept = []
        assignments = ', '.join(f'{column} = ?' for column in columns)
        extra = extra_insert or {}
        insert_columns = (*columns, 'position', *extra)
        placeholders = ', '.join('?' for _ in insert_columns)

        for row_id, values, position in rows:
            if row_id:
                connection.execute(
                    f'UPDATE {table} SET {assignments}, position = ? WHERE id = ?',  # noqa: S608
                    (*values, position, row_id),
                )
                kept.append(int(row_id))

                continue

            cursor = connection.execute(
                f'INSERT INTO {table} ({", ".join(insert_columns)}) VALUES ({placeholders})',  # noqa: S608
                (*values, position, *extra.values()),
            )
            kept.append(int(cursor.lastrowid or 0))

        return kept

    @staticmethod
    def _delete_missing(
        connection: sqlite3.Connection,
        table: str,
        keep: list[int],
        *,
        where: str = '1=1',
        args: tuple[Any, ...] = (),
    ) -> None:
        """Whatever the client did not send back was removed in the form."""
        placeholders = ', '.join('?' for _ in keep) or 'NULL'
        connection.execute(
            f'DELETE FROM {table} WHERE {where} AND id NOT IN ({placeholders})',  # noqa: S608
            (*args, *keep),
        )
