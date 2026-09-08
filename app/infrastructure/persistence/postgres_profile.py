"""The profile, in the database.

It used to live in ``profile.yaml``, and the argument for that was version
control: a file gets history, review and diffs. What it does not get is an edit
form, and a profile that can only be changed by opening an editor is a profile
that goes stale. The file is still here, as a seed -- the first run imports it --
but the database is the source of truth from then on.

The shape follows what the domain already has. Experience, education, courses and
certificates are one table with a ``kind``, because they are the same record with
different labels: a title, an organisation, a period, a description. Projects
have their own, because they carry technologies and a link instead. Header is
key/value, and skills and spoken languages are small ordered lists.

Translated fields are ``jsonb`` maps of language to string -- the same
``{pt, en, es}`` the YAML used -- so a resume can still be generated in three
languages from one profile. They are real jsonb rather than serialised strings,
which is what removed the ``_loads`` helper this module used to need on every
read: a text column can hold something that is not JSON, so every access had to
be defensive. The one exception is ``profile_header.value``, which stays text
because a header field may honestly be either a bare string or a map.

Implements ``ProfileReader`` and ``ProfileWriter``.
"""

from __future__ import annotations

import json
from typing import Any

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from ...config import LANGUAGES
from ...domain.models import ProfileMaterial
from .postgres import Database

#: The four kinds of dated record, in the order a resume shows them.
ENTRY_KINDS = ('experience', 'education', 'course', 'certificate')

#: How a section name in the API maps onto a row kind.
SECTION_KINDS = {
    'experience': 'experience',
    'education': 'education',
    'courses': 'course',
    'certificates': 'certificate',
}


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


def _maybe_json(raw: Any) -> Any:
    """A header value, which is either a JSON map or the string it looks like."""
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


