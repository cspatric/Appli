"""Prometheus metrics, and a deliberate line about what does not go in them.

**What belongs here: rates, errors, durations.** Per route, per provider, per
status. Low cardinality, cheap to scrape, and the right shape for "is it up, is
it slow, is it erroring" — the questions you ask at 3am with no idea what is
wrong.

**What does not belong here: the bill.** There is no `owner` label anywhere in
this file and there must not be one. Two reasons, and the second is the one that
actually decides it:

1. Cardinality. Prometheus keeps a time series per distinct label combination in
   memory. A label with one value per user is unbounded by design, and the usual
   ending is a Prometheus that dies at the moment there are enough customers for
   the bill to matter.
2. It cannot be exact. Prometheus samples — a counter is scraped every fifteen
   seconds, a missed scrape is a gap that `rate()` interpolates over, and a
   restart resets it. That is entirely fine for "requests per second" and
   completely unacceptable for "what do we charge this account". A bill is not
   an estimate.

So the bill is rows in Postgres and Grafana reads it over the SQL datasource,
where a query can be exact, can group by anything, and can join revenue to cost.
These metrics answer the operational half, and there is a `model_calls` table
answering the financial half. Both dashboards say which is which.

Token counters *are* here, without an owner label, because "are we suddenly
burning twice the tokens" is an operational question that wants an alert rather
than a report.

There are deliberately **no** counters for generation outcomes, durations or
fidelity findings, and that is not an omission. Every one of those is already a
column: `resumes.status`, `resumes.created_at`, `model_calls.latency_ms`,
`model_calls.attempt`, and the findings inside `resumes.content`. A counter
beside them would be a second, lossier copy of the same fact that could disagree
with the first -- and the SQL version can group by account, which the counter
could never do.
"""

from __future__ import annotations

import os
import secrets
import time
from typing import Any

from flask import Flask, Response, request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

#: Where the workers pool their counters, when there is more than one of them.
#:
#: `prometheus_client` keeps its registry in process memory, and gunicorn runs
#: two workers. A scrape reaches whichever one the socket hands it, so the
#: dashboard shows one worker's half of the traffic -- and a different half
#: every fifteen seconds, which reads as a service that keeps losing requests.
#: Setting this makes each worker write its counters to a shared directory and
#: the scrape read all of them. The directory is set in the Dockerfile, because
#: that is where the number of workers is decided.
MULTIPROC_DIR = 'PROMETHEUS_MULTIPROC_DIR'

#: Buckets in seconds, chosen for what this application actually does. The
#: default Prometheus buckets top out at 10s, which would put every single
#: resume generation in the `+Inf` bucket and make the p95 meaningless — a
#: generation here takes about 30 seconds and the interesting question is
#: whether it took 30 or 120.
REQUEST_BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)
MODEL_BUCKETS = (0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0, 240.0)

#: The endpoint name the scrape route is registered under, so the hook that
#: skips it and the route that defines it cannot drift apart.
METRICS_ENDPOINT = 'metrics'

requests_total = Counter(
    'resume_http_requests_total',
    'HTTP requests served.',
    ('method', 'endpoint', 'status'),
)

request_duration = Histogram(
    'resume_http_request_duration_seconds',
    'How long a request took, end to end.',
    ('method', 'endpoint'),
    buckets=REQUEST_BUCKETS,
)

in_flight = Gauge(
    'resume_http_requests_in_flight',
    'Requests being served right now.',
)

model_calls_total = Counter(
    'resume_model_calls_total',
    'Calls to a model, by what it was for and how it went.',
    # `attempt` is the graph's retry cycle, and it is the one label here that
    # earns its cardinality: it takes three values at most, and the ratio of
    # attempt=2 to attempt=1 is how often the fidelity check is rejecting an
    # answer -- which is a number worth alerting on rather than reporting on.
    ('provider', 'model', 'purpose', 'outcome', 'attempt'),
)

model_duration = Histogram(
    'resume_model_call_duration_seconds',
    'How long a model took to answer.',
    ('provider', 'purpose'),
    buckets=MODEL_BUCKETS,
)

model_tokens_total = Counter(
    'resume_model_tokens_total',
    'Tokens consumed. No owner label: see the module docstring.',
    ('provider', 'model', 'purpose', 'direction'),
)

rate_limited_total = Counter(
    'resume_rate_limited_total',
    'Requests refused by the rate limiter.',
    # `scope` says which ceiling was hit -- the address or the account -- and
    # the two mean different things: a burst of `ip` is somebody scanning, a
    # burst of `account` is one customer with a script, and the response to
    # each is not the same. Both are bounded to two values, so the label is
    # free.
    ('endpoint', 'scope'),
)


