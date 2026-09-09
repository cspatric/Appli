"""The ceiling on what one caller can spend.

Two things are being checked here, and the second matters more than the first.

That the limiter counts -- which is the easy half.

And that the *table* is honest: every policy names a route that exists, every
route that costs money has one, and the routes a health check and a scrape use
are exempt. A policy keyed on a name nobody registered is not a loose end, it is
a route with no ceiling that reads as though it has one, which is worse than
having written nothing.
"""

from __future__ import annotations

import pytest

from app.presentation.http.throttling import DEFAULT, EXEMPT, POLICIES, Policy


@pytest.fixture
def endpoints(app) -> set[str]:
    return {rule.endpoint for rule in app.url_map.iter_rules()}


#: Registered only when the deployment configures them, so they are absent from
#: the fixture app. Named here rather than dropped from the check: they are
#: still routes, and a policy for one still has to be spelled correctly.
CONDITIONAL = frozenset({'appmax.webhook'})


class TestTheTable:
    def test_every_policy_names_a_route_that_exists(self, endpoints):
        # The failure this catches: a route renamed, its policy left behind, and
        # an expensive endpoint quietly running with the default ceiling while
        # the table says otherwise.
        assert set(POLICIES) - CONDITIONAL <= endpoints

    def test_including_the_ones_only_some_deployments_publish(self, settings):
        # Built with Appmax configured, so the two routes it adds are in the map
        # and their policies can be checked like every other.
        from dataclasses import replace

        from app import create_app

        configured = create_app(replace(settings, appmax_external_key='key'))
        names = {rule.endpoint for rule in configured.url_map.iter_rules()}

        assert CONDITIONAL <= names

    def test_and_so_does_every_exemption(self, endpoints):
        # Worse in the other direction: an exemption for a name nobody
        # registered is a route being counted that was meant not to be.
        assert EXEMPT <= endpoints

    def test_nothing_is_both_exempt_and_metered(self):
        assert not EXEMPT & set(POLICIES)

    @pytest.mark.parametrize('endpoint', [
        'resumes.generate',
        'resumes.import_posting',
        'resumes.read_posting',
        'resumes.template_example',
        'auth.register',
        'auth.password_login',
        'auth.forgot_password',
        'auth.reset_password',
    ])
    def test_everything_that_costs_money_is_named(self, endpoint):
        # A model call, a LaTeX compilation, an email, or a password hash. Each
        # of these is somebody else's money or CPU spent by a stranger typing.
        assert endpoint in POLICIES

    def test_the_expensive_routes_count_the_account_as_well_as_the_address(self):
        # An address is cheap to change and a proxy pool is cheaper. What is not
        # cheap is another verified account.
        for endpoint in ('resumes.generate', 'resumes.import_posting', 'resumes.read_posting'):
            assert POLICIES[endpoint].per_account > 0, endpoint

    def test_the_door_never_stops_counting_the_address(self):
        # These are the routes where the caller is trying to *become* somebody,
        # so counting by the account they claim would be counting a field they
        # chose.
        for endpoint in ('auth.register', 'auth.password_login', 'auth.forgot_password'):
            assert POLICIES[endpoint].ip_always is True, endpoint

    def test_the_scrape_and_the_health_check_are_never_refused(self):
        # A Prometheus that falls behind must not be throttled by the thing it
        # is measuring, and a load balancer must not take an instance out at the
        # moment it is busiest.
        assert 'metrics' in EXEMPT
        assert 'resumes.liveness' in EXEMPT

    def test_an_unlisted_route_still_has_a_ceiling(self):
        # The whole point of a default: adding a route can no longer mean
        # forgetting to protect it.
        assert DEFAULT.per_ip > 0


class TestCounting:
    def _tighten(self, app, endpoint: str, policy: Policy) -> None:
        POLICIES[endpoint] = policy

    def test_a_flood_is_refused_with_a_retry_after(self, client, app, monkeypatch):
        monkeypatch.setitem(POLICIES, 'resumes.list_templates', Policy(per_ip=3, per_account=3))

        answers = [client.get('/api/templates') for _ in range(5)]
        codes = [answer.status_code for answer in answers]

        assert codes[:3] == [200, 200, 200]
        assert codes[3:] == [429, 429]
        assert int(answers[-1].headers['Retry-After']) >= 1
        assert answers[-1].get_json()['error']

    def test_what_is_left_is_published_before_it_runs_out(self, client, monkeypatch):
        monkeypatch.setitem(POLICIES, 'resumes.list_templates', Policy(per_ip=5, per_account=5))

        first = client.get('/api/templates')

        assert first.headers['X-RateLimit-Limit'] == '5'
        assert first.headers['X-RateLimit-Remaining'] == '4'

    def test_one_route_running_out_does_not_close_another(self, client, monkeypatch):
        monkeypatch.setitem(POLICIES, 'resumes.list_templates', Policy(per_ip=1, per_account=1))

        client.get('/api/templates')

        assert client.get('/api/templates').status_code == 429
        assert client.get('/api/plans').status_code == 200

    def test_the_health_check_is_never_counted(self, client, monkeypatch):
        monkeypatch.setitem(POLICIES, 'resumes.liveness', Policy(per_ip=1, per_account=1))

        # Exempt is checked before the table is read, so even a policy that
        # names it does nothing.
        assert all(client.get('/healthz').status_code == 200 for _ in range(5))

    def test_signing_in_is_metered_by_address_before_anybody_is_signed_in(
        self, anonymous, monkeypatch
    ):
        # The credential-stuffing case: no session, so an account bucket would
        # have nothing to count against.
        monkeypatch.setitem(POLICIES, 'auth.password_login', Policy(per_ip=2, ip_always=True))

        for _ in range(2):
            anonymous.post('/auth/login', json={'email': 'a@b.com', 'password': 'wrong'})

        refused = anonymous.post('/auth/login', json={'email': 'a@b.com', 'password': 'wrong'})

        assert refused.status_code == 429

    def test_a_refusal_is_counted_for_the_dashboard(self, client, monkeypatch):
        from app.infrastructure.telemetry import metrics

        monkeypatch.setitem(POLICIES, 'resumes.list_templates', Policy(per_ip=1, per_account=1))
        before = metrics.rate_limited_total.labels('resumes.list_templates', 'account')._value.get()

        client.get('/api/templates')
        client.get('/api/templates')

        after = metrics.rate_limited_total.labels('resumes.list_templates', 'account')._value.get()

        assert after == before + 1
