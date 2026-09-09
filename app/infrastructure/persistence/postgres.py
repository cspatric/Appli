"""The connection to Postgres, and the transaction discipline around it.

One pool per process, shared by every store. Five pools would open five times
the connections for a server that handles one request at a time, and Postgres
charges for a connection whether it is busy or not -- it forks a backend per
one, which is the whole reason pooling exists here and did not with SQLite.

``connect()`` is a transaction, not just a connection: psycopg commits when the
block exits cleanly and rolls back when it raises. Every store is written
against that, so a half-finished write cannot survive an exception.

``locked()`` is the other half, and it is what replaced ``BEGIN IMMEDIATE``.
SQLite had one write lock for the whole file, so serialising two spends of the
same balance meant serialising every write in the application. A Postgres
advisory lock is taken on a key -- the owner -- and released by the commit, so
two people spending their own credits no longer wait on each other while two
requests spending the *same* balance still do.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from .migrate import ensure_current

log = logging.getLogger(__name__)

#: How long to wait for Postgres on the way up. Long enough for a container that
#: is still running its first-boot initialisation, short enough that a genuinely
#: absent database is reported rather than hung on.
STARTUP_TIMEOUT = 30.0

#: Connections kept open. The ceiling is what one process can ever hold: the
#: request threads plus the generating thread, with room to spare. It is far
#: below Postgres's own ``max_connections``, which is the number that matters
#: once there is more than one process.
POOL_MINIMUM = 1
POOL_MAXIMUM = 10


class Database:
    """A pool, the schema, and two ways to open a transaction."""

    def __init__(self, dsn: str, *, maximum: int = POOL_MAXIMUM) -> None:
        self._dsn = dsn
        self._pool: ConnectionPool[Connection[DictRow]] = ConnectionPool(
            dsn,
            min_size=POOL_MINIMUM,
            max_size=maximum,
            kwargs={'row_factory': dict_row},
            # Handed out only after a liveness check. Postgres closes idle
            # connections, and a restart of the database invalidates every one
            # in the pool -- without this the first request after that gets the
            # error instead of a fresh connection.
            check=ConnectionPool.check_connection,
            open=False,
            name='resume',
        )

    @property
    def dsn(self) -> str:
        return self._dsn

    def start(self, *, migrate_on_boot: bool = True) -> None:
        """Open the pool and make sure the schema is current.

        Called once, from the composition root. Failing here rather than on the
        first request is deliberate: a server that answers 500 to everything
        because it never had a database is harder to diagnose than one that did
        not start.

        This used to execute one idempotent SQL file. It runs the migrations
        now, which is the same promise kept a harder way: the file could add a
        table but never change one, and a column that needed changing had to be
        added beside the old one and the old one left behind.
        """
        self._pool.open(wait=True, timeout=STARTUP_TIMEOUT)
        ensure_current(self._dsn, migrate_on_boot=migrate_on_boot)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connect(self) -> Iterator[Connection[DictRow]]:
        """One transaction: committed on a clean exit, rolled back on an exception."""
        with self._pool.connection() as connection:
            yield connection

    @contextmanager
    def locked(self, key: str) -> Iterator[Connection[DictRow]]:
        """One transaction that holds an advisory lock on ``key`` throughout.

        ``pg_advisory_xact_lock`` rather than the session-scoped version: the
        transaction's end releases it, so there is no path -- no exception, no
        early return, no forgotten call -- that leaves the lock held by a
        connection the pool then hands to somebody else.

        ``hashtext`` maps the key onto the bigint the lock takes. A collision
        would make two unrelated owners wait on each other, which costs a
        moment and breaks nothing; the alternative, a lock table with a row per
        owner, buys correctness that is not missing.
        """
        with self.connect() as connection:
            connection.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', (key,))

            yield connection


def stamp(value: Any) -> str:
    """A ``timestamptz`` as the ISO-8601 string the domain works in.

    The columns are real timestamps -- so ``ORDER BY`` sorts chronologically and
    an index on one is useful -- while ``Resume.created_at`` and friends stay
    strings, formatted by the presentation layer and compared by the domain.
    Converting here, at the edge, is what keeps that choice from rippling into
    every model and every test.
    """
    return value.isoformat(timespec='seconds') if value is not None else ''
