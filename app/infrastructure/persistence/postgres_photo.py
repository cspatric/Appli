"""The profile photograph, in Postgres.

One row per account, replaced rather than versioned: nobody wants the history of
their own avatar, and a table that grows one row per change is a table that grows
forever for a picture that is only ever read as "the current one".

``keep_chosen`` is what makes a sign-in able to refresh a provider's avatar
without ever overwriting one somebody picked on purpose. It is a condition in
the ``ON CONFLICT`` rather than a read followed by a write, so two sign-ins
landing together cannot both decide the row is missing.

Implements ``PhotoStore``.
"""

from __future__ import annotations

from ...domain.photos import Photo
from .postgres import Database, stamp


class PostgresPhotos:
    """Profile photographs in Postgres."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def get(self, owner: str | None) -> Photo | None:
        with self._db.connect() as connection:
            row = connection.execute(
                'SELECT mime, bytes, source, updated_at FROM profile_photo '
                'WHERE owner IS NOT DISTINCT FROM %s',
                (owner,),
            ).fetchone()

        if row is None:
            return None

        return Photo(
            mime=str(row['mime']),
            data=bytes(row['bytes']),
            source=str(row['source']),
            updated_at=stamp(row['updated_at']),
        )

    def put(self, owner: str | None, photo: Photo, *, keep_chosen: bool = False) -> bool:
        """Store this photograph. Answers whether it was actually written.

        ``keep_chosen`` leaves an uploaded picture alone. That is the difference
        between "this account has signed in again, take the provider's avatar if
        there is nothing better" and "this person has chosen a picture".
        """
        # Two statements written out rather than one with a conditional tail.
        # The difference is three words of SQL and it keeps every query in this
        # file a literal -- which is what makes "no query here is built from a
        # string" checkable by reading rather than by arguing.
        upsert = (
            'INSERT INTO profile_photo (owner, mime, bytes, source, updated_at) '
            'VALUES (%s, %s, %s, %s, now()) '
            'ON CONFLICT (owner) DO UPDATE SET '
            'mime = EXCLUDED.mime, bytes = EXCLUDED.bytes, '
            'source = EXCLUDED.source, updated_at = now() '
            'RETURNING 1 AS written'
        )
        upsert_unless_chosen = (
            'INSERT INTO profile_photo (owner, mime, bytes, source, updated_at) '
            'VALUES (%s, %s, %s, %s, now()) '
            'ON CONFLICT (owner) DO UPDATE SET '
            'mime = EXCLUDED.mime, bytes = EXCLUDED.bytes, '
            'source = EXCLUDED.source, updated_at = now() '
            "WHERE profile_photo.source <> 'upload' "
            'RETURNING 1 AS written'
        )

        with self._db.connect() as connection:
            row = connection.execute(
                upsert_unless_chosen if keep_chosen else upsert,
                (owner, photo.mime, photo.data, photo.source),
            ).fetchone()

        return row is not None

    def forget(self, owner: str | None) -> int:
        with self._db.connect() as connection:
            rows = connection.execute(
                'DELETE FROM profile_photo WHERE owner IS NOT DISTINCT FROM %s RETURNING 1',
                (owner,),
            ).fetchall()

        return len(rows)