class PostgresProfileRepository:
    """The profile, read and written."""

    def __init__(self, database: Database) -> None:
        self._db = database

    # -- Reading -------------------------------------------------------------

    def is_empty(self) -> bool:
        """Nothing has been imported or entered yet."""
        with self._db.connect() as connection:
            header = connection.execute('SELECT COUNT(*) AS total FROM profile_header').fetchone()
            entries = connection.execute('SELECT COUNT(*) AS total FROM profile_entries').fetchone()

        return (
            header is not None
            and entries is not None
            and header['total'] == 0
            and entries['total'] == 0
        )

    def header(self, language: str = 'en') -> dict[str, str]:
        with self._db.connect() as connection:
            rows = connection.execute('SELECT field, value FROM profile_header').fetchall()

        return {row['field']: _localise(_maybe_json(row['value']), language) for row in rows}

    def skills(self) -> dict[str, str]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT label, technologies FROM profile_skills ORDER BY position, id'
            ).fetchall()

        return {row['label']: row['technologies'] for row in rows}

    def spoken_languages(self, language: str) -> list[str]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT line FROM profile_languages WHERE language = %s ORDER BY position, id',
                (language,),
            ).fetchall()

            if not rows:
                rows = connection.execute(
                    'SELECT line FROM profile_languages WHERE language = %s ORDER BY position, id',
                    ('en',),
                ).fetchall()

        return [row['line'] for row in rows]

    def entries(self, kind: str, language: str = 'en') -> list[dict[str, Any]]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT * FROM profile_entries WHERE kind = %s ORDER BY position, id', (kind,)
            ).fetchall()

        return [self._entry(row, language) for row in rows]

    def projects(self, language: str = 'en') -> list[dict[str, Any]]:
        with self._db.connect() as connection:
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
        with self._db.connect() as connection:
            entries = connection.execute(
                'SELECT * FROM profile_entries ORDER BY position, id'
            ).fetchall()
            projects = connection.execute(
                'SELECT * FROM profile_projects ORDER BY position, id'
            ).fetchall()

        by_kind: dict[str, list[dict[str, Any]]] = {kind: [] for kind in ENTRY_KINDS}

        for row in entries:
            by_kind.setdefault(row['kind'], []).append({
                'title': row['title'],
                'organization': row['organization'],
                'period': row['period'],
                'description': row['description'],
                'tags': row['tags'],
            })

        return {
            'experience': by_kind['experience'],
            'education': by_kind['education'],
            # Merged for the check, as they are merged on the resume.
            'certificates': [*by_kind['certificate'], *by_kind['course']],
            'projects': [
                {
                    'title': row['title'],
                    'description': row['description'],
                    'technologies': row['technologies'],
                    'date': row['date'],
                    'link': row['link'],
                }
                for row in projects
            ],
        }

    @staticmethod
    def _entry(row: dict[str, Any], language: str) -> dict[str, Any]:
        return {
            'id': row['id'],
            'title': _localise(row['title'], language),
            'organization': _localise(row['organization'], language),
            'period': _localise(row['period'], language),
            'description': _localise(row['description'], language),
            'tags': row['tags'],
        }

    @staticmethod
    def _project(row: dict[str, Any], language: str) -> dict[str, Any]:
        return {
            'id': row['id'],
            'title': _localise(row['title'], language),
            'description': _localise(row['description'], language),
            'technologies': row['technologies'],
            'date': row['date'],
            'link': row['link'],
        }

    # -- Writing -------------------------------------------------------------

    def replace_section(self, section: str, content: Any, language: str = 'en') -> None:
        """Overwrite one section, in one transaction.

        ``language`` says which translation the incoming text is. A form edits
        one language at a time, and a plain string arriving from it is merged
        into whatever translations that record already had rather than replacing
        them -- otherwise editing a Portuguese description would silently delete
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

        with self._db.connect() as connection:
            connection.execute('DELETE FROM profile_header')
            with connection.cursor() as cursor:
                cursor.executemany(
                    'INSERT INTO profile_header (field, value) VALUES (%s, %s)',
                    list(fields.items()),
                )

    def _replace_skills(self, content: Any) -> None:
        rows = [
            (str(item.get('label') or ''), str(item.get('technologies') or ''), position)
            for position, item in enumerate(content or [])
            if str(item.get('label') or '').strip()
        ]

        with self._db.connect() as connection:
            connection.execute('DELETE FROM profile_skills')
            with connection.cursor() as cursor:
                cursor.executemany(
                    'INSERT INTO profile_skills (label, technologies, position) VALUES (%s, %s, %s)',
                    rows,
                )

    def _replace_languages(self, content: Any) -> None:
        rows = [
            (language, str(line), position)
            for language, lines in dict(content or {}).items()
            for position, line in enumerate(lines or [])
            if str(line).strip()
        ]

        with self._db.connect() as connection:
            connection.execute('DELETE FROM profile_languages')
            with connection.cursor() as cursor:
                cursor.executemany(
                    'INSERT INTO profile_languages (language, line, position) VALUES (%s, %s, %s)',
                    rows,
                )

    def _replace_entries(self, kind: str, content: Any, language: str = 'en') -> None:
        with self._db.connect() as connection:
            existing = self._existing(connection, 'profile_entries')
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
                            Jsonb(list(item.get('tags') or [])),
                        ),
                        position,
                    )
                    for position, item in enumerate(content or [])
                ],
                extra_insert={'kind': kind},
            )

            self._delete_missing(
                connection, 'profile_entries', keep, where='kind = %s', args=(kind,)
            )

    def _replace_projects(self, content: Any, language: str = 'en') -> None:
        with self._db.connect() as connection:
            existing = self._existing(connection, 'profile_projects')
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
                            Jsonb(list(item.get('technologies') or [])),
                            str(item.get('date') or ''),
                            str(item.get('link') or ''),
                        ),
                        position,
                    )
                    for position, item in enumerate(content or [])
                ],
            )

            self._delete_missing(connection, 'profile_projects', keep)

    @staticmethod
    def _existing(connection: Connection[DictRow], table: str) -> dict[int, dict[str, Any]]:
        """What each row says today, so an edit can be merged into it.

        Read on the caller's connection, inside the same transaction as the
        write that uses it. On its own connection -- which is what the SQLite
        version did -- it was a read of committed state that another writer
        could change before the merge landed.
        """
        rows = connection.execute(f'SELECT * FROM {table}').fetchall()  # noqa: S608 - fixed names

        return {row['id']: row for row in rows}

    @classmethod
    def _merged(
        cls,
        existing: dict[int, dict[str, Any]],
        item: dict[str, Any],
        field: str,
        language: str,
    ) -> Jsonb:
        """The stored value for one field, with this edit folded in.

        A map arriving from the client replaces everything -- that is a caller
        that knows about translations. A plain string only touches the language
        being edited.
        """
        value = item.get(field)

        if isinstance(value, dict):
            return Jsonb({key: str(text) for key, text in value.items() if str(text).strip()})

        current = (existing.get(int(item.get('id') or 0)) or {}).get(field)
        translations = dict(current) if isinstance(current, dict) else {}
        text = str(value or '').strip()

        if text:
            translations[language] = text
        else:
            translations.pop(language, None)

        return Jsonb(translations)

    @staticmethod
    def _upsert(
        connection: Connection[DictRow],
        *,
        table: str,
        columns: tuple[str, ...],
        rows: list[tuple[Any, tuple[Any, ...], int]],
        extra_insert: dict[str, Any] | None = None,
    ) -> list[int]:
        """Update the rows that have an id, insert the ones that do not."""
        kept = []
        assignments = ', '.join(f'{column} = %s' for column in columns)
        extra = extra_insert or {}
        insert_columns = (*columns, 'position', *extra)
        placeholders = ', '.join('%s' for _ in insert_columns)

        for row_id, values, position in rows:
            if row_id:
                connection.execute(
                    f'UPDATE {table} SET {assignments}, position = %s WHERE id = %s',  # noqa: S608
                    (*values, position, row_id),
                )
                kept.append(int(row_id))

                continue

            created = connection.execute(
                f'INSERT INTO {table} ({", ".join(insert_columns)}) '  # noqa: S608
                f'VALUES ({placeholders}) RETURNING id',
                (*values, position, *extra.values()),
            ).fetchone()
            kept.append(int(created['id']) if created else 0)

        return kept

    @staticmethod
    def _delete_missing(
        connection: Connection[DictRow],
        table: str,
        keep: list[int],
        *,
        where: str = 'true',
        args: tuple[Any, ...] = (),
    ) -> None:
        """Whatever the client did not send back was removed in the form.

        ``<> ALL(array)`` rather than ``NOT IN (...)``, and that is a bug fix
        rather than a translation. The old form built one placeholder per kept
        id and fell back to the literal ``NULL`` when there were none -- and
        ``id NOT IN (NULL)`` is unknown for every row, so it matched nothing.
        Emptying a section did not empty it. An empty array compares cleanly:
        every row is ``<> ALL`` of nothing.
        """
        connection.execute(
            f'DELETE FROM {table} WHERE {where} AND id <> ALL(%s)',  # noqa: S608
            (*args, keep),
        )