#: Addresses a scrape is allowed from when no token is configured. The two
#: loopback forms, and nothing else: a deployment behind a proxy sees the
#: proxy's address here, not the client's, so anything wider would be trusting
#: a header somebody else can set.
LOOPBACK = frozenset({'127.0.0.1', '::1'})


def _may_scrape(token: str) -> bool:
    """Whether this request may read the metrics. See ``prometheus``."""
    if token:
        presented = request.headers.get('Authorization', '')

        # Compared in constant time. The comparison is short and the secret is
        # low-value, so this is precaution rather than a fix -- and it is free.
        return secrets.compare_digest(presented, f'Bearer {token}')

    return (request.remote_addr or '') in LOOPBACK


def install_metrics(app: Flask) -> None:
    """Time every request, and publish ``/metrics``.

    The endpoint label is Flask's endpoint name, never the URL path. That is the
    whole cardinality question for a request metric: `/api/resumes/<int:id>.pdf`
    is one series with a useful latency distribution, while the raw paths would
    be one series per resume ever downloaded.
    """
    @app.before_request
    def _start_timing() -> None:
        request.environ['resume.started'] = time.perf_counter()
        in_flight.inc()

    @app.teardown_request
    def _finish_timing(error: BaseException | None = None) -> None:
        in_flight.dec()

    @app.after_request
    def _record(response: Response) -> Response:
        started = request.environ.get('resume.started')
        # `unknown` is a request that matched no route, which is a 404 -- and
        # worth keeping as its own series, because a burst of them is somebody
        # scanning.
        endpoint = request.endpoint or 'unknown'

        # The metrics endpoint does not measure itself. The name is the module
        # constant rather than a literal: the view is registered on the app and
        # not on a blueprint, so its endpoint is bare `metrics` -- guessing
        # `metrics.prometheus` made the guard silently never fire, and a scrape
        # every fifteen seconds became the busiest route on the dashboard.
        if endpoint == METRICS_ENDPOINT:
            return response

        requests_total.labels(request.method, endpoint, str(response.status_code)).inc()

        if isinstance(started, float):
            request_duration.labels(request.method, endpoint).observe(
                time.perf_counter() - started
            )

        return response

    @app.route('/metrics', endpoint=METRICS_ENDPOINT)
    def prometheus() -> Any:
        """The scrape endpoint, which is not for the public.

        It carries no personal data — the series are labelled by endpoint name,
        provider and status, never by owner — and it was still the wrong thing
        to serve to anybody who asked. Request counts, error rates, model spend
        and the process's own memory are an operational map of the deployment,
        and reading it is how somebody decides what to probe next.

        Two ways in, and the order matters. A **token**, when one is
        configured, because that is what works for a scraper on another host.
        Otherwise **loopback only**, which is the right default for a laptop and
        for a compose stack where Prometheus shares the network namespace — and
        which fails closed on a public host rather than quietly staying open.

        The refusal is 404 rather than 401. There is nothing to negotiate here
        and no client that should retry with credentials; saying "this exists
        and you may not have it" only confirms what is worth coming back for.
        """
        settings = app.extensions['resume_services'].settings

        if not _may_scrape(settings.metrics_token):
            return Response('Not Found', status=404, mimetype='text/plain')

        return Response(_render(), mimetype=CONTENT_TYPE_LATEST)


def _render() -> bytes:
    """The exposition text, from this process or from all of them.

    One process is the common case and needs nothing. With several, the numbers
    only add up if they are collected from the shared directory -- see
    ``MULTIPROC_DIR``.
    """
    if not os.environ.get(MULTIPROC_DIR):
        return generate_latest()

    from prometheus_client import CollectorRegistry, multiprocess  # noqa: PLC0415

    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry)

    return generate_latest(registry)


def observe_model_call(
    provider: str, model: str, purpose: str, seconds: float, *, ok: bool = True,
    input_tokens: int = 0, output_tokens: int = 0, attempt: int = 1,
) -> None:
    """One model call, in the operational metrics."""
    model_calls_total.labels(
        provider, model, purpose, 'ok' if ok else 'failed', str(attempt)
    ).inc()
    model_duration.labels(provider, purpose).observe(seconds)
    model_tokens_total.labels(provider, model, purpose, 'input').inc(input_tokens)
    model_tokens_total.labels(provider, model, purpose, 'output').inc(output_tokens)
