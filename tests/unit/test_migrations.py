"""The schema arrives by migration, and does so exactly once.

Every other test in this suite gets its tables from ``Database.start()``, so the
migrations are exercised several hundred times a run without anybody asserting
on them. What is left worth pinning is the machinery around them: that a
database which already has the tables upgrades without complaint, that two
processes booting together do not both apply the same revision, and that an
installation told not to migrate itself refuses to run against a schema it does
not recognise rather than failing one query at a time.
"""

from __future__ import annotations

import importlib.util
import pathlib
import threading
import uuid
from typing import Any
from urllib.parse import quote

import psycopg
import pytest

from app.infrastructure.persistence.migrate import (
    SchemaOutOfDate,
    current_revision,
    ensure_current,
    is_at_head,
    migrate,
    sqlalchemy_url,
)
from app.infrastructure.persistence.postgres import Database

#: The repository root, for reaching the revision files directly.
ROOT = pathlib.Path(__file__).resolve().parents[2]


def baseline_sql() -> str:
    """The baseline revision's SQL, loaded from the file by path.

    By path rather than by import: ``migrations/versions`` is a directory
    Alembic scans, not a package, and giving it an ``__init__.py`` so a test
    could import from it would be shaping the migrations around the test.
    """
    spec = importlib.util.spec_from_file_location(
        'baseline', ROOT / 'migrations' / 'versions' / '0001_baseline.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module.BASELINE


@pytest.fixture
def blank(postgres: str) -> Any:
    """An empty schema of this test's own, never migrated."""
    name = f'mig_{uuid.uuid4().hex[:12]}'

    with psycopg.connect(postgres, autocommit=True) as connection:
        connection.execute(f'CREATE SCHEMA "{name}"')

    separator = '&' if '?' in postgres else '?'

    yield f'{postgres}{separator}options={quote(f"-csearch_path={name}")}'

    with psycopg.connect(postgres, autocommit=True) as connection:
        connection.execute(f'DROP SCHEMA "{name}" CASCADE')


def tables(dsn: str) -> int:
    with psycopg.connect(dsn) as connection:
        return connection.execute(
            'SELECT count(*) FROM information_schema.tables '
            'WHERE table_schema = current_schema()'
        ).fetchone()[0]


class TestBringingASchemaUp:
    def test_an_empty_database_is_at_no_revision(self, blank):
        assert current_revision(blank) is None
        assert not is_at_head(blank)

    def test_and_migrating_it_builds_the_whole_schema(self, blank):
        migrate(blank)

        assert is_at_head(blank)
        # The exact number will move; that it is a schema rather than an empty
        # database and a version table is the assertion.
        assert tables(blank) > 10

    def test_migrating_again_changes_nothing(self, blank):
        migrate(blank)
        was, count = current_revision(blank), tables(blank)
        migrate(blank)

        assert current_revision(blank) == was
        assert tables(blank) == count


class TestABaselineOnADatabaseThatPredatesIt:
    def test_applies_cleanly_over_existing_tables(self, blank):
        """The upgrade path for an installation older than Alembic.

        Its tables exist and its version table does not, so the baseline runs
        against a populated schema. It is a verbatim snapshot of the idempotent
        SQL those tables came from, which is what makes that a no-op instead of
        a pile of "already exists" errors — and what means nobody has to know
        about ``alembic stamp``.
        """
        # Stand in for the old world: the tables, no version row.
        with psycopg.connect(blank, autocommit=True) as connection:
            connection.execute(baseline_sql())

        assert current_revision(blank) is None

        migrate(blank)

        assert is_at_head(blank)

    def test_and_keeps_what_was_already_in_them(self, blank):
        with psycopg.connect(blank, autocommit=True) as connection:
            connection.execute(baseline_sql())
            connection.execute(
                "INSERT INTO profile_header (owner, field, value) VALUES (NULL, 'name', 'Kept')"
            )

        migrate(blank)

        with psycopg.connect(blank) as connection:
            row = connection.execute(
                "SELECT value FROM profile_header WHERE field = 'name'"
            ).fetchone()

        assert row[0] == 'Kept'


class TestTwoProcessesStartingTogether:
    def test_only_one_of_them_applies_it(self, blank):
        """The reason there is a lock at all.

        The old SQL file was safe under a race because it was idempotent; a
        migration is not. Both threads call the same entry point at the same
        moment, and the advisory lock is what turns that into one upgrade and
        one no-op rather than two attempts to insert the same version row.
        """
        failures: list[BaseException] = []

        def run() -> None:
            try:
                migrate(blank)
            except BaseException as failure:  # noqa: BLE001 - reported, not swallowed
                failures.append(failure)

        threads = [threading.Thread(target=run) for _ in range(3)]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join(timeout=90)

        assert not failures, failures
        assert is_at_head(blank)


class TestAnInstallationThatMigratesElsewhere:
    def test_refuses_to_start_against_a_database_that_is_behind(self, blank):
        # Better than answering 500 to the first query that touches a missing
        # column, which is what the alternative looks like from the outside.
        with pytest.raises(SchemaOutOfDate) as refused:
            ensure_current(blank, migrate_on_boot=False)

        assert 'alembic upgrade head' in str(refused.value)

    def test_and_starts_once_it_is_current(self, blank):
        migrate(blank)

        ensure_current(blank, migrate_on_boot=False)

    def test_while_the_default_brings_it_up_itself(self, blank):
        ensure_current(blank, migrate_on_boot=True)

        assert is_at_head(blank)


class TestTheAddressIsSpelledForSqlalchemy:
    @pytest.mark.parametrize('given', [
        'postgresql://user:pw@host/db',
        'postgres://user:pw@host/db',
    ])
    def test_the_driver_is_named(self, given: str):
        # A bare `postgresql://` means psycopg2 to SQLAlchemy, and this project
        # installs psycopg 3. Without this the migrations cannot connect at all
        # while everything else can, which is a confusing way to fail.
        assert sqlalchemy_url(given).startswith('postgresql+psycopg://')

    def test_and_one_already_named_is_left_alone(self):
        given = 'postgresql+psycopg://user@host/db'

        assert sqlalchemy_url(given) == given

    def test_the_search_path_survives(self, blank):
        # The suite gives every test its own Postgres schema through a libpq
        # option on the URL. Lose it and every test migrates the same tables.
        assert 'search_path' in sqlalchemy_url(blank)


class TestThePoolStartsOnAMigratedSchema:
    def test_start_leaves_the_database_at_head(self, blank):
        opened = Database(blank, maximum=2)
        opened.start()

        try:
            assert is_at_head(blank)
        finally:
            opened.close()

    def test_and_refuses_when_told_not_to_migrate_a_stale_one(self, blank):
        opened = Database(blank, maximum=2)

        try:
            with pytest.raises(SchemaOutOfDate):
                opened.start(migrate_on_boot=False)
        finally:
            opened.close()
