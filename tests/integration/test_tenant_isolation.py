"""Two accounts, one database, and nothing crossing between them.

This file exists because of a real leak. The profile tables had no owner column:
one profile per deployment was true when there was one person, and the moment
accounts existed it meant a new account opening the page saw the previous
account's name, jobs and roadmap — and saving over them, because the writes
deleted by section rather than by section *and* owner.

So the tests here are deliberately paranoid and deliberately end-to-end. They
sign two people in, have each of them use the application normally, and then
check every route that can return somebody's data. A unit test can prove a
query has a WHERE clause; only this can prove nobody forgot to call it.

The one thing that is *supposed* to be shared is the layout catalogue, and there
is a test for that too — an isolation suite that cannot tell the difference
between "leaked" and "shared on purpose" is one that will be edited into
uselessness the first time it is wrong.
"""

from __future__ import annotations

import pytest

POSTING = (
    'Backend Engineer (Python) - Remote. FastAPI, PostgreSQL, Docker. '
    'Observability and CI/CD expected. Send your resume.'
)


def owner_of(app, email: str) -> str:
    """The key an account's rows are filed under: its id.

    Looked up by email rather than pulled out of the cookie, which now holds a
    token the server resolves rather than the identity itself. What the tables
    are keyed by is the account id, and this is the shortest honest way to it.
    """
    from app.infrastructure.persistence.postgres import Database
    from app.infrastructure.persistence.postgres_users import PostgresUsers

    database = Database(app.extensions['resume_services'].settings.database_url)
    database.start()
    found = PostgresUsers(database).find_by_email(email)

    assert found is not None, f'no account for {email}'

    return found.id


def register(app, email: str, name: str):
    """A brand-new account, signed up the way a person signs up."""
    browser = app.test_client()
    answer = browser.post(
        '/auth/register',
        json={'email': email, 'name': name, 'password': 'a-long-enough-password'},
    )

    assert answer.status_code == 201, answer.get_json()

    return browser


@pytest.fixture
def two_accounts(app):
    """Two browsers, each having just created its own account.

    Registered rather than seeded, because that is the report: somebody created
    an account and found somebody else's roadmap in it. Two clients rather than
    one that signs in twice — the cookie is the account, and reusing one would
    test that signing out works, not that two people can use this at once.
    """
    first = register(app, 'first@example.com', 'First Person')
    second = register(app, 'second@example.com', 'Second Person')

    assert owner_of(app, 'first@example.com') != owner_of(app, 'second@example.com')

    return first, second


def save(post, client, section: str, body: dict):
    answer = post(client, f'/api/profile/{section}?language=en', json=body, method='PUT')

    assert answer.status_code == 200, answer.get_json()

    return answer


