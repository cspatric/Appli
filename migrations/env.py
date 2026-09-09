"""How Alembic reaches the database.

Two things here are not the template's defaults, and both are deliberate.

**The URL comes from ``Settings``, never from ``alembic.ini``.** The application
reads ``DATABASE_URL`` from the environment and so does everything else in the
compose file; a second copy of the address in an ini file is a second thing to
get wrong, and the one that is wrong is always the one nobody looked at. The ini
keeps a placeholder so ``alembic`` still runs standalone, and this overwrites it.

**The driver is named explicitly.** SQLAlchemy reads a bare ``postgresql://``
URL as psycopg2, which this project does not install -- it uses psycopg 3. The
scheme is rewritten to ``postgresql+psycopg://`` on the way past, so the same
DSN string works for the pool and for Alembic without anybody maintaining two of
them.

There is no ``target_metadata`` and no autogenerate. The stores are hand-written
SQL over psycopg with no ORM models to compare a database against, so every
revision here is written by hand. That is the honest arrangement: autogenerate
against no metadata would confidently propose dropping every table.
"""

from __future__ import annotations

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# Alembic runs this file directly, so the repository is not on the path yet.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402 - after the path is fixed

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def database_url() -> str:
    """The DSN to migrate, spelled for SQLAlchemy.

    An explicit one wins: ``migrate.py`` passes the address it was given through
    ``config.attributes``, which is how the test suite migrates a throwaway
    schema that is not the one in the environment. Everything else falls back to
    the application's own settings.
    """
    url = config.attributes.get('dsn') or Settings().database_url

    if url.startswith('postgresql://'):
        return url.replace('postgresql://', 'postgresql+psycopg://', 1)

    if url.startswith('postgres://'):
        return url.replace('postgres://', 'postgresql+psycopg://', 1)

    return url


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of running it, for a reviewed deploy."""
    context.configure(
        url=database_url(),
        literal_binds=True,
        dialect_opts={'paramstyle': 'named'},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section['sqlalchemy.url'] = database_url()

    # `NullPool`: this connects, migrates and exits. A pool would be machinery
    # for a second connection that never arrives.
    engine = engine_from_config(section, prefix='sqlalchemy.', poolclass=pool.NullPool)

    with engine.connect() as connection:
        context.configure(connection=connection, transaction_per_migration=True)

        with context.begin_transaction():
            context.run_migrations()

    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
