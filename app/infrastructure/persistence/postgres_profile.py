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
from psycopg.sql import SQL, Identifier
from psycopg.types.json import Jsonb

from ...config import LANGUAGES
from ...domain.models import ProfileMaterial
from .postgres import Database

#: The four kinds of dated record, in the order a resume shows them.
ENTRY_KINDS = ('experience', 'education', 'course', 'certificate')

#: Every table a profile is spread across, which is what a deletion has to
#: cover. A literal tuple, not a query against the catalogue: these names are
#: interpolated into SQL, and the only safe source for that is this file.
PROFILE_TABLES = (
    'profile_header',
    'profile_skills',
    'profile_languages',
    'profile_entries',
    'profile_projects',
    'profile_roadmap',
)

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
    """One account's profile, read and written.

    Every statement in this class is scoped by owner, and that is the point of
    the class rather than a detail of it. These tables had no owner at all
    once — one profile per deployment, which was true when there was one person
    — and the moment accounts existed that meant every account reading and
    overwriting the same name, the same jobs and the same roadmap.

    ``owner`` is ``None`` for a deployment with no sign-in, which is a real
    configuration: it is one account, not "everybody". Matching is
    ``IS NOT DISTINCT FROM`` so NULL finds NULL and never finds a signed-in
    owner — plain ``= NULL`` would match nothing and quietly empty the profile
    of the only account such a deployment has.
    """

    def __init__(self, database: Database, owner: str | None = None) -> None:
        self._db = database
        self._owner = owner

    def for_owner(self, owner: str | None) -> PostgresProfileRepository:
        """The same repository, bound to one account.

        A new instance rather than a mutated one: the container builds this
        once and hands it to the renderer, the selector and the routes, and a
        shared object whose owner could be changed under them is the same bug
        in a new place.
        """
        return PostgresProfileRepository(self._db, owner)

    # -- Reading -------------------------------------------------------------

    def is_empty(self) -> bool:
        """Nothing has been imported or entered yet."""
        with self._db.connect() as connection:
            header = connection.execute(
                'SELECT COUNT(*) AS total FROM profile_header'
                ' WHERE owner IS NOT DISTINCT FROM %s',
                (self._owner,),
            ).fetchone()
            entries = connection.execute(
                'SELECT COUNT(*) AS total FROM profile_entries'
                ' WHERE owner IS NOT DISTINCT FROM %s',
                (self._owner,),
            ).fetchone()

        return (
            header is not None
            and entries is not None
            and header['total'] == 0
            and entries['total'] == 0
        )

    def header(self, language: str = 'en') -> dict[str, str]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT field, value FROM profile_header WHERE owner IS NOT DISTINCT FROM %s',
                (self._owner,),
            ).fetchall()

        return {row['field']: _localise(_maybe_json(row['value']), language) for row in rows}

    def skills(self) -> dict[str, str]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT label, technologies FROM profile_skills'
                ' WHERE owner IS NOT DISTINCT FROM %s ORDER BY position, id',
                (self._owner,),
            ).fetchall()

        return {row['label']: row['technologies'] for row in rows}

    def roadmap(self) -> list[dict[str, Any]]:
        """The learning path, top to bottom.

        Read by the roadmap page and by nothing that builds a resume -- see the
        table's own comment for why that separation is the whole point.
        """
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT skill, learned, note FROM profile_roadmap'
                ' WHERE owner IS NOT DISTINCT FROM %s ORDER BY position, id',
                (self._owner,),
            ).fetchall()

        return [
            {'skill': row['skill'], 'learned': bool(row['learned']), 'note': row['note']}
            for row in rows
        ]

    def languages(self) -> list[dict[str, Any]]:
        """Every spoken language as ``{name, level}``, names untranslated.

        The structured read, for the page that edits them. ``name`` is the full
        translation map — the editor writes one language at a time and must not
        erase the other two, which is the same reason the entry editor gets raw
        maps.
        """
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT name, level FROM profile_languages'
                ' WHERE owner IS NOT DISTINCT FROM %s ORDER BY position, id',
                (self._owner,),
            ).fetchall()

        return [{'name': row['name'] or {}, 'level': row['level'] or ''} for row in rows]

    def spoken_languages(self, language: str) -> list[str]:
        """The lines a resume prints: "Inglês — B2".

        Composed here rather than stored, which is the whole point of the
        change: the level is a code that is the same in every language, so
        keeping it inside a translated sentence meant writing it three times and
        parsing it back out to show it in a dropdown.
        """
        found = []

        for row in self.languages():
            name = _localise(row['name'], language)

            if not name:
                continue

            level = str(row['level'] or '').strip()
            found.append(f'{name} — {level}' if level else name)

        return found

    def entries(self, kind: str, language: str = 'en') -> list[dict[str, Any]]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT * FROM profile_entries WHERE owner IS NOT DISTINCT FROM %s AND kind = %s'
                ' ORDER BY position, id',
                (self._owner, kind),
            ).fetchall()

        return [self._entry(row, language) for row in rows]

    def projects(self, language: str = 'en') -> list[dict[str, Any]]:
        with self._db.connect() as connection:
            rows = connection.execute(
                'SELECT * FROM profile_projects WHERE owner IS NOT DISTINCT FROM %s'
                ' ORDER BY position, id',
                (self._owner,),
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
                'SELECT * FROM profile_entries WHERE owner IS NOT DISTINCT FROM %s'
                ' ORDER BY position, id',
                (self._owner,),
            ).fetchall()
            projects = connection.execute(
                'SELECT * FROM profile_projects WHERE owner IS NOT DISTINCT FROM %s'
                ' ORDER BY position, id',
                (self._owner,),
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
            self._replace_languages(content, language)
        elif section == 'projects':
            self._replace_projects(content, language)
        elif section == 'roadmap':
            self._replace_roadmap(content)
        elif section in SECTION_KINDS:
            self._replace_entries(SECTION_KINDS[section], content, language)
        else:
            raise ValueError(f'{section!r} is not a section of the profile.')

    def _replace_header(self, content: Any) -> None:
        fields = {str(key): str(value or '') for key, value in dict(content or {}).items()}

        with self._db.connect() as connection:
            # Scoped, like every other statement here. Unscoped, one account
            # saving its own name deleted the name of every other account —
            # which is not a leak, it is data loss.
            connection.execute(
                'DELETE FROM profile_header WHERE owner IS NOT DISTINCT FROM %s', (self._owner,)
            )
            with connection.cursor() as cursor:
                cursor.executemany(
                    'INSERT INTO profile_header (owner, field, value) VALUES (%s, %s, %s)',
                    [(self._owner, field, value) for field, value in fields.items()],
                )

    def _replace_skills(self, content: Any) -> None:
        rows = [
            (
                self._owner,
                str(item.get('label') or ''),
                str(item.get('technologies') or ''),
                position,
            )
            for position, item in enumerate(content or [])
            if str(item.get('label') or '').strip()
        ]

        with self._db.connect() as connection:
            connection.execute(
                'DELETE FROM profile_skills WHERE owner IS NOT DISTINCT FROM %s', (self._owner,)
            )
            with connection.cursor() as cursor:
                cursor.executemany(
                    'INSERT INTO profile_skills (owner, label, technologies, position)'
                    ' VALUES (%s, %s, %s, %s)',
                    rows,
                )

    def _replace_roadmap(self, content: Any) -> None:
        """Replaced whole, like the skills.

        Nothing else refers to a step and no field on it is translated, so there
        is no id worth preserving and no other language to merge into -- and the
        order the client sends is the order the path is walked.
        """
        rows = [
            (
                self._owner,
                str(item.get('skill') or '').strip(),
                bool(item.get('learned')),
                str(item.get('note') or ''),
                position,
            )
            for position, item in enumerate(content or [])
            if str(item.get('skill') or '').strip()
        ]

        with self._db.connect() as connection:
            connection.execute(
                'DELETE FROM profile_roadmap WHERE owner IS NOT DISTINCT FROM %s', (self._owner,)
            )
            with connection.cursor() as cursor:
                cursor.executemany(
                    'INSERT INTO profile_roadmap (owner, skill, learned, note, position)'
                    ' VALUES (%s, %s, %s, %s, %s)',
                    rows,
                )

    def _replace_languages(self, content: Any, language: str = 'en') -> None:
        """Rewrite the spoken languages from ``[{name, level}]``.

        ``name`` arrives either as a full translation map — from a caller that
        knows about translations — or as a plain string, which touches only the
        language being edited and leaves the other two alone. That is the same
        rule every other translated field follows; see ``_merged``.
        """
        rows = []

        for position, item in enumerate(content or []):
            # A whole item can arrive as a plain string -- `'Português: Nativo'`
            # -- which is what the YAML seed carries and what this stored before
            # a language grew a `level` of its own. Read as the name, so an old
            # profile still imports instead of raising on `.get`.
            item = {'name': item} if isinstance(item, str) else item
            raw = (item or {}).get('name')
            name = (
                {code: str(text) for code, text in raw.items() if str(text).strip()}
                if isinstance(raw, dict)
                else {language: str(raw or '').strip()}
            )

            if not any(name.values()):
                continue

            rows.append((
                self._owner, Jsonb(name), str((item or {}).get('level') or '').strip(), position,
            ))

        with self._db.connect() as connection:
            connection.execute(
                'DELETE FROM profile_languages WHERE owner IS NOT DISTINCT FROM %s', (self._owner,)
            )
            with connection.cursor() as cursor:
                cursor.executemany(
                    'INSERT INTO profile_languages (owner, name, level, position)'
                    ' VALUES (%s, %s, %s, %s)',
                    rows,
                )

    def _replace_entries(self, kind: str, content: Any, language: str = 'en') -> None:
        with self._db.connect() as connection:
            existing = self._existing(connection, 'profile_entries', self._owner)
            keep = self._upsert(
                connection,
                table='profile_entries',
                columns=('title', 'organization', 'period', 'description', 'tags'),
                owner=self._owner,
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
                connection,
                'profile_entries',
                keep,
                where='owner IS NOT DISTINCT FROM %s AND kind = %s',
                args=(self._owner, kind),
            )

    def _replace_projects(self, content: Any, language: str = 'en') -> None:
        with self._db.connect() as connection:
            existing = self._existing(connection, 'profile_projects', self._owner)
            keep = self._upsert(
                connection,
                table='profile_projects',
                columns=('title', 'description', 'technologies', 'date', 'link'),
                owner=self._owner,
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

            self._delete_missing(
                connection,
                'profile_projects',
                keep,
                where='owner IS NOT DISTINCT FROM %s',
                args=(self._owner,),
            )

    # -- Forgetting ----------------------------------------------------------

    def forget(self, owner: str) -> int:
        """Delete one account's profile, and answer how many rows went.

        Here because the profile became personal data the day it grew an owner
        column. While there was one profile per deployment, closing an account
        could leave it standing — it belonged to the deployment. Now it is
        somebody's name, address, telephone number, employers and study plan,
        which is the most identifying material in the database and precisely
        what a deletion request is asking about.

        ``owner`` is required rather than taken from the binding: an unbound
        repository has ``None``, and ``None`` is a real account in a deployment
        with no sign-in. A forget that silently emptied it would be the worst
        possible reading of a missing argument.
        """
        deleted = 0

        with self._db.connect() as connection:
            for table in PROFILE_TABLES:
                result = connection.execute(
                    SQL('DELETE FROM {} WHERE owner = %s').format(Identifier(table)),
                    (owner,),
                )
                deleted += result.rowcount if result.rowcount and result.rowcount > 0 else 0

        return deleted

    @staticmethod
    def _existing(
        connection: Connection[DictRow], table: str, owner: str | None
    ) -> dict[int, dict[str, Any]]:
        """What each row of this account's says today, so an edit can be merged into it.

        Read on the caller's connection, inside the same transaction as the
        write that uses it. On its own connection -- which is what the SQLite
        version did -- it was a read of committed state that another writer
        could change before the merge landed.

        Scoped by owner, and that matters beyond tidiness: this map is what an
        incoming id is looked up in, so an unscoped one would let an id from
        another account be merged into and then updated.
        """
        rows = connection.execute(
            SQL('SELECT * FROM {} WHERE owner IS NOT DISTINCT FROM %s').format(Identifier(table)),
            (owner,),
        ).fetchall()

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
        owner: str | None,
        extra_insert: dict[str, Any] | None = None,
    ) -> list[int]:
        """Update the rows that have an id, insert the ones that do not.

        The update is scoped by owner as well as by id. An id arrives in a
        request body, which means it arrives from whoever is typing: without the
        owner in the WHERE, sending somebody else's row id would overwrite their
        record with yours.
        """
        kept = []
        # Composed rather than interpolated: every column name here is a
        # literal from the call site, and ``Identifier`` is what keeps that true
        # for the next call site as well.
        assignments = SQL(', ').join(SQL('{} = %s').format(Identifier(column)) for column in columns)
        extra = {'owner': owner, **(extra_insert or {})}
        insert_columns = (*columns, 'position', *extra)

        for row_id, values, position in rows:
            if row_id:
                updated = connection.execute(
                    SQL(
                        'UPDATE {} SET {}, position = %s'
                        ' WHERE id = %s AND owner IS NOT DISTINCT FROM %s RETURNING id'
                    ).format(Identifier(table), assignments),
                    (*values, position, row_id, owner),
                ).fetchone()

                # A row that is not this account's updates nothing, and is not
                # kept either — so the delete below does not spare it and the
                # section ends up as the client sent it, minus the trespass.
                if updated is not None:
                    kept.append(int(row_id))

                continue

            created = connection.execute(
                SQL('INSERT INTO {} ({}) VALUES ({}) RETURNING id').format(
                    Identifier(table),
                    SQL(', ').join(Identifier(column) for column in insert_columns),
                    SQL(', ').join(SQL('%s') for _ in insert_columns),
                ),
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
            SQL('DELETE FROM {} WHERE {} AND id <> ALL(%s)').format(Identifier(table), SQL(where)),
            (*args, keep),
        )