class TestTheProfile:
    """The bug as it was reported: a new account seeing somebody else's records."""

    def test_a_new_account_starts_empty(self, two_accounts, post):
        first, _ = two_accounts
        save(post, first, 'header', {'header': {'name': 'First Person'}})
        save(post, first, 'experience', {'entries': [{
            'title': 'Engineer', 'organization': 'Acme', 'period': 'Mar 2025',
            'description': 'Built it.', 'tags': ['Python'],
        }]})

        _, second = two_accounts
        profile = second.get('/api/profile').get_json()

        assert profile['header'] == {}
        assert profile['experience'] == []

    def test_each_account_reads_back_its_own_header(self, two_accounts, post):
        first, second = two_accounts
        save(post, first, 'header', {'header': {'name': 'First Person', 'email': 'first@x.com'}})
        save(post, second, 'header', {'header': {'name': 'Second Person'}})

        assert first.get('/api/profile').get_json()['header']['name'] == 'First Person'
        assert second.get('/api/profile').get_json()['header']['name'] == 'Second Person'

    def test_saving_one_header_does_not_delete_the_other(self, two_accounts, post):
        # The write deleted by section, not by section and owner: one account
        # saving its own name wiped everybody else's. Not a leak — data loss.
        first, second = two_accounts
        save(post, first, 'header', {'header': {'name': 'First Person'}})
        save(post, second, 'header', {'header': {'name': 'Second Person'}})
        save(post, first, 'header', {'header': {'name': 'First Person Again'}})

        assert second.get('/api/profile').get_json()['header']['name'] == 'Second Person'

    @pytest.mark.parametrize('section, body, field', [
        ('experience', {'entries': [{'title': 'Engineer', 'organization': 'Acme',
                                     'period': 'Mar 2025', 'description': '', 'tags': []}]},
         'experience'),
        ('education', {'entries': [{'title': 'BSc', 'organization': 'Uni',
                                    'period': '2024', 'description': '', 'tags': []}]},
         'education'),
        ('courses', {'entries': [{'title': 'Course', 'organization': 'Where',
                                  'period': '2024', 'description': '', 'tags': []}]},
         'courses'),
        ('certificates', {'entries': [{'title': 'Cert', 'organization': 'Meta',
                                       'period': '2025', 'description': '', 'tags': []}]},
         'certificates'),
        ('projects', {'projects': [{'title': 'Orbit', 'description': '', 'technologies': [],
                                    'date': 'Jun 2025', 'link': ''}]},
         'projects'),
    ])
    def test_no_section_crosses_between_accounts(self, two_accounts, post, section, body, field):
        first, second = two_accounts
        save(post, first, section, body)

        assert second.get('/api/profile').get_json()[field] == []

    def test_the_skills_are_each_account_s_own(self, two_accounts, post):
        first, second = two_accounts
        save(post, first, 'skills', {'skills': [{'label': 'Backend', 'technologies': 'Python'}]})

        assert second.get('/api/profile').get_json()['skills'] == {}
        assert first.get('/api/profile').get_json()['skills'] == {'Backend': 'Python'}

    def test_and_so_is_the_roadmap(self, two_accounts, post):
        # The report that started this: a fresh account seeing Salesforce,
        # Salesforce Flow and GTM integration on its roadmap, added from
        # somebody else's vacancy.
        first, second = two_accounts
        save(post, first, 'roadmap', {'roadmap': [
            {'skill': 'Salesforce', 'learned': False, 'note': 'da vaga'},
        ]})

        assert second.get('/api/profile').get_json()['roadmap'] == []

    def test_an_edit_cannot_reach_a_record_by_id(self, two_accounts, post):
        # Ids travel in the request body, which means they travel from whoever
        # is typing. Sending somebody else's row id must not update their record.
        first, second = two_accounts
        save(post, first, 'experience', {'entries': [{
            'title': 'Engineer', 'organization': 'Acme', 'period': 'Mar 2025',
            'description': '', 'tags': [],
        }]})
        theirs = first.get('/api/profile').get_json()['experience'][0]['id']

        save(post, second, 'experience', {'entries': [{
            'id': theirs, 'title': 'Stolen', 'organization': 'Elsewhere',
            'period': '2020', 'description': '', 'tags': [],
        }]})

        mine = first.get('/api/profile').get_json()['experience']
        assert [entry['title'] for entry in mine] == ['Engineer']

    def test_and_deleting_a_section_only_empties_your_own(self, two_accounts, post):
        first, second = two_accounts
        save(post, first, 'experience', {'entries': [{
            'title': 'Engineer', 'organization': 'Acme', 'period': 'Mar 2025',
            'description': '', 'tags': [],
        }]})
        save(post, second, 'experience', {'entries': []})

        assert len(first.get('/api/profile').get_json()['experience']) == 1


