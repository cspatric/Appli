"""What this server writes down about what happened, and why in this shape.

Before this file the application logged what Python logs by default: whatever a
module chose to say, in a human sentence, with no request attached to it. That
is enough to read while you are watching a terminal and close to useless
afterwards. "Resume Created(id=1) failed" does not say who asked, from where,
how long it took, or what the request before it was.

**One line per request, as JSON.** Not for tidiness -- for querying. A log line
is only worth keeping if a question can be asked of it later, and
``status >= 500 | line_format ...`` is a question you can ask of an object and
not of a sentence. The fields are flat and the names are boring on purpose:
Loki indexes labels and greps the rest, so the cost of a field nobody queries is
a few bytes and the cost of a missing one is an incident you cannot reconstruct.

**Every line carries the request it belongs to.** A ``request_id`` is minted on
arrival -- or taken from ``X-Request-Id`` if a proxy already made one -- and
held in a context variable, so a warning raised four layers down inside a use
case comes out attached to the request that caused it without a single function
having to pass it along. It goes back on the response too, which is what lets
somebody paste the id from a failure straight into a log query.

**And the trace, when there is one.** ``trace_id`` and ``span_id`` are read from
whatever span is current, in the format Tempo uses, so a log line links to a
trace and a trace links back. That is the whole reason both exist: a trace says
where the 31 seconds went, and the logs say what the code thought it was doing
while they went there.

**And who, when it is known.** ``owner`` is the account id, never the email. The
id is what every table is keyed on, so it is what joins a log line to a row; the
address is a person's name and does not belong in a log aggregator that a
support engineer can grep.

**What is deliberately not logged.** No passwords, no tokens, no reset links, no
request bodies, and no query strings on the routes that carry a token. A log
aggregator is a second copy of everything in it, kept longer than the request
and readable by more people, which makes "we log everything" a way of turning a
secret into a permanent one.
"""

from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from flask import Flask, Response, g, request

#: The current request's id, readable from anywhere without being passed.
request_id: ContextVar[str] = ContextVar('request_id', default='')

#: Header a proxy may have set already. Reused rather than replaced, so one id
#: follows a request across every service that touched it.
REQUEST_ID_HEADER = 'X-Request-Id'

#: How large the log file grows before it is rotated. Three kept behind it.
MAX_LOG_BYTES = 32 * 1024 * 1024

#: Longest id accepted from outside. It is echoed into every log line and into
#: the response, so an unbounded one is somebody else writing in our logs.
MAX_REQUEST_ID = 64

#: Attributes `logging` puts on every record. Anything *not* in here was added
#: by the caller through `extra=` and is worth keeping, which is what lets a use
#: case attach `event='rate_limited'` and have it come out as a field.
STANDARD = frozenset({
    'args', 'asctime', 'created', 'exc_info', 'exc_text', 'filename', 'funcName',
    'levelname', 'levelno', 'lineno', 'message', 'module', 'msecs', 'msg', 'name',
    'pathname', 'process', 'processName', 'relativeCreated', 'stack_info',
    'taskName', 'thread', 'threadName',
})

#: Routes whose query string is never written down.
#:
#: The reset link carries a one-time credential. It is in the fragment, which a
#: browser does not send -- but a link pasted by hand, or a client that gets it
#: wrong, can still arrive with it in the query, and the log is the one place it
#: would then be kept.
SECRET_QUERIES = ('/auth/password/reset', '/reset-password')


