"""The OpenAPI document, derived from the code that serves the API.

FastAPI's docs are good because nobody writes them: the schema comes from the
same declarations that validate the requests. This module reproduces that on
Flask.

Each view is annotated with ``@document(...)``, which attaches an ``Operation``
to the function. Building the document then walks Flask's own URL map, reads
those annotations, and asks Pydantic for the JSON Schema of the request and
response models. Nothing is transcribed by hand, so the published contract
cannot drift from the enforced one -- and a route with no annotation simply does
not appear, instead of appearing as a lie.

Served at three paths, as FastAPI does: ``/openapi.json``, ``/docs`` (Swagger UI)
and ``/redoc``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from flask import Blueprint, Flask, jsonify
from pydantic import BaseModel
from pydantic.json_schema import models_json_schema

from .schemas import ErrorResponse

#: Flask writes ``/resumes/<int:resume_id>``; OpenAPI wants ``/resumes/{resume_id}``.
PATH_PARAMETER = re.compile(r'<(?:(?P<converter>[a-zA-Z_]+):)?(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)>')

CONVERTER_TYPES = {
    'int': {'type': 'integer'},
    'float': {'type': 'number'},
    'string': {'type': 'string'},
    'path': {'type': 'string'},
    'uuid': {'type': 'string', 'format': 'uuid'},
}

SCHEMA_REF = '#/components/schemas/{model}'

DOCUMENT_ATTRIBUTE = '__openapi_operation__'


@dataclass
class Operation:
    """What one endpoint promises."""

    summary: str
    description: str = ''
    tags: tuple[str, ...] = ()
    request: type[BaseModel] | None = None
    responses: dict[int, type[BaseModel] | None] = field(default_factory=dict)
    produces: str = 'application/json'


def document(
    *,
    summary: str,
    description: str = '',
    tags: Sequence[str] = (),
    request: type[BaseModel] | None = None,
    responses: dict[int, type[BaseModel] | None] | None = None,
    produces: str = 'application/json',
) -> Callable:
    """Attach an ``Operation`` to a view function.

    A decorator that only annotates -- it does not wrap the call, so it cannot
    change behaviour, and a bug in the documentation layer cannot break a route.
    """
    def decorate(view: Callable) -> Callable:
        setattr(view, DOCUMENT_ATTRIBUTE, Operation(
            summary=summary,
            description=description.strip(),
            tags=tuple(tags),
            request=request,
            responses=responses or {},
            produces=produces,
        ))

        return view

    return decorate


def _openapi_path(rule: str) -> tuple[str, list[dict[str, Any]]]:
    parameters = []

    for match in PATH_PARAMETER.finditer(rule):
        parameters.append({
            'name': match.group('name'),
            'in': 'path',
            'required': True,
            'schema': CONVERTER_TYPES.get(match.group('converter') or 'string', {'type': 'string'}),
        })

    return PATH_PARAMETER.sub(lambda m: '{' + m.group('name') + '}', rule), parameters


def _collect_models(app: Flask) -> tuple[list[type[BaseModel]], dict[str, Any]]:
    """Every model the API mentions, and the shared ``$defs`` they compile to.

    Asking Pydantic for all of them in one go rather than model by model is what
    keeps nested models (a finding inside a content inside a state) as one
    definition with references, instead of the same object inlined four times.
    """
    models: list[type[BaseModel]] = [ErrorResponse]

    for view in app.view_functions.values():
        operation: Operation | None = getattr(view, DOCUMENT_ATTRIBUTE, None)

        if operation is None:
            continue

        if operation.request is not None:
            models.append(operation.request)

        models.extend(model for model in operation.responses.values() if model is not None)

    unique = list(dict.fromkeys(models))
    _, definitions = models_json_schema(
        [(model, 'validation') for model in unique], ref_template=SCHEMA_REF
    )

    return unique, definitions.get('$defs', {})


def _reference(model: type[BaseModel]) -> dict[str, str]:
    return {'$ref': SCHEMA_REF.format(model=model.__name__)}


def build_document(app: Flask, *, title: str, version: str, description: str) -> dict[str, Any]:
    """Assemble the whole OpenAPI document for this application."""
    _, schemas = _collect_models(app)
    paths: dict[str, dict[str, Any]] = {}

    for rule in app.url_map.iter_rules():
        view = app.view_functions.get(rule.endpoint)
        operation: Operation | None = getattr(view, DOCUMENT_ATTRIBUTE, None)

        if operation is None:
            continue

        path, parameters = _openapi_path(str(rule))

        for method in sorted(rule.methods or set()):
            if method in ('HEAD', 'OPTIONS'):
                continue

            entry: dict[str, Any] = {
                'summary': operation.summary,
                'description': operation.description,
                'tags': list(operation.tags),
                'responses': _responses(operation),
            }

            if parameters:
                entry['parameters'] = parameters

            if operation.request is not None:
                entry['requestBody'] = {
                    'required': True,
                    'content': {'application/json': {'schema': _reference(operation.request)}},
                }

            paths.setdefault(path, {})[method.lower()] = entry

    return {
        'openapi': '3.1.0',
        'info': {'title': title, 'version': version, 'description': description.strip()},
        'paths': paths,
        'components': {'schemas': schemas},
    }


def _responses(operation: Operation) -> dict[str, Any]:
    responses: dict[str, Any] = {}

    for status, model in sorted(operation.responses.items()):
        if model is None:
            responses[str(status)] = {
                'description': 'The file itself.',
                'content': {operation.produces: {'schema': {'type': 'string', 'format': 'binary'}}},
            }

            continue

        responses[str(status)] = {
            'description': model.__doc__.strip().splitlines()[0] if model.__doc__ else '',
            'content': {'application/json': {'schema': _reference(model)}},
        }

    return responses


def docs_blueprint(
    *,
    title: str,
    version: str,
    description: str,
) -> Blueprint:
    """The three documentation endpoints.

    Swagger UI and ReDoc load from a CDN, which is what FastAPI does too: it
    keeps a few hundred kilobytes of vendored assets out of the repository, at
    the cost of needing the network to render the page. The document itself, at
    ``/openapi.json``, is generated locally and works offline.
    """
    blueprint = Blueprint('docs', __name__)

    @blueprint.get('/openapi.json')
    def openapi_document() -> Any:
        from flask import current_app

        return jsonify(build_document(
            current_app, title=title, version=version, description=description
        ))

    @blueprint.get('/docs')
    def swagger_ui() -> str:
        return _SWAGGER_PAGE.format(title=title)

    @blueprint.get('/redoc')
    def redoc() -> str:
        return _REDOC_PAGE.format(title=title)

    return blueprint


_SWAGGER_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} — API</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
  <script>
    window.ui = SwaggerUIBundle({{
      url: '/openapi.json',
      dom_id: '#swagger-ui',
      deepLinking: true,
      tryItOutEnabled: true,
    }});
  </script>
</body>
</html>
"""

_REDOC_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} — API reference</title>
  <style>body {{ margin: 0; }}</style>
</head>
<body>
  <redoc spec-url="/openapi.json"></redoc>
  <script src="https://cdn.jsdelivr.net/npm/redoc@2/bundles/redoc.standalone.js"></script>
</body>
</html>
"""