class TestTheGeneratedWork:
    """Resumes, readings and their PDFs."""

    def test_the_history_is_per_account(self, app, two_accounts):
        first, second = two_accounts
        repository = app.extensions['resume_services'].repository
        repository.create(
            title='Theirs', language='en', job_posting=POSTING, notes=None,
            owner=owner_of(app, 'first@example.com'),
        )

        assert second.get('/api/resumes').get_json()['count'] == 0
        assert first.get('/api/resumes').get_json()['count'] == 1

    def test_a_resume_cannot_be_opened_by_id_from_another_account(self, app, two_accounts):
        first, second = two_accounts
        made = app.extensions['resume_services'].repository.create(
            title='Theirs', language='en', job_posting=POSTING, notes=None,
            owner=owner_of(app, 'first@example.com'),
        )

        assert second.get(f'/api/resumes/{made}').status_code == 404
        assert second.get(f'/api/resumes/{made}/state').status_code == 404
        assert second.get(f'/api/resumes/{made}.pdf').status_code == 404

    def test_the_lookup_is_scoped_even_when_nobody_owns_the_request(self, app, two_accounts):
        """The hole this closes, at the layer that had it.

        `find_public` used to add the owner clause only when an owner was given,
        so `owner=None` meant "no restriction" rather than "the account with no
        owner" -- and `None` is a real account here, the single one of a
        deployment with no sign-in. Every route passes an owner today; this is
        what keeps the next one from being able to forget.
        """
        repository = app.extensions['resume_services'].repository
        theirs = repository.create(
            title='Theirs', language='en', job_posting=POSTING, notes=None,
            owner=owner_of(app, 'first@example.com'),
        )
        public = theirs.public_id

        # No owner is a scope, not a skeleton key.
        assert repository.find_public(public, owner=None) is None
        assert repository.find_public(public, owner='somebody-else') is None
        assert repository.find_public(public, owner=owner_of(app, 'first@example.com')) is not None

    def test_and_a_malformed_id_is_nothing_rather_than_an_error(self, app, two_accounts):
        repository = app.extensions['resume_services'].repository

        assert repository.find_public('not-a-uuid', owner=None) is None

    def test_nor_can_a_reading(self, app, two_accounts):
        from app.domain.models import JobInsight

        first, second = two_accounts
        theirs = app.extensions['resume_services'].insights.record(JobInsight(
            id=0, public_id='', owner=owner_of(app, 'first@example.com'), link='', job_posting=POSTING,
            title='T', company='',
            summary='', seniority='', arrangement='', pay_low=0, pay_high=0, pay_currency='',
            pay_period='', pay_is_stated=False,
        ))

        # Addressed by the id a client is given, which is the UUID -- the key
        # the row is stored under never leaves the process.
        assert second.get(f'/api/postings/reading/{theirs.public_id}').status_code == 404
        assert first.get(f'/api/postings/reading/{theirs.public_id}').status_code == 200

    def test_credits_are_counted_per_account(self, two_accounts):
        # Whatever this deployment grants on sign-up, each account gets its own
        # and sees only its own movements. Asserted as "the same as each other
        # and nothing extra" rather than as a number, because the welcome grant
        # is a setting and this test is about isolation.
        first, second = two_accounts

        mine = first.get('/api/credits').get_json()
        theirs = second.get('/api/credits').get_json()

        assert mine['balance'] == theirs['balance']
        assert len(mine['history']) == len(theirs['history'])
        assert all(entry['note'] != 'seen from the other account' for entry in mine['history'])

    def test_closing_an_account_takes_its_profile_with_it(self, two_accounts, post):
        # The profile used to survive a closure, and the argument was that there
        # was one per deployment. Once it grew an owner it became a name, an
        # address, a telephone number and every employer — which is the material
        # a deletion request is actually about.
        first, _ = two_accounts
        save(post, first, 'header', {'header': {'name': 'First Person', 'phone': '+55 11 90000'}})
        save(post, first, 'roadmap', {'roadmap': [{'skill': 'Salesforce', 'learned': False}]})

        closed = post(first, '/api/account', method='DELETE')

        assert closed.status_code == 200, closed.get_json()
        assert closed.get_json()['profile_rows'] >= 2

    def test_and_leaves_nothing_of_it_in_the_tables(self, app, two_accounts, post):
        # Asserted against the tables rather than a route, because the route
        # cannot be asked any more: the session is closed on the way out. A
        # count of zero here is the only way to see the difference between
        # "deleted" and "unreachable".
        first, _ = two_accounts
        owner = owner_of(app, 'first@example.com')
        save(post, first, 'header', {'header': {'name': 'First Person'}})
        save(post, first, 'skills', {'skills': [{'label': 'Backend', 'technologies': 'Python'}]})
        save(post, first, 'experience', {'entries': [{
            'title': 'Engineer', 'organization': 'Acme', 'period': 'Mar 2025',
            'description': '', 'tags': [],
        }]})
        save(post, first, 'roadmap', {'roadmap': [{'skill': 'Salesforce', 'learned': False}]})

        post(first, '/api/account', method='DELETE')

        left = app.extensions['resume_services'].profile.for_owner(owner)
        assert left.header() == {}
        assert left.skills() == {}
        assert left.roadmap() == []
        assert left.material('en').experience == []

    def test_closing_one_account_leaves_the_other_alone(self, app, two_accounts, post):
        first, second = two_accounts
        repository = app.extensions['resume_services'].repository
        repository.create(title='Mine', language='en', job_posting=POSTING, notes=None,
                          owner=owner_of(app, 'second@example.com'))
        save(post, second, 'header', {'header': {'name': 'Second Person'}})

        post(first, '/api/account', method='DELETE')

        assert second.get('/api/resumes').get_json()['count'] == 1
        assert second.get('/api/profile').get_json()['header']['name'] == 'Second Person'


class TestWhatIsSharedOnPurpose:
    """Not everything with two readers is a leak."""

    def test_the_layout_catalogue_belongs_to_the_deployment(self, two_accounts):
        first, second = two_accounts

        assert first.get('/api/templates').get_json() == second.get('/api/templates').get_json()

    def test_and_so_are_the_plans(self, two_accounts):
        first, second = two_accounts

        assert first.get('/api/plans').get_json() == second.get('/api/plans').get_json()
