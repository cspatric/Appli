"""Metrics, the usage ledger, and the views a bill is read from.

The billing tests are the substance here. They exist because a dashboard is not
self-checking: a SQL view that quietly returns zero looks exactly like a month
with no traffic, and the difference only shows up when somebody asks why the
margin is 100%.

Tracing is not tested for span content. Asserting on the shape of a trace means
either standing up a collector or reaching into the SDK's in-memory exporter,
and both test OpenTelemetry rather than this application. What *is* tested is
the thing that was actually wrong: whether tracing is off when nothing is
configured, and whether a process with no collector still serves requests.
"""

from __future__ import annotations

import pytest

from app.domain.models import ModelUsage
from app.infrastructure.persistence.postgres_usage import PostgresUsageLedger
from app.infrastructure.persistence.prices import PUBLISHED_RATES, seed_prices
from app.infrastructure.telemetry.tracing import install_tracing


class TestTheMetricsEndpoint:
    def test_it_serves_the_prometheus_format(self, client):
        answer = client.get('/metrics')

        assert answer.status_code == 200
        assert 'text/plain' in answer.headers['Content-Type']
        assert 'resume_http_requests_total' in answer.get_data(as_text=True)

    def test_a_request_is_counted_under_its_endpoint_and_not_its_path(self, client, post,
                                                                      stub_selector):
        # The whole cardinality question for a request metric: the endpoint name
        # is one series per route, the path would be one per resume.
        client.get('/api/plans')

        body = client.get('/metrics').get_data(as_text=True)

        assert 'endpoint="resumes.list_plans"' in body

    def test_the_scrape_does_not_count_itself(self, client):
        # It fired every fifteen seconds and became the busiest route on the
        # dashboard, because the guard was comparing against a blueprint-scoped
        # endpoint name that the route does not have.
        for _ in range(3):
            client.get('/metrics')

        body = client.get('/metrics').get_data(as_text=True)
        counted = [
            line for line in body.splitlines()
            if line.startswith('resume_http_requests_total{') and 'endpoint="metrics"' in line
        ]

        assert counted == []

    def test_a_404_is_counted_rather_than_dropped(self, client):
        # A burst of these is somebody scanning, which is worth being able to
        # see rather than losing because no route matched.
        #
        # The label used to be `unknown`, which is what Flask reports when
        # nothing matched at all. Nothing is unmatched any more: the front end's
        # routes are real paths, so `spa.py` has a catch-all and every stray
        # path reaches it. What separates a scan from a page load is now the
        # status beside it -- the catch-all answers 200 with the application for
        # a front-end route and 404 for anything under a path this server owns.
        client.get('/api/no-such-thing')
        published = client.get('/metrics').get_data(as_text=True)

        assert 'endpoint="spa.application"' in published
        assert 'status="404"' in published

    def test_it_can_be_switched_off(self, settings):
        from app import create_app

        object.__setattr__(settings, 'metrics_enabled', False)

        assert create_app(settings).test_client().get('/metrics').status_code == 404


class TestTracingIsOffByDefault:
    def test_no_collector_means_no_provider(self, settings):
        # An application that traces into nowhere still buffers and still
        # retries, which is memory spent on spans nobody will read.
        assert settings.otlp_endpoint == ''
        assert install_tracing(settings) is False

    def test_and_the_application_serves_requests_anyway(self, client):
        assert client.get('/api/plans').status_code == 200


