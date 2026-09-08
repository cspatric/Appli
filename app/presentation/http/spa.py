"""Serving the built React application.

Flask hands out three things here: the bundle's assets, `index.html` for the
application itself, and -- when there is no build on disk -- a page saying how to
start the dev server. That last one exists because the alternative is a 404 on
`/` for anyone who cloned the repository and ran the API first, which looks like
a broken application rather than a missing build step.

Serving the frontend from the same origin as the API is not just convenient: the
session cookie is `SameSite=Lax` and the CSRF token is read from a second cookie
by JavaScript. One origin means both behave in production exactly as they do
behind Vite's proxy in development.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from flask import Blueprint, send_from_directory

INDEX = 'index.html'

NO_BUILD_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Resume Builder — no frontend build</title>
<style>
  body {{ font: 15px/1.6 system-ui, sans-serif; background: #0f1115; color: #e7e9ee;
         display: grid; place-items: center; min-height: 100vh; margin: 0; }}
  main {{ max-width: 44rem; padding: 2rem; }}
  code {{ background: #0b0d11; padding: 2px 6px; border-radius: 4px; }}
  a {{ color: #7aa2f7; }}
</style>
</head>
<body><main>
  <h1>The API is running. The frontend is not built.</h1>
  <p>During development, run the two side by side — Vite proxies the API back here,
     so the browser sees one origin and the session cookie behaves as it will in
     production:</p>
  <pre><code>cd frontend &amp;&amp; npm install &amp;&amp; npm run dev</code></pre>
  <p>Then open <a href="http://localhost:5173">localhost:5173</a>.</p>
  <p>For a single-origin deployment, build it once and this page goes away:</p>
  <pre><code>cd frontend &amp;&amp; npm run build</code></pre>
  <p>The API is up either way: <a href="/docs">/docs</a> · <a href="/openapi.json">/openapi.json</a></p>
</main></body>
</html>
"""


def spa_blueprint(build: Path) -> Blueprint:
    blueprint = Blueprint('spa', __name__)

    @blueprint.get('/')
    def index() -> Any:
        if not (build / INDEX).is_file():
            return NO_BUILD_PAGE

        return send_from_directory(build, INDEX)

    @blueprint.get('/assets/<path:filename>')
    def assets(filename: str) -> Any:
        # Content-hashed filenames, so they can be cached hard. A new build
        # produces new names; nothing has to be invalidated.
        response = send_from_directory(build / 'assets', filename)
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'

        return response

    return blueprint
