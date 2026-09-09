"""One account cannot see, change or inherit another account's profile.

The audit for the multi-tenant migration, and it is written entirely against
HTTP on purpose. The ports underneath are being reshaped -- ``header(language)``
becoming owner-aware, and twenty-nine call sites with it -- so a test pinned to a
Python signature would be testing the shape of the migration rather than the
promise it exists to keep. Two browsers and a REST API do not move.

Three properties, in the order they matter:

**A new account is empty.** This is the one that was actually broken: the
profile lived in tables with no owner column and a YAML file was imported into
them at boot, so everybody who registered was handed the same real person's
name, jobs and phone number. That is a data leak wearing the costume of a
default.

**A new account is asked the opening questions.** Empty and onboarded are
different states, and the difference cannot be inferred from an empty profile --
somebody who deliberately cleared theirs would be asked forever.

**Neither account can reach the other.** Not reads, not writes, and not through
an id in a URL, which is a number anybody can change.
"""

from __future__ import annotations

from typing import Any

import pytest

#: Two accounts that are not the seeded one, so nothing here depends on what the
#: fixtures happen to have put in the database.
ADA = {'email': 'ada@example.com', 'name': 'Ada Lovelace', 'password': 'correct-horse-1'}
GRACE = {'email': 'grace@example.com', 'name': 'Grace Hopper', 'password': 'correct-horse-2'}


def send(browser: Any, url: str, method: str, **kwargs: Any) -> Any:
    """A state-changing request carrying the CSRF header a browser would send.

    Spelled out here rather than reusing the ``post`` fixture, which is bound to
    the seeded account's client: these tests need it for two other browsers.
    """
    cookie = browser.get_cookie('XSRF-TOKEN')
    headers = {'X-CSRF-Token': cookie.value} if cookie else {}

    return browser.open(url, method=method, headers=headers, **kwargs)


def register(app: Any, account: dict[str, str]) -> Any:
    """A browser with a fresh account and an open session, as a person gets one."""
    browser = app.test_client()
    answer = browser.post('/auth/register', json=account)

    assert answer.status_code == 201, answer.get_json()

    return browser


@pytest.fixture
def ada(app: Any) -> Any:
    return register(app, ADA)


@pytest.fixture
def grace(app: Any) -> Any:
    return register(app, GRACE)


def profile_of(browser: Any) -> dict[str, Any]:
    answer = browser.get('/api/profile')

    assert answer.status_code == 200, answer.get_json()

    return answer.get_json()


def written(browser: Any, name: str) -> None:
    """Put a header on this account's profile, through the editing route."""
    answer = send(browser, '/api/profile/header', 'PUT', json={'header': {'name': name}})

    assert answer.status_code == 200, answer.get_json()


class TestANewAccountStartsEmpty:
    """The reported bug: registering handed somebody else's CV over."""

    def test_the_header_is_blank(self, ada):
        header = profile_of(ada)['header']

        assert not (header.get('name') or '').strip()
        assert not (header.get('email') or '').strip()
        assert not (header.get('phone') or '').strip()

    def test_and_nobody_elses_name_is_anywhere_in_it(self, ada):
        # Belt and braces against the specific failure: the seed file's owner
        # turning up in a stranger's account. Checked across the whole document
        # rather than field by field, because the leak was in six tables.
        import json

        document = json.dumps(profile_of(ada), ensure_ascii=False).lower()

        assert 'patrick' not in document
        assert 'damasceno' not in document

    def test_there_are_no_records_of_any_kind(self, ada):
        found = profile_of(ada)

        for section in ('experience', 'education', 'courses', 'certificates', 'projects'):
            assert found.get(section) == [], f'{section} came pre-filled'

    def test_and_no_skills_and_no_roadmap(self, ada):
        found = profile_of(ada)

        assert found.get('skills') == {}
        assert found.get('roadmap') == []

    def test_the_history_is_empty_too(self, ada):
        assert ada.get('/api/resumes').get_json()['resumes'] == []


class TestANewAccountIsAsked:
    def test_it_needs_onboarding(self, ada):
        # Not inferred from an empty profile: somebody who cleared theirs on
        # purpose would be asked about it forever.
        assert ada.get('/auth/session').get_json()['needs_onboarding'] is True

    def test_and_stops_needing_it_once_it_is_done(self, ada):
        send(ada, '/auth/onboarding/complete', 'POST')

        assert ada.get('/auth/session').get_json()['needs_onboarding'] is False

    def test_or_once_it_is_skipped(self, ada):
        # Skipping is not answering, and the session has to stop asking either
        # way; what the two mean apart is the account's business, not the page's.
        send(ada, '/auth/onboarding/skip', 'POST')

        assert ada.get('/auth/session').get_json()['needs_onboarding'] is False

    def test_the_seeded_account_is_not_dragged_back_through_it(self, client):
        # The fixture account has been through this already. A migration that
        # marked every existing row as needing onboarding would greet every
        # returning user with a questionnaire.
        assert client.get('/auth/session').get_json()['needs_onboarding'] is False


