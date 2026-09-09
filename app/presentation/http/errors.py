"""Turning an exception into the response this API promised.

Without these, an unhandled error on an ``/api/`` route answers with Flask's HTML
error page. The OpenAPI document says every failure is an ``ErrorResponse``, the
client is parsing JSON, and it gets ``<!doctype html>`` -- a contract broken at
the worst possible moment, when something has already gone wrong.

The page keeps Flask's HTML, because a person looking at a browser is better
served by it than by a JSON blob.
"""

from __future__ import annotations

import logging
from typing import Any

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

from ...domain.errors import AccessDenied, AuthenticationFailed, ResumeError

log = logging.getLogger(__name__)


def wants_json() -> bool:
    return request.path.startswith('/api/') or request.is_json


#: What Werkzeug says when nobody has said anything better, and what to say
#: instead.
#:
#: Its defaults are written for somebody who typed an address into a browser --
#: "if you entered the URL manually please check your spelling" -- and they now
#: reach a screen. A person who followed a stale link inside the application
#: did not type anything and has no spelling to check; what they need to know
#: is that the thing is not there.
#:
#: Only the *default* is replaced. A route that aborts with its own sentence
#: wrote that sentence on purpose and keeps it.
PLAINER = {
    404: 'That is not here. It may have been deleted, or the link may be out of date.',
    405: 'That address does not take this kind of request.',
    413: 'That is too large to send.',
}


def _readable(error: HTTPException) -> str:
    """The message a person gets, which is not always the one Werkzeug wrote."""
    default = type(error).description if isinstance(type(error).description, str) else None
    plainer = PLAINER.get(error.code or 0)

    if plainer and (error.description == default or not error.description):
        return plainer

    return error.description or error.name


def install_error_handlers(app: Flask) -> None:
    @app.errorhandler(HTTPException)
    def http_error(error: HTTPException) -> Any:
        if not wants_json():
            return error

        return jsonify({'error': _readable(error)}), error.code or 500

    @app.errorhandler(AccessDenied)
    def access_denied(error: AccessDenied) -> Any:
        # A refusal is a security event, and this is the one place every one of
        # them passes through. Logged here rather than at each route for the
        # usual reason: a route added tomorrow is a route nobody remembered to
        # add a log line to.
        log.warning(
            'Refused %s %s: %s',
            request.method, request.path, error,
            extra={'event': 'access_denied', 'path': request.path, 'ip': request.remote_addr},
        )

        return jsonify({'error': str(error)}), 403

    @app.errorhandler(AuthenticationFailed)
    def authentication_failed(error: AuthenticationFailed) -> Any:
        # The line a credential-stuffing run makes thousands of. It carries the
        # address and not the address that was tried: an email in a log is a
        # person's name, and the attempt is already counted by endpoint and IP
        # in `resume_rate_limited_total`.
        log.warning(
            'Authentication failed on %s: %s',
            request.path, error,
            extra={
                'event': 'authentication_failed',
                'path': request.path,
                'ip': request.remote_addr,
            },
        )

        return jsonify({'error': str(error)}), 401

    @app.errorhandler(ResumeError)
    def domain_error(error: ResumeError) -> Any:
        # A failure this application named. Its message was written to be read.
        log.warning('%s on %s: %s', type(error).__name__, request.path, error)

        return jsonify({'error': str(error)}), 500

    @app.errorhandler(Exception)
    def unexpected(error: Exception) -> Any:
        # Anything unnamed: logged in full, reported without detail. The message
        # of an unexpected exception is written for a developer and can carry
        # paths, queries or values that do not belong in a response.
        log.exception('Unhandled error on %s', request.path)

        if not wants_json():
            raise error

        return jsonify({'error': 'Something went wrong on our side.'}), 500
