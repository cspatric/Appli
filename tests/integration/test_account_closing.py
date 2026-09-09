"""Closing an account: what goes, what stays, and who may ask."""

from __future__ import annotations


def services_of(app):
    return app.extensions['resume_services']


def owner_of(app, client) -> str:
    """The key this session's rows are filed under: the account id.

    Asked of the session for the address and of the table for the id. It used
    to be read straight out of the cookie, which held the identity itself; the
    cookie is a token the server resolves now, so the shortest honest route to
    the id is the one a route takes.
    """
    from app.infrastructure.persistence.postgres import Database
    from app.infrastructure.persistence.postgres_users import PostgresUsers

    email = client.get('/auth/session').get_json()['email']
    database = Database(services_of(app).settings.database_url)
    database.start()
    found = PostgresUsers(database).find_by_email(email)

    assert found is not None, f'no account for {email}'

    return found.id


class TestWhoMayAsk:
    def test_an_anonymous_caller_is_refused(self, secured_client, post):
        answer = post(secured_client, '/api/account', method='DELETE')

        assert answer.status_code == 401

    def test_a_password_account_can_close_itself(self, client, post):
        """No provider is configured on this application, and it does not matter.

        This route used to refuse unless a *sign-in provider* was configured,
        which was a fair reading of "is there an account here" while Google was
        the only door. Once an account could be made with a password, that guard
        answered 409 — "there is no account to close" — to somebody who plainly
        had one, and the only way out was to configure OAuth.
        """
        answer = post(client, '/api/account', method='DELETE')

        assert answer.status_code == 200, answer.get_json()
        assert client.get('/auth/session').get_json()['authenticated'] is False


class TestWhatItDeletes:
    def test_it_deletes_the_resumes_and_says_how_many(self, secured_app, secured_client, sign_in, post):
        sign_in(secured_client)
        owner = owner_of(secured_app, secured_client)
        repository = services_of(secured_app).repository
        repository.create(title='One', language='en', job_posting='x' * 60, notes=None, owner=owner)
        repository.create(title='Two', language='en', job_posting='y' * 60, notes=None, owner=owner)

        body = post(secured_client, '/api/account', method='DELETE').get_json()

        assert body['resumes'] == 2
        assert repository.latest(owner=owner) == []

    def test_it_leaves_another_account_alone(self, secured_app, secured_client, sign_in, post):
        repository = services_of(secured_app).repository
        repository.create(
            title='Somebody else', language='en', job_posting='z' * 60, notes=None,
            owner='someone@example.com',
        )
        sign_in(secured_client)

        post(secured_client, '/api/account', method='DELETE')

        assert len(repository.latest(owner='someone@example.com')) == 1

    def test_the_balance_goes_with_the_ledger(
        self, secured_app, secured_client, sign_in, post, database,
    ):
        from app.domain.models import CreditReason
        from app.infrastructure.persistence.postgres_credits import PostgresCreditLedger

        sign_in(secured_client)

        # Granted here rather than inherited. An account starts empty now, and
        # a test about deleting a balance has to arrange one to delete.
        email = secured_client.get('/auth/session').get_json()['email']

        with database.connect() as connection:
            owner = connection.execute(
                'SELECT id FROM users WHERE email = %s', (email,)
            ).fetchone()['id']

        PostgresCreditLedger(database).grant(owner, 3, CreditReason.ADJUSTMENT, 'For a test')

        before = secured_client.get('/api/credits').get_json()
        assert before['balance'] > 0, 'there has to be a balance to delete'

        body = post(secured_client, '/api/account', method='DELETE').get_json()

        assert body['credit_entries'] == len(before['history'])

    def test_a_model_call_keeps_its_tokens_and_loses_its_owner(
        self, secured_app, secured_client, sign_in, post,
    ):
        # The rows are what a vendor charged this deployment and who caused it.
        # The second half is personal; the first half is the books.
        from app.domain.models import ModelUsage
        from app.infrastructure.persistence.postgres import Database
        from app.infrastructure.persistence.postgres_usage import PostgresUsageLedger

        sign_in(secured_client)
        owner = owner_of(secured_app, secured_client)
        database = Database(services_of(secured_app).settings.database_url)
        database.start()
        ledger = PostgresUsageLedger(database)
        ledger.record(
            ModelUsage(
                purpose='selection', provider='fake', model='fake-1',
                input_tokens=100, output_tokens=20, latency_ms=10, attempt=1, ok=True,
            ),
            owner=owner,
        )

        body = post(secured_client, '/api/account', method='DELETE').get_json()

        assert body['model_calls'] == 1
        with database.connect() as connection:
            row = connection.execute(
                'SELECT owner, input_tokens FROM model_calls ORDER BY id DESC LIMIT 1'
            ).fetchone()
        assert row['owner'] is None, 'the person is gone'
        assert row['input_tokens'] == 100, 'what it cost is not'

    def test_the_profile_goes_too(self, secured_client, sign_in, post):
        """It did not, once, and the reason expired.

        The argument was that there is one profile per deployment and it belongs
        to the deployment. That was true while the profile tables had no owner
        column; the day they got one, the profile became a name, an address, a
        telephone number and every employer, filed under an account — which is
        the most identifying material here and exactly what a deletion means.
        """
        sign_in(secured_client)
        assert send(secured_client, post, 'header', {'name': 'Grace Hopper'})
        assert secured_client.get('/api/profile').get_json()['header']['name']

        body = post(secured_client, '/api/account', method='DELETE').get_json()

        assert body['profile_rows'] >= 1
        sign_in(secured_client)
        assert secured_client.get('/api/profile').get_json()['header'] == {}


def send(client, post, section: str, header: dict) -> bool:
    answer = post(client, f'/api/profile/{section}?language=en', method='PUT', json={section: header})

    assert answer.status_code == 200, answer.get_json()

    return True


class TestAfterwards:
    def test_the_session_is_closed(self, secured_client, sign_in, post):
        sign_in(secured_client)

        post(secured_client, '/api/account', method='DELETE')

        assert secured_client.get('/auth/session').get_json()['authenticated'] is False
        assert secured_client.get('/api/resumes').status_code == 401

    def test_signing_in_again_lands_on_a_fresh_account(self, secured_client, sign_in, post):
        # Nothing stops somebody coming back; what they come back to is empty.
        sign_in(secured_client)
        post(secured_client, '/api/account', method='DELETE')
        sign_in(secured_client)

        assert secured_client.get('/api/resumes').get_json()['count'] == 0
