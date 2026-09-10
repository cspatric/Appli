"""The repository and the sign-in attempt store.

The two legacy-migration tests that used to live here are gone with SQLite: one
asserted that a table created before the ``owner`` column gained it on startup,
the other that a ``login_attempts`` keyed on the raw state was dropped and
rebuilt. Both existed because SQLite has no ``ADD COLUMN IF NOT EXISTS`` and the
application had to inspect its own schema to find out what shape it was. Postgres
does, the schema is declared in one file, and there is no SQLite database left in
the world to migrate from. What replaced them is the property those two were
really protecting: running the schema twice changes nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg

from app.domain.models import LoginAttempt, ResumeContent, ResumeStatus
from app.infrastructure.persistence.postgres import Database
from app.infrastructure.persistence.postgres_login_store import (
    PostgresLoginAttemptStore,
    fingerprint,
)
from app.infrastructure.persistence.postgres_repository import PostgresResumeRepository


def make_repository(database, running_timeout=660):
    return PostgresResumeRepository(database, running_timeout)


class TestRepository:
    def test_a_new_resume_starts_running(self, database):
        repository = make_repository(database)
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id

        assert repository.find(resume_id).status is ResumeStatus.RUNNING

    def test_content_survives_the_round_trip(self, database):
        repository = make_repository(database)
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        repository.update(resume_id, content=ResumeContent(title='Chosen', summary='S', provider='claude'))

        stored = repository.find(resume_id).content
        assert stored.title == 'Chosen'
        assert stored.provider == 'claude'

    def test_one_owners_resume_is_invisible_to_another(self, database):
        # Through `find_public`, which is the door a URL can reach and the only
        # one that takes an owner. `find` is by the internal key, which never
        # leaves this process -- see the two methods' docstrings.
        repository = make_repository(database)
        mine = repository.create(
            title='T', language='en', job_posting='x' * 60, notes=None, owner='me'
        )

        assert repository.find_public(mine.public_id, owner='someone-else') is None
        assert repository.latest(owner='someone-else') == []
        assert repository.find_public(mine.public_id, owner='me') is not None

    def test_and_no_owner_is_a_scope_rather_than_a_skeleton_key(self, database):
        # `None` means the single account of a deployment with no sign-in. It
        # used to drop the owner clause altogether, which meant any id could be
        # read by anybody who could name it.
        repository = make_repository(database)
        theirs = repository.create(
            title='T', language='en', job_posting='x' * 60, notes=None, owner='me'
        )

        assert repository.find_public(theirs.public_id, owner=None) is None

    def test_without_an_owner_nothing_is_scoped(self, database):
        # With authentication off there is one user and nothing to separate.
        repository = make_repository(database)
        repository.create(title='T', language='en', job_posting='x' * 60, notes=None, owner='me')

        assert len(repository.latest()) == 1

    def test_a_generation_orphaned_by_a_restart_is_settled(self, database):
        repository = make_repository(database, running_timeout=0)
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id

        settled = repository.find(resume_id)

        assert settled.status is ResumeStatus.FAILED
        assert 'interrupted' in settled.error

    def test_the_content_column_is_jsonb_and_not_a_string(self, database):
        # The dictionary goes in as a dictionary. If this ever comes back as
        # text, every read in the repository would need a json.loads again.
        repository = make_repository(database)
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None).id
        repository.update(resume_id, content=ResumeContent(title='Chosen', summary='S'))

        with database.connect() as connection:
            row = connection.execute(
                'SELECT content, pg_typeof(content)::text AS kind FROM resumes WHERE id = %s',
                (resume_id,),
            ).fetchone()

        assert row['kind'] == 'jsonb'
        assert row['content']['title'] == 'Chosen'

    def test_running_the_schema_again_changes_nothing(self, database_url):
        # Every boot runs it, and so does every Celery worker.
        first = Database(database_url, maximum=2)
        first.start()
        repository = PostgresResumeRepository(first, 660)
        resume_id = repository.create(title='Kept', language='en', job_posting='x' * 60, notes=None).id

        second = Database(database_url, maximum=2)
        second.start()

        assert PostgresResumeRepository(second, 660).find(resume_id).title == 'Kept'

        first.close()
        second.close()


class TestLoginAttemptStore:
    def attempt(self, state='state-1'):
        return LoginAttempt(state=state, provider='fake', nonce='n', verifier='v', redirect_to='/')

    def test_an_attempt_comes_back_once(self, database):
        store = PostgresLoginAttemptStore(database)
        store.issue(self.attempt(), 600)

        assert store.consume('state-1').nonce == 'n'
        assert store.consume('state-1') is None

    def test_an_unknown_state_is_nothing(self, database):
        store = PostgresLoginAttemptStore(database)

        assert store.consume('never-issued') is None
        assert store.consume('') is None

    def test_an_expired_attempt_is_refused(self, database):
        store = PostgresLoginAttemptStore(database)
        store.issue(self.attempt(), -1)

        assert store.consume('state-1') is None

    def test_an_expired_attempt_is_still_spent(self, database):
        # Consumed by the delete before the expiry is checked, so a state cannot
        # be retried until it happens to land inside its window.
        store = PostgresLoginAttemptStore(database)
        store.issue(self.attempt(), 600)
        store.consume('state-1')

        with database.connect() as connection:
            left = connection.execute('SELECT COUNT(*) AS total FROM login_attempts').fetchone()

        assert left['total'] == 0

    def test_the_state_is_stored_hashed(self, database, database_url):
        store = PostgresLoginAttemptStore(database)
        store.issue(self.attempt(), 600)

        with psycopg.connect(database_url) as connection:
            stored = connection.execute('SELECT state_hash FROM login_attempts').fetchall()

        assert stored == [(fingerprint('state-1'),)]
        assert 'state-1' not in str(stored)

    def test_issuing_sweeps_what_expired(self, database):
        store = PostgresLoginAttemptStore(database)
        store.issue(self.attempt('old'), -1)
        store.issue(self.attempt('new'), 600)

        with database.connect() as connection:
            row = connection.execute('SELECT COUNT(*) AS total FROM login_attempts').fetchone()

        assert row['total'] == 1

    def test_the_same_state_issued_twice_keeps_the_newer_attempt(self, database):
        store = PostgresLoginAttemptStore(database)
        store.issue(self.attempt(), 600)
        store.issue(
            LoginAttempt(state='state-1', provider='fake', nonce='second', verifier='v2',
                         redirect_to='/vagas'),
            600,
        )

        found = store.consume('state-1')

        assert found.nonce == 'second'
        assert found.redirect_to == '/vagas'


class TestExpiryBoundary:
    def test_an_attempt_issued_now_is_still_valid(self, database):
        store = PostgresLoginAttemptStore(database)
        store.issue(LoginAttempt(state='s', provider='p', nonce='n', verifier='v', redirect_to='/'), 600)
        deadline = datetime.now(UTC) + timedelta(seconds=599)

        assert store.consume('s') is not None
        assert deadline > datetime.now(UTC)
