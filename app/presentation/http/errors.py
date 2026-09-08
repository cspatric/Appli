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


def install_error_handlers(app: Flask) -> None:
    @app.errorhandler(HTTPException)
    def http_error(error: HTTPException) -> Any:
        if not wants_json():
            return error

        return jsonify({'error': error.description or error.name}), error.code or 500

    @app.errorhandler(AccessDenied)
    def access_denied(error: AccessDenied) -> Any:
        return jsonify({'error': str(error)}), 403

    @app.errorhandler(AuthenticationFailed)
    def authentication_failed(error: AuthenticationFailed) -> Any:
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
