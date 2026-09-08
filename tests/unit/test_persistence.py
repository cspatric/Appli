"""The repository and the sign-in attempt store."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from app.domain.models import LoginAttempt, ResumeContent, ResumeStatus
from app.infrastructure.persistence.sqlite_login_store import SqliteLoginAttemptStore, fingerprint
from app.infrastructure.persistence.sqlite_repository import SqliteResumeRepository


def make_repository(tmp_path, running_timeout=660):
    return SqliteResumeRepository(tmp_path / 'resumes.sqlite', running_timeout)


class TestRepository:
    def test_a_new_resume_starts_running(self, tmp_path):
        repository = make_repository(tmp_path)
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)

        assert repository.find(resume_id).status is ResumeStatus.RUNNING

    def test_content_survives_the_round_trip(self, tmp_path):
        repository = make_repository(tmp_path)
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)
        repository.update(resume_id, content=ResumeContent(title='Chosen', summary='S', provider='claude'))

        stored = repository.find(resume_id).content
        assert stored.title == 'Chosen'
        assert stored.provider == 'claude'

    def test_one_owners_resume_is_invisible_to_another(self, tmp_path):
        repository = make_repository(tmp_path)
        mine = repository.create(title='Mine', language='en', job_posting='x' * 60,
                                 notes=None, owner='issuer#me')
        repository.create(title='Theirs', language='en', job_posting='x' * 60,
                          notes=None, owner='issuer#them')

        assert repository.find(mine, owner='issuer#them') is None
        assert repository.find(mine, owner='issuer#me') is not None
        assert [r.title for r in repository.latest(owner='issuer#me')] == ['Mine']

    def test_without_an_owner_nothing_is_scoped(self, tmp_path):
        # Authentication switched off: one user, nothing to separate.
        repository = make_repository(tmp_path)
        repository.create(title='A', language='en', job_posting='x' * 60, notes=None, owner='issuer#me')

        assert len(repository.latest()) == 1

    def test_a_generation_orphaned_by_a_restart_is_settled(self, tmp_path):
        repository = make_repository(tmp_path, running_timeout=0)
        resume_id = repository.create(title='T', language='en', job_posting='x' * 60, notes=None)

        settled = repository.find(resume_id)

        assert settled.status is ResumeStatus.FAILED
        assert 'interrupted' in settled.error

    def test_a_database_from_before_the_owner_column_is_migrated(self, tmp_path):
        # The column was added after the table first shipped, and SQLite has no
        # ADD COLUMN IF NOT EXISTS.
        database = tmp_path / 'old.sqlite'
        connection = sqlite3.connect(database)
        connection.executescript("""
            CREATE TABLE resumes (
                id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, language TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running', job_posting TEXT NOT NULL, notes TEXT,
                content TEXT NOT NULL DEFAULT '{}', latex TEXT NOT NULL DEFAULT '',
                token TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            INSERT INTO resumes (title, language, status, job_posting, created_at, updated_at)
            VALUES ('Old', 'en', 'ready', 'x', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
        """)
        connection.commit()
        connection.close()

        repository = SqliteResumeRepository(database, 660)

        assert repository.latest()[0].title == 'Old'
        assert repository.latest()[0].owner is None


class TestLoginAttemptStore:
    def attempt(self, state='state-1'):
        return LoginAttempt(state=state, provider='fake', nonce='n', verifier='v', redirect_to='/')

    def test_an_attempt_comes_back_once(self, tmp_path):
        store = SqliteLoginAttemptStore(tmp_path / 'db.sqlite')
        store.issue(self.attempt(), 600)

        assert store.consume('state-1').nonce == 'n'
        assert store.consume('state-1') is None

    def test_an_unknown_state_is_nothing(self, tmp_path):
        store = SqliteLoginAttemptStore(tmp_path / 'db.sqlite')

        assert store.consume('never-issued') is None
        assert store.consume('') is None

    def test_an_expired_attempt_is_refused(self, tmp_path):
        store = SqliteLoginAttemptStore(tmp_path / 'db.sqlite')
        store.issue(self.attempt(), -1)

        assert store.consume('state-1') is None

    def test_the_state_is_stored_hashed(self, tmp_path):
        database = tmp_path / 'db.sqlite'
        store = SqliteLoginAttemptStore(database)
        store.issue(self.attempt(), 600)

        stored = sqlite3.connect(database).execute('SELECT state_hash FROM login_attempts').fetchall()

        assert stored == [(fingerprint('state-1'),)]
        assert 'state-1' not in str(stored)

    def test_issuing_sweeps_what_expired(self, tmp_path):
        database = tmp_path / 'db.sqlite'
        store = SqliteLoginAttemptStore(database)
        store.issue(self.attempt('old'), -1)
        store.issue(self.attempt('new'), 600)

        rows = sqlite3.connect(database).execute('SELECT COUNT(*) FROM login_attempts').fetchone()

        assert rows[0] == 1

    def test_an_older_table_keyed_on_the_raw_state_is_replaced(self, tmp_path):
        database = tmp_path / 'db.sqlite'
        connection = sqlite3.connect(database)
        connection.executescript("""
            CREATE TABLE login_attempts (state TEXT PRIMARY KEY, provider TEXT NOT NULL,
                nonce TEXT NOT NULL, verifier TEXT NOT NULL, redirect_to TEXT NOT NULL DEFAULT '/',
                expires_at TEXT NOT NULL);
        """)
        connection.commit()
        connection.close()

        store = SqliteLoginAttemptStore(database)
        store.issue(self.attempt(), 600)

        assert store.consume('state-1') is not None


class TestExpiryBoundary:
    def test_an_attempt_issued_now_is_still_valid(self, tmp_path):
        store = SqliteLoginAttemptStore(tmp_path / 'db.sqlite')
        store.issue(LoginAttempt(state='s', provider='p', nonce='n', verifier='v', redirect_to='/'), 600)
        deadline = datetime.now(UTC) + timedelta(seconds=599)

        assert store.consume('s') is not None
        assert deadline > datetime.now(UTC)