def _trace_ids() -> tuple[str, str]:
    """The current trace and span, in Tempo's hexadecimal, or two empty strings."""
    try:
        from opentelemetry import trace  # noqa: PLC0415 -- optional dependency
    except ImportError:
        return '', ''

    context = trace.get_current_span().get_span_context()

    if not context.is_valid:
        return '', ''

    return format(context.trace_id, '032x'), format(context.span_id, '016x')


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with whatever the caller attached."""

    def format(self, record: logging.LogRecord) -> str:
        trace_id, span_id = _trace_ids()

        payload: dict[str, Any] = {
            'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(record.created))
            + f'.{int(record.msecs):03d}Z',
            'level': record.levelname,
            'logger': record.name,
            'message': record.getMessage(),
        }

        if (current := request_id.get()):
            payload['request_id'] = current

        if trace_id:
            payload['trace_id'] = trace_id
            payload['span_id'] = span_id

        # Whatever the call site attached through `extra=`. Last, so a field a
        # caller cares about is never silently shadowed by one of ours -- and
        # first-class, because this is how an event becomes queryable.
        for key, value in record.__dict__.items():
            if key not in STANDARD and not key.startswith('_'):
                payload[key] = value

        if record.exc_info:
            payload['exception'] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str, ensure_ascii=False)


def install_log_format(level: str = 'INFO', *, as_json: bool = True, path: str = '') -> None:
    """Point the root logger at stdout in one format, and optionally at a file.

    Stdout is the real answer: the process is run by Docker, by systemd or by a
    terminal, and every one of those already knows how to collect a stream.

    The file is for the one case stdout does not cover -- ``flask run`` on a
    laptop, whose output goes to a terminal that nothing is reading. Promtail
    tails the file, so the development server's logs reach the same Grafana as
    the deployed one\'s without anybody having to remember a shell pipe. Off
    unless ``LOG_FILE`` is set, and rotated, because an unrotated log on a
    laptop is a full disk eventually.

    Called before the application is built, so a failure during boot is logged
    in the same shape as everything after it.
    """
    formatter: logging.Formatter = (
        JsonFormatter() if as_json
        else logging.Formatter('%(asctime)s %(levelname)-7s %(name)s: %(message)s')
    )

    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]

    if path:
        file = Path(path)
        file.parent.mkdir(parents=True, exist_ok=True)
        # Always JSON on disk, whatever the terminal is set to: the file exists
        # to be parsed by a log shipper, and a human-readable line there would
        # be a file nothing can query.
        rotating = RotatingFileHandler(file, maxBytes=MAX_LOG_BYTES, backupCount=3)
        rotating.setFormatter(JsonFormatter())
        handlers.append(rotating)

    for handler in handlers:
        handler.setFormatter(handler.formatter or formatter)

    handlers[0].setFormatter(formatter)

    for handler in handlers:
        # Marked, so calling this twice replaces our handlers instead of adding
        # a second copy of each -- and, more to the point, so it replaces *only*
        # ours. Clearing the root logger outright is the obvious implementation
        # and it is wrong: it also removes whatever the process running this put
        # there. pytest's `caplog` is one of those, and a library that silently
        # unplugs its host's logging is a library that cannot be tested.
        handler.installed_by_appli = True  # type: ignore[attr-defined]

    root = logging.getLogger()
    root.handlers[:] = [
        existing for existing in root.handlers
        if not getattr(existing, 'installed_by_appli', False)
    ] + handlers
    root.setLevel(level.upper())

    # Werkzeug's own access line is the same request in a second, worse format:
    # no id, no duration, no account. Silenced rather than left to duplicate.
    logging.getLogger('werkzeug').setLevel(logging.WARNING)


def install_request_logging(app: Flask, owner_of: Callable[[], str | None]) -> None:
    """One structured line per request, and an id that follows it everywhere.

    ``owner_of`` answers "who is signed in", and it is passed in rather than
    imported. This module is infrastructure and the answer lives in the
    presentation layer, so importing it here would point a dependency the wrong
    way through the application -- and the app factory, which is above both,
    already knows how to hand it over.
    """
    log = logging.getLogger('appli.access')

    @app.before_request
    def _open() -> None:
        given = (request.headers.get(REQUEST_ID_HEADER) or '').strip()
        # Taken from outside only if it looks like an id. A header is caller
        # controlled, so it is length-capped and stripped of anything that could
        # forge a second field in a log line somebody greps.
        usable = ''.join(c for c in given if c.isalnum() or c in '-_')[:MAX_REQUEST_ID]

        g.request_id = usable or uuid.uuid4().hex
        g.request_id_token = request_id.set(g.request_id)
        g.started_at = time.perf_counter()

    @app.after_request
    def _close(response: Response) -> Response:
        response.headers.setdefault(REQUEST_ID_HEADER, getattr(g, 'request_id', ''))

        started = getattr(g, 'started_at', None)
        endpoint = request.endpoint or 'unknown'

        # The scrape is not an event. Every fifteen seconds forever, it would be
        # the most common line in the log and the least informative.
        if endpoint == 'metrics':
            return response

        try:
            owner = owner_of()
        except Exception:  # noqa: BLE001 -- logging must never be what fails
            owner = None

        log.info(
            '%s %s %s',
            request.method,
            request.path,
            response.status_code,
            extra={
                'event': 'request',
                'method': request.method,
                'path': request.path,
                'endpoint': endpoint,
                'status': response.status_code,
                'duration_ms': round((time.perf_counter() - started) * 1000, 2)
                if isinstance(started, float) else None,
                'bytes': response.calculate_content_length(),
                # The address `ProxyFix` resolved, which behind Caddy is the
                # client's and not the proxy's.
                'ip': request.remote_addr,
                'user_agent': request.user_agent.string[:200],
                'referer': (request.referrer or '')[:200],
                # The account, never the email. See the module docstring.
                'owner': owner,
                'authenticated': owner is not None,
                'query': '' if request.path in SECRET_QUERIES else request.query_string.decode()[:200],
            },
        )

        return response

    @app.teardown_request
    def _forget(error: BaseException | None = None) -> None:
        # The context variable outlives the request otherwise, and a worker
        # thread reusing the greenlet would attach the previous request's id to
        # the next one's lines.
        token = getattr(g, 'request_id_token', None)

        if token is not None:
            request_id.reset(token)


__all__ = [
    'JsonFormatter',
    'REQUEST_ID_HEADER',
    'install_log_format',
    'install_request_logging',
    'request_id',
]