class TestTheUsageLedger:
    def usage(self, **overrides):
        base = {
            'provider': 'claude',
            'model': 'us.anthropic.claude-haiku-4-5-20251001-v1:0',
            'input_tokens': 4000,
            'output_tokens': 1000,
            'latency_ms': 12000,
            'purpose': 'selection',
        }
        base.update(overrides)

        return ModelUsage(**base)

    def test_a_call_becomes_a_row(self, database):
        PostgresUsageLedger(database).record(self.usage(), resume_id=7, owner='me')

        with database.connect() as connection:
            row = connection.execute('SELECT * FROM model_calls').fetchone()

        assert row['resume_id'] == 7
        assert row['owner'] == 'me'
        assert row['input_tokens'] == 4000
        assert row['purpose'] == 'selection'

    def test_it_never_raises_into_the_caller(self, database):
        # A generation that succeeded and then failed on its accounting row
        # would be a resume the customer paid for and did not get.
        database.close()

        PostgresUsageLedger(database).record(self.usage(), resume_id=1, owner='me')

    def test_money_is_not_stored(self, database):
        # Tokens are. A price changes, and dollars in a row would freeze last
        # month's rate into last month's history.
        with database.connect() as connection:
            columns = {
                row['column_name'] for row in connection.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'model_calls'"
                )
            }

        assert 'input_tokens' in columns
        assert not {column for column in columns if 'usd' in column or 'cost' in column}


class TestTheCostView:
    RATE = 'us.anthropic.claude-haiku-4-5-20251001-v1:0'

    @pytest.fixture
    def priced(self, database):
        seed_prices(database)

        return PostgresUsageLedger(database)

    def test_cost_is_computed_from_the_rates_and_not_from_a_stored_number(self, database, priced):
        priced.record(ModelUsage(provider='claude', model=self.RATE,
                                 input_tokens=1_000_000, output_tokens=1_000_000), owner='me')

        with database.connect() as connection:
            row = connection.execute('SELECT usd FROM model_call_costs').fetchone()

        # A million of each at $1.00 in and $5.00 out.
        assert float(row['usd']) == pytest.approx(6.0)

    def test_correcting_a_rate_recomputes_the_history(self, database, priced):
        # The reason the rows hold tokens. One UPDATE, and every figure on the
        # dashboard follows -- including last month's.
        priced.record(ModelUsage(provider='claude', model=self.RATE,
                                 input_tokens=1_000_000, output_tokens=0), owner='me')

        with database.connect() as connection:
            connection.execute(
                'UPDATE model_prices SET input_usd_per_million = 2 WHERE model = %s', (self.RATE,)
            )
            row = connection.execute('SELECT usd FROM model_call_costs').fetchone()

        assert float(row['usd']) == pytest.approx(2.0)

    def test_an_unpriced_model_is_null_and_not_free(self, database, priced):
        # Zero would read on a dashboard as "this cost nothing". Null reads as
        # "nobody told me what this costs", which is the truth.
        priced.record(ModelUsage(provider='mystery', model='some.model-nobody-priced'), owner='me')

        with database.connect() as connection:
            row = connection.execute(
                'SELECT usd FROM model_call_costs WHERE model = %s', ('some.model-nobody-priced',)
            ).fetchone()

        assert row['usd'] is None

    def test_every_model_the_application_can_call_has_a_rate(self, database, priced):
        # A model in the chain with no price row is a bill that silently reads
        # as null on every panel.
        from app.infrastructure.embeddings.bedrock import MODELS

        with database.connect() as connection:
            priced_models = {
                row['model'] for row in connection.execute('SELECT model FROM model_prices')
            }

        for model in MODELS:
            assert model.model_id in priced_models, model.model_id

        assert set(PUBLISHED_RATES) <= priced_models

    def test_seeding_twice_does_not_overwrite_a_correction(self, database):
        # Every boot runs the seed. An operator's fix has to survive it.
        seed_prices(database)

        with database.connect() as connection:
            connection.execute(
                'UPDATE model_prices SET input_usd_per_million = 99 WHERE model = %s', (self.RATE,)
            )

        seed_prices(database)

        with database.connect() as connection:
            row = connection.execute(
                'SELECT input_usd_per_million FROM model_prices WHERE model = %s', (self.RATE,)
            ).fetchone()

        assert float(row['input_usd_per_million']) == 99


