"""Running the migrations, from the application rather than from a shell.

The schema used to be one idempotent SQL string executed on every boot by every
process. That was safe precisely because it was idempotent: three workers racing
to `CREATE TABLE IF NOT EXISTS` is three no-ops. Migrations are not idempotent,
and two workers running `upgrade head` against the same empty `alembic_version`
both decide they are the one to apply it.

So this holds a **Postgres advisory lock** for the length of the upgrade. The
first process in takes it and migrates; the others block, and by the time they
are let in the version table says there is nothing to do. It is a session lock
on a connection of its own rather than the transactional one in ``Database``:
the upgrade opens and closes its own transactions -- one per revision -- and a
lock scoped to a transaction would be released by the first of them.

**Why on boot at all.** Because the alternative is a laptop that answers 500 to
everything until somebody remembers a command, and a compose stack that needs a
sidecar to run one. A deployment that would rather migrate as its own stage sets
``MIGRATE_ON_BOOT=false``, and then this module's other job matters: the
application refuses to start against a database that is behind, which is a
better failure than discovering it one query at a time.
"""

from __future__ import annotations

import logging
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = ROOT / 'migrations'

#: The advisory lock every process contends for. An arbitrary constant, and the
#: only requirement is that nothing else in this database picks the same one --
#: `Database.locked` hashes owner strings into the same space, so this is chosen
#: far from anything `hashtext` is likely to produce for a UUID.
LOCK_KEY = 4_120_240_908


class SchemaOutOfDate(RuntimeError):
    """The database is behind and this process was told not to migrate it."""


def _config(dsn: str) -> Config:
    config = Config()
    config.set_main_option('script_location', str(MIGRATIONS))
    # Read by `env.py`, in preference to the environment. Explicit because the
    # test suite migrates a throwaway schema whose DSN is not `DATABASE_URL`.
    config.attributes['dsn'] = dsn

    return config


def _heads() -> set[str]:
    return set(ScriptDirectory.from_config(_config('')).get_heads())


def sqlalchemy_url(dsn: str) -> str:
    """The same address, spelled for SQLAlchemy.

    A bare ``postgresql://`` means psycopg2 to SQLAlchemy, and this project
    installs psycopg 3. Naming the driver is what lets one DSN in the
    environment serve both the pool and the migrations.
    """
    for prefix in ('postgresql://', 'postgres://'):
        if dsn.startswith(prefix):
            return dsn.replace(prefix, 'postgresql+psycopg://', 1)

    return dsn


def current_revision(dsn: str) -> str | None:
    """What this database says it is at, or ``None`` for one never migrated.

    Through SQLAlchemy rather than psycopg directly: ``MigrationContext`` wants
    a connection that can name its own dialect, and a raw driver connection
    cannot.
    """
    engine = create_engine(sqlalchemy_url(dsn), poolclass=NullPool)

    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()


def is_at_head(dsn: str) -> bool:
    return current_revision(dsn) in _heads()


def migrate(dsn: str) -> None:
    """Bring the database to head, once, however many processes ask at once."""
    # Autocommit: a session advisory lock taken inside a transaction that
    # Alembic then commits would be released halfway through the upgrade.
    with psycopg.connect(dsn, autocommit=True) as lock:
        lock.execute('SELECT pg_advisory_lock(%s)', (LOCK_KEY,))

        try:
            before = current_revision(dsn)
            command.upgrade(_config(dsn), 'head')
            after = current_revision(dsn)

            if before != after:
                log.info('Migrated the schema from %s to %s', before or 'nothing', after)
        finally:
            lock.execute('SELECT pg_advisory_unlock(%s)', (LOCK_KEY,))


def ensure_current(dsn: str, *, migrate_on_boot: bool) -> None:
    """Either bring the schema up, or refuse to run against an old one."""
    if migrate_on_boot:
        migrate(dsn)

        return

    if not is_at_head(dsn):
        raise SchemaOutOfDate(
            f'This database is at {current_revision(dsn) or "no revision"} and the code '
            f'expects {", ".join(sorted(_heads())) or "none"}. Run `alembic upgrade head`, '
            'or set MIGRATE_ON_BOOT=true to have the application do it.'
        )


__all__ = ['SchemaOutOfDate', 'current_revision', 'ensure_current', 'is_at_head', 'migrate']
