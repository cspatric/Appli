"""Serving the built React application.

Flask hands out four things here: the bundle's assets, `index.html` for the
application itself, the handful of files an installable app has to publish from
the root, and -- when there is no build on disk -- a page saying how to start the
dev server. That last one exists because the alternative is a 404 on `/` for
anyone who cloned the repository and ran the API first, which looks like a
broken application rather than a missing build step.

Serving the frontend from the same origin as the API is not just convenient: the
session cookie is `SameSite=Lax` and the CSRF token is read from a second cookie
by JavaScript. One origin means both behave in production exactly as they do
behind Vite's proxy in development.

The root-level files are separate routes rather than being swept up by the
catch-all because two of them are only correct at the root. A service worker's
scope is the directory it was served from, so `/sw.js` can control the whole
application and `/assets/sw.js` could control nothing; and the manifest's
`start_url` and `scope` are resolved against its own URL.

**The catch-all.** The application's routes are real paths -- `/generate/4`,
not `/#/generate/4` -- which means the browser asks this server for them, and
this server has to answer every one of them with the same document. That is what
the catch-all is: not a page, but the statement that paths belong to the front
end unless this server has claimed them.

Which makes the claim itself the thing to get right. A catch-all that swallowed
`/api/typo` would answer a mistyped endpoint with a page of HTML, and the caller
-- expecting JSON, getting a 200 -- would have no way to tell a wrong URL from a
wrong answer. So every prefix this server owns is named in ``RESERVED`` and
refused here, and the 404 those requests get is their own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from flask import Blueprint, abort, send_from_directory

INDEX = 'index.html'

#: The first path segment of everything this server answers itself.
#:
#: A request under one of these is not a front-end route, whatever it looks
#: like, and it has to fail as itself rather than be handed the application.
#: `assets` and `icons` are here for a different reason than the rest: they are
#: served above, and a *missing* file under them is a missing file -- answering
#: it with `index.html` would turn a broken build into a page that half works.
RESERVED = frozenset({
    'api',
    'auth',
    'appmax',
    'docs',
    'redoc',
    'openapi.json',
    'metrics',
    'assets',
    'icons',
    'sw.js',
    'manifest.webmanifest',
    'favicon.svg',
    'robots.txt',
    'sitemap.xml',
})

#: The worker decides what every later request is answered from, so a stale copy
#: is a stale application -- for as long as the cache says, with no way to
#: correct it from the server. Browsers cap this at 24 hours by themselves;
#: saying it out loud costs nothing and does not rely on that.
SW_CACHE_CONTROL = 'no-cache'

NO_BUILD_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Appli — no frontend build</title>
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

    @blueprint.get('/sw.js')
    def service_worker() -> Any:
        response = send_from_directory(build, 'sw.js')
        response.headers['Cache-Control'] = SW_CACHE_CONTROL

        return response

    @blueprint.get('/icons/<path:filename>')
    def icons(filename: str) -> Any:
        # Not content-hashed -- the manifest names them literally -- so a week,
        # which is long enough to be free on a repeat visit and short enough
        # that a changed icon arrives without anybody being told to clear a
        # cache.
        response = send_from_directory(build / 'icons', filename)
        response.headers['Cache-Control'] = 'public, max-age=604800'

        return response

    @blueprint.get('/manifest.webmanifest')
    def manifest() -> Any:
        # `start_url` and `scope` inside it are resolved against its own URL, so
        # this is the only place it is correct from.
        return send_from_directory(build, 'manifest.webmanifest')

    @blueprint.get('/favicon.svg')
    def favicon() -> Any:
        return send_from_directory(build, 'favicon.svg')

    @blueprint.get('/robots.txt')
    def robots() -> Any:
        """What a crawler is allowed to ask for.

        A root route rather than a static file swept up by the catch-all, and
        the difference matters: without it, `/robots.txt` matches
        `/<path:unknown>` and a crawler asking what it may index is handed the
        application's index page. Which parses as no rules at all.
        """
        return send_from_directory(build, 'robots.txt', mimetype='text/plain')

    @blueprint.get('/sitemap.xml')
    def sitemap() -> Any:
        """The one URL worth indexing. See the file for why it is one."""
        return send_from_directory(build, 'sitemap.xml', mimetype='application/xml')

    @blueprint.get('/<path:unknown>')
    def application(unknown: str) -> Any:
        """Every other path: the application, which will route it itself.

        Registered last and matched last -- Werkzeug prefers a literal rule to
        one with a converter in it, so every route above still wins its own
        path, and this only sees what nothing else claimed.
        """
        if unknown.split('/', 1)[0] in RESERVED:
            abort(404)

        if not (build / INDEX).is_file():
            return NO_BUILD_PAGE

        return send_from_directory(build, INDEX)

    return blueprint