class TestTheProfitView:
    RATE = 'us.anthropic.claude-haiku-4-5-20251001-v1:0'

    def test_revenue_minus_cost_per_account(self, database):
        seed_prices(database)
        PostgresUsageLedger(database).record(
            ModelUsage(provider='claude', model=self.RATE,
                       input_tokens=1_000_000, output_tokens=0),
            owner='me',
        )

        with database.connect() as connection:
            connection.execute(
                "INSERT INTO purchases (owner, email, plan, credits, cents, status, settled_at) "
                "VALUES ('me', 'me@x.com', 'starter', 15, 2900, 'paid', now())"
            )
            row = connection.execute(
                'SELECT * FROM owner_economics WHERE owner = %s', ('me',)
            ).fetchone()
            rate = connection.execute(
                "SELECT value FROM billing_config WHERE key = 'usd_brl'"
            ).fetchone()

        expected_cost = 1.0 * float(rate['value'])

        assert float(row['revenue_brl']) == pytest.approx(29.0)
        assert float(row['cost_brl']) == pytest.approx(expected_cost)
        assert float(row['profit_brl']) == pytest.approx(29.0 - expected_cost)
        assert float(row['margin']) == pytest.approx((29.0 - expected_cost) / 29.0)

    def test_an_unsettled_purchase_is_not_revenue(self, database):
        # Counting it would make the margin look best exactly when nobody has
        # paid.
        seed_prices(database)

        with database.connect() as connection:
            connection.execute(
                "INSERT INTO purchases (owner, email, plan, credits, cents, status) "
                "VALUES ('me', 'me@x.com', 'starter', 15, 2900, 'awaiting_payment')"
            )
            row = connection.execute(
                'SELECT revenue_brl FROM owner_economics WHERE owner = %s', ('me',)
            ).fetchone()

        assert float(row['revenue_brl']) == 0

    def test_an_account_that_only_spends_shows_a_loss(self, database):
        # Which is what welcome credits are: a deliberate negative margin on an
        # account that has not bought anything yet.
        seed_prices(database)
        PostgresUsageLedger(database).record(
            ModelUsage(provider='claude', model=self.RATE, input_tokens=1_000_000),
            owner='freeloader',
        )

        with database.connect() as connection:
            row = connection.execute(
                'SELECT profit_brl FROM owner_economics WHERE owner = %s', ('freeloader',)
            ).fetchone()

        assert float(row['profit_brl']) < 0

    def test_the_cost_of_one_resume_gathers_every_call_it_made(self, database, stub_selector):
        seed_prices(database)
        ledger = PostgresUsageLedger(database)

        with database.connect() as connection:
            created = connection.execute(
                "INSERT INTO resumes (owner, title, language, job_posting) "
                "VALUES ('me', 'T', 'en', 'posting') RETURNING id"
            ).fetchone()

        resume_id = created['id']
        # The selection and the retrieval that fed it, which is the pair the
        # per-account bill used to miss half of.
        ledger.record(ModelUsage(provider='claude', model=self.RATE, input_tokens=4000,
                                 output_tokens=1000, purpose='selection', attempt=1),
                      resume_id=resume_id, owner='me')
        ledger.record(ModelUsage(provider='claude', model=self.RATE, input_tokens=4200,
                                 output_tokens=1100, purpose='selection', attempt=2),
                      resume_id=resume_id, owner='me')
        ledger.record(ModelUsage(provider='cohere', model='cohere.embed-multilingual-v3',
                                 input_tokens=300, purpose='embedding'),
                      resume_id=resume_id, owner='me')

        with database.connect() as connection:
            row = connection.execute(
                'SELECT * FROM resume_costs WHERE resume_id = %s', (resume_id,)
            ).fetchone()

        assert row['calls'] == 3
        assert row['attempts'] == 2
        assert row['input_tokens'] == 8500
        assert float(row['usd']) > 0
