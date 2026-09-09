"""What the server writes down about each request.

The point of these is not that logging happens -- it is that the *fields* are
there. A log line is only worth keeping if a question can be asked of it later,
and every assertion here is one of those questions: which account, from where,
how long, which request, and was it refused.
"""

from __future__ import annotations

import json
import logging
import sys

import pytest

from app.infrastructure.telemetry.logs import REQUEST_ID_HEADER, JsonFormatter, request_id


@pytest.fixture
def logs(caplog):
    """Captured log records.

    The fixture hands back `caplog` rather than `caplog.records`, and the
    difference is not stylistic: `records` is the list for the phase it is read
    in, so a fixture that returns it returns the *setup* list -- which never
    receives a single line the test itself causes.
    """
    caplog.set_level(logging.INFO)

    return caplog


def events(caplog) -> list[str]:
    return [getattr(record, 'event', None) for record in caplog.records]


def access_line(caplog) -> logging.LogRecord:
    found = [r for r in caplog.records if getattr(r, 'event', None) == 'request']

    assert found, 'no access log line was written'

    return found[-1]


class TestTheAccessLine:
    def test_one_line_per_request(self, client, logs):
        client.get('/api/templates')

        assert len([r for r in logs.records if getattr(r, 'event', None) == 'request']) == 1

    def test_it_says_what_was_asked_and_what_came_back(self, client, logs):
        client.get('/api/templates')
        line = access_line(logs)

        assert line.method == 'GET'
        assert line.path == '/api/templates'
        assert line.endpoint == 'resumes.list_templates'
        assert line.status == 200

    def test_and_how_long_it_took(self, client, logs):
        # The number that turns "it feels slow" into a query.
        client.get('/api/templates')

        assert access_line(logs).duration_ms >= 0

    def test_and_who_asked(self, client, logs):
        # The account id, which joins to every table. Never the email.
        client.get('/api/templates')
        line = access_line(logs)

        assert line.authenticated is True
        assert line.owner
        assert '@' not in str(line.owner)

    def test_and_that_nobody_asked_when_nobody_is_signed_in(self, anonymous, logs):
        anonymous.get('/api/plans')
        line = access_line(logs)

        assert line.authenticated is False
        assert line.owner is None

    def test_and_where_from(self, client, logs):
        client.get('/api/templates')

        assert access_line(logs).ip == '127.0.0.1'

    def test_the_scrape_is_not_an_event(self, client, logs):
        # Every fifteen seconds forever, it would be the most common line in the
        # log and the least informative.
        client.get('/metrics')

        assert not [r for r in logs.records if getattr(r, 'event', None) == 'request']


class TestTheRequestId:
    def test_it_comes_back_on_the_response(self, client):
        # So somebody looking at a failure can paste it straight into a query.
        answer = client.get('/api/templates')

        assert answer.headers[REQUEST_ID_HEADER]

    def test_one_a_proxy_already_made_is_kept(self, client):
        answer = client.get('/api/templates', headers={REQUEST_ID_HEADER: 'abc-123'})

        assert answer.headers[REQUEST_ID_HEADER] == 'abc-123'

    def test_but_not_whatever_it_sent(self, client):
        # The header is caller-controlled and ends up in every log line, so it
        # is stripped of anything that could forge a second field in a log
        # somebody greps, and capped.
        answer = client.get('/api/templates', headers={REQUEST_ID_HEADER: 'a b"c' + 'x' * 500})
        given = answer.headers[REQUEST_ID_HEADER]

        assert len(given) <= 64
        assert ' ' not in given
        assert '"' not in given

    def test_it_does_not_leak_into_the_next_request(self, client):
        # The context variable outlives the request otherwise, and the next one
        # served on the same thread would be logged under the previous id.
        client.get('/api/templates')

        assert request_id.get() == ''


class TestTheShape:
    def test_a_line_is_one_json_object(self):
        record = logging.LogRecord('x', logging.INFO, 'f', 1, 'hello %s', ('world',), None)

        written = json.loads(JsonFormatter().format(record))

        assert written['message'] == 'hello world'
        assert written['level'] == 'INFO'
        assert written['logger'] == 'x'
        assert written['timestamp'].endswith('Z')

    def test_whatever_the_caller_attached_comes_out_as_a_field(self):
        # This is what makes an event queryable rather than merely readable.
        record = logging.LogRecord('x', logging.INFO, 'f', 1, 'm', (), None)
        record.event = 'rate_limited'
        record.endpoint = 'auth.password_login'

        written = json.loads(JsonFormatter().format(record))

        assert written['event'] == 'rate_limited'
        assert written['endpoint'] == 'auth.password_login'

    def test_an_exception_brings_its_traceback(self):
        try:
            raise ValueError('boom')
        except ValueError:
            record = logging.LogRecord('x', logging.ERROR, 'f', 1, 'm', (), sys.exc_info())

        written = json.loads(JsonFormatter().format(record))

        assert 'ValueError: boom' in written['exception']


class TestSecurityEvents:
    def test_a_wrong_password_is_written_down(self, anonymous, logs):
        # The line a credential-stuffing run makes thousands of.
        anonymous.post('/auth/login', json={'email': 'nobody@example.com', 'password': 'wrong'})

        assert 'authentication_failed' in events(logs)

    def test_and_carries_the_address_rather_than_the_one_that_was_tried(self, anonymous, logs):
        # An email in a log is a person's name, kept longer than the request and
        # readable by more people than the database is.
        anonymous.post('/auth/login', json={'email': 'someone@example.com', 'password': 'x'})
        line = next(r for r in logs.records if getattr(r, 'event', None) == 'authentication_failed')

        assert line.ip == '127.0.0.1'
        assert 'someone@example.com' not in JsonFormatter().format(line)

    def test_signing_out_is_an_event(self, client, post, logs):
        post(client, '/auth/logout')

        assert 'signed_out' in events(logs)

    def test_and_so_is_being_throttled(self, client, logs, monkeypatch):
        from app.presentation.http.throttling import POLICIES, Policy

        monkeypatch.setitem(POLICIES, 'resumes.list_templates', Policy(per_ip=1, per_account=1))
        client.get('/api/templates')
        client.get('/api/templates')

        refused = next(r for r in logs.records if getattr(r, 'event', None) == 'rate_limited')

        assert refused.endpoint == 'resumes.list_templates'
        assert refused.retry_after >= 1