class TestOneAccountCannotReachAnother:
    def test_a_profile_written_by_one_is_invisible_to_the_other(self, ada, grace):
        written(ada, 'Ada Lovelace')

        assert not (profile_of(grace)['header'].get('name') or '').strip()

    def test_and_writing_one_does_not_overwrite_the_other(self, ada, grace):
        # The failure this catches is a shared row rather than a missing filter:
        # with one global profile the second write wins and the first account
        # silently loses its name.
        written(ada, 'Ada Lovelace')
        written(grace, 'Grace Hopper')

        assert profile_of(ada)['header']['name'] == 'Ada Lovelace'
        assert profile_of(grace)['header']['name'] == 'Grace Hopper'

    def test_records_belong_to_the_account_that_wrote_them(self, ada, grace):
        answer = send(ada, '/api/profile/experience', 'PUT', json={'entries': [{
            'id': None,
            'title': 'Analytical Engine',
            'organization': 'Babbage',
            'period': '1843',
            'description': 'The first program.',
            'tags': ['Notes'],
        }]})

        assert answer.status_code == 200, answer.get_json()
        assert len(profile_of(ada)['experience']) == 1
        assert profile_of(grace)['experience'] == []

    def test_and_the_seeded_account_is_untouched_by_either(self, client, ada):
        # The account that owns the real profile keeps it. A migration that
        # scoped reads but left the existing rows ownerless would empty it.
        before = profile_of(client)['header'].get('name')
        written(ada, 'Ada Lovelace')

        assert profile_of(client)['header'].get('name') == before


class TestTheDoorIsShut:
    def test_an_unauthenticated_browser_gets_no_profile(self, anonymous):
        assert anonymous.get('/api/profile').status_code == 401

    def test_and_cannot_write_one(self, anonymous):
        answer = send(anonymous, '/api/profile/header', 'PUT', json={'header': {'name': 'x'}})

        assert answer.status_code == 401


class TestTheModelIsNotShownTheWrongProfile:
    """The leak that does not show up on any page until it is too late.

    Every other path scopes: the routes, the selector, the renderer, retrieval,
    the fidelity check and the example PDF all call ``for_owner`` before they
    read anything. ``ReadPosting._digest`` does not — it reads
    ``self._profile.header/material/skills`` straight, which is the repository
    the container built with no owner, which matches the rows that have none.

    What that costs is not a wrong pixel. The digest is what the model is told
    the candidate has, and it decides the match score, the strengths and the
    gaps somebody reads before spending a credit. Scored against a stranger's
    CV, all three are about a stranger.
    """

    def test_the_digest_carries_no_other_accounts_records(self, app, ada, grace):
        recorded: list[str] = []

        class Recording:
            """Stands in for the chain, keeping what it was asked."""

            is_available = True

            def structure(self, prompt: str, schema: dict) -> Any:
                recorded.append(prompt)

                from app.infrastructure.llm.chain import ChainAnswer

                return ChainAnswer(payload={'title': 'x', 'match_score': 0}, provider='stub')

        # Ada writes a record only she should ever be measured against.
        assert send(ada, '/api/profile/experience', 'PUT', json={'entries': [{
            'id': None,
            'title': 'Analytical Engine',
            'organization': 'Babbage',
            'period': '1843',
            'description': 'The first program.',
            'tags': ['Notes'],
        }]}).status_code == 200

        reader = app.extensions['resume_services'].read_posting
        reader._chain = Recording()  # noqa: SLF001 - the seam, not the behaviour

        answer = send(grace, '/api/postings/reading', 'POST', json={
            'job_posting': 'A backend role. ' * 8,
            'language': 'pt',
        })

        assert answer.status_code == 200, answer.get_json()
        assert recorded, 'the reader never called the chain'

        prompt = recorded[0]

        assert 'Analytical Engine' not in prompt, (
            "Grace's posting was scored against Ada's profile"
        )
        assert 'Babbage' not in prompt


    def test_and_none_of_the_rows_the_migration_left_ownerless(self, app, database, grace):
        """The state a real database is actually in after the column was added.

        A fresh install has no unowned rows and nothing to leak. An installation
        that existed before the migration has all of them: the column was added
        with ``ADD COLUMN IF NOT EXISTS`` and the existing profile was never
        backfilled, so one real CV is sitting there belonging to nobody. An
        unscoped read matches exactly those rows -- ``IS NOT DISTINCT FROM``
        with a NULL owner finds NULL owners -- which is how a stranger's
        experience reaches the model that scores somebody else's fit.
        """
        recorded: list[str] = []

        class Recording:
            is_available = True

            def structure(self, prompt: str, schema: dict) -> Any:
                recorded.append(prompt)

                from app.infrastructure.llm.chain import ChainAnswer

                return ChainAnswer(payload={'title': 'x', 'match_score': 0}, provider='stub')

        with database.connect() as connection:
            connection.execute(
                """
                INSERT INTO profile_entries (owner, kind, title, organization, period,
                                             description, tags, position)
                VALUES (NULL, 'experience', %s, %s, %s, %s, '[]'::jsonb, 0)
                """,
                (
                    '{"en": "Orphaned Engine"}',
                    '{"en": "Nobody Ltd"}',
                    '{"en": "1843"}',
                    '{"en": "Left behind by the migration."}',
                ),
            )

        reader = app.extensions['resume_services'].read_posting
        reader._chain = Recording()  # noqa: SLF001 - the seam, not the behaviour

        answer = send(grace, '/api/postings/reading', 'POST', json={
            'job_posting': 'A backend role. ' * 8,
            'language': 'pt',
        })

        assert answer.status_code == 200, answer.get_json()
        assert 'Orphaned Engine' not in recorded[0], (
            'the reading was scored against a profile row belonging to nobody'
        )
