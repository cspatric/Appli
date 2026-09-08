"""OpenTelemetry: one trace per request, spans for everything it touches.

The point of this file is that a slow generation stops being a mystery. A trace
shows, on one timeline, the request arriving, the profile being read out of
Postgres, the posting being embedded, the model being called -- twice, if the
fidelity check rejected the first answer -- and pdflatex running. The 31 seconds
a resume takes are then 31 seconds *somewhere*, and it is usually not where you
would guess.

Three instrumentations are automatic and worth naming:

- **Flask** opens the root span and names it after the route rather than the URL,
  so `/api/resumes/4.pdf` and `/api/resumes/9.pdf` are one operation with a
  latency distribution instead of two strangers;
- **psycopg** spans every statement, which is what makes an N+1 visible as
  forty sibling spans rather than as "the request was slow";
- **httpx** spans the outbound calls, so Bedrock's own latency and our round
  trip to it are two numbers instead of one.

**It is off unless a collector is configured.** No `OTEL_EXPORTER_OTLP_ENDPOINT`
means the tracer provider is never installed, every `start_as_current_span`
returns the no-op span the API provides, and nothing is buffered waiting for a
collector that is not coming. That matters for more than tidiness: the exporter
retries, and an application that traces into nowhere spends its own memory doing
it.
"""

from __future__ import annotations

import logging

from ...config import Settings

log = logging.getLogger(__name__)

_started = False


def install_tracing(settings: Settings, app: object | None = None) -> bool:
    """Wire up tracing, if there is somewhere to send it.

    Returns whether it was installed, which is what the health endpoint reports:
    "tracing is off" is a normal state and worth being able to see, rather than
    something to infer from an empty dashboard.
    """
    global _started  # noqa: PLW0603 - a process-wide provider, installed once

    if not settings.otlp_endpoint:
        return False

    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    if not _started:
        provider = TracerProvider(resource=Resource.create({
            'service.name': settings.otlp_service_name,
            'service.version': settings.version,
            # Which half of the application a span came from. The API and the
            # worker run the same code and the same graph, and a trace that
            # cannot tell them apart cannot answer "is the queue the slow part".
            'service.instance.role': settings.role,
        }))
        provider.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(endpoint=f'{settings.otlp_endpoint.rstrip("/")}/v1/traces')
        ))
        trace.set_tracer_provider(provider)

        _instrument_libraries()
        _started = True

        log.info('Tracing to %s as %s', settings.otlp_endpoint, settings.otlp_service_name)

    if app is not None:
        from opentelemetry.instrumentation.flask import FlaskInstrumentor

        # Per-application rather than global: the test suite builds dozens of
        # them, and the global hook would instrument the first one and then
        # complain about every one after it.
        FlaskInstrumentor().instrument_app(app)

    return True


def _instrument_libraries() -> None:
    """Postgres and httpx, each guarded.

    Wrapped individually because a missing instrumentation package is not a
    reason to run untraced -- it is a reason to run with one fewer span kind,
    and to say which one is missing.
    """
    try:
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

        PsycopgInstrumentor().instrument(enable_commenter=True)
    except Exception as failure:  # noqa: BLE001 - one span kind, not the request path
        log.warning('Postgres will not be traced: %s', failure)

    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
    except Exception as failure:  # noqa: BLE001
        log.warning('Outbound HTTP will not be traced: %s', failure)


def install_worker_tracing(settings: Settings) -> bool:
    """The same, plus Celery, for a worker process.

    Celery's instrumentation is what carries the trace across the broker: the
    span that published the task and the span that ran it belong to one trace,
    minutes and one process apart. Without it a queued generation is two
    unrelated traces and the wait between them is invisible.
    """
    if not install_tracing(settings):
        return False

    try:
        from opentelemetry.instrumentation.celery import CeleryInstrumentor

        CeleryInstrumentor().instrument()
    except Exception as failure:  # noqa: BLE001
        log.warning('Celery will not be traced: %s', failure)

    return True
