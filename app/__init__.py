"""Reads a job posting and builds a resume for it.

The design has a single axis: the model chooses CONTENT, the server owns FORMAT.
The AI receives the whole profile and the posting and returns an object saying
what goes in, in what order and in what words; the ``.tex`` always comes out of
the same template, compiled here. Two guarantees follow, and they hold up
everything else: the PDF cannot break on malformed LaTeX, and the resume cannot
invent experience -- the second one being checked, not merely requested.

The layers, outermost to innermost:

    presentation/   HTTP and MCP. Parses, delegates, serialises.
    application/    Use cases and the composition root. Knows the order of steps.
    domain/         Entities, ports and pure rules. Imports nothing of the above.
    infrastructure/ Adapters: httpx, SQLite, Jinja, pdflatex, threads.

Dependencies point inward. ``domain`` defines the interfaces and everyone else
implements or consumes them, which is why the same use case runs behind the web
page, the MCP server and the evaluation suite.
"""

from __future__ import annotations

from datetime import timedelta

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from .application.container import STATIC_FOLDER, TEMPLATE_FOLDER, Services, build_services
from .config import Settings
from .infrastructure.telemetry.logs import install_log_format, install_request_logging
from .infrastructure.telemetry.metrics import install_metrics
from .infrastructure.telemetry.tracing import install_tracing
from .presentation.http.errors import install_error_handlers
from .presentation.http.hardening import install_hardening
from .presentation.http.security import current_owner, install_session
from .presentation.http.throttling import install_throttling

__all__ = ['Services', 'build_services', 'create_app']

API_TITLE = 'Appli'
API_VERSION = '1.0.0'
API_DESCRIPTION = """
Reads a job posting and builds a resume for it.

The model chooses the content and the server owns the format: the AI returns an
object saying what goes in and in what words, and the PDF always comes out of
the same LaTeX template. Nothing outside the profile can appear in a resume, and
every generation is checked against it -- `content.findings` is what that check
returned, and an empty list is the good case.
"""


def create_app(settings: Settings | None = None) -> Flask:
    """Build the web application around a set of wired services."""
    app = Flask(
        __name__,
        template_folder=str(TEMPLATE_FOLDER),
        static_folder=str(STATIC_FOLDER),
    )

    # Behind Caddy in production, and behind nothing on a laptop. Without this,
    # a request that arrived over TLS looks like plain HTTP to Flask -- the
    # scheme in a log line is wrong, `request.is_secure` is false, and anything
    # built with `_external=True` hands out an `http://` URL for an `https://`
    # site. One proxy, so one hop is trusted: counting more would let a client
    # forge the headers by sending them itself.
    # mypy calls this a method assignment; it is the documented way to wrap a
    # Flask application in WSGI middleware.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]

    # Tracing goes first, and the order is not cosmetic. The psycopg
    # instrumentation patches the connection class, so a connection built before
    # it runs is a connection that never reports a span -- and the pool opens
    # its first one inside `build_services`. Installed afterwards, the traces
    # came out with the model call and the HTTP round trips in them and not one
    # database query, which is exactly the half you want when a request is slow
    # for a reason that is not the model.
    settings = settings or Settings()

    # First of everything, so a failure while the services are being wired is
    # logged in the same shape as every line after it -- and so the boot lines
    # about which rate limiter and which providers this deployment ended up with
    # are queryable rather than only readable.
    install_log_format(
        settings.log_level,
        as_json=settings.log_format.lower() == 'json',
        path=settings.log_file,
    )

    install_tracing(settings)

    services = build_services(settings)
    app.extensions['resume_services'] = services

    # The Flask half separately, before the routes are registered, so its spans
    # are named after the endpoint rather than after the raw path.
    install_tracing(services.settings, app)

    if services.settings.metrics_enabled:
        install_metrics(app)

    _configure_session(app, services.settings)
    install_hardening(app, services.settings)
    # After the hardening, so the token cookie is written by the same response
    # pass that writes the CSRF one and the security headers.
    install_session(app, services.settings)
    # After the session, because the policy counts a signed-in caller against
    # their account and that identity is what `install_session` resolves. Before
    # the routes, which is only where blueprints are registered -- a
    # `before_request` on the app runs ahead of every one of them regardless.
    install_throttling(app)
    # Last of the request hooks, so its `after_request` runs first on the way
    # out: Flask calls them in reverse, and the access line should be written
    # with the status every other hook has already had its say about.
    install_request_logging(app, current_owner)
    install_error_handlers(app)

    from .presentation.http.auth_routes import blueprint as auth_blueprint
    from .presentation.http.openapi import docs_blueprint
    from .presentation.http.routes import blueprint as resume_blueprint
    from .presentation.http.spa import spa_blueprint

    app.register_blueprint(auth_blueprint)
    app.register_blueprint(resume_blueprint)

    # Appmax calls two of this server's routes and nobody else does. They are
    # published as soon as anything about Appmax is configured -- see
    # ``appmax_configured``: they have to answer before the app exists in the
    # panel, since pasting their URLs into that form is what creates it. A
    # deployment with no Appmax settings at all publishes neither.
    if services.settings.appmax_configured:
        from .presentation.http.appmax_routes import blueprint as appmax_blueprint

        app.register_blueprint(appmax_blueprint)

    # Mercado Pago calls one route. Published only when a webhook secret
    # exists, because without one the handler rejects every notification --
    # publishing it anyway would be an endpoint whose entire behaviour is 401.
    if services.settings.mercadopago_webhook_secret:
        from .presentation.http.mercadopago_routes import blueprint as mercadopago_blueprint

        app.register_blueprint(mercadopago_blueprint)

    app.register_blueprint(spa_blueprint(services.settings.frontend))
    app.register_blueprint(docs_blueprint(
        title=API_TITLE, version=API_VERSION, description=API_DESCRIPTION
    ))

    return app


#: The largest request body this application will read. See the note in
#: ``_configure_session``, which is where it is applied.
MAX_BODY_BYTES = 1024 * 1024


def _configure_session(app: Flask, settings: Settings) -> None:
    """Cookie settings for the signed session.

    ``SameSite=Lax`` rather than ``Strict``: the sign-in comes back through a
    cross-site redirect from the provider, and Strict would drop the cookie at
    exactly that moment. Lax still refuses the cookie on cross-site POSTs, which
    is the shape CSRF needs.

    ``Secure`` is configuration rather than a constant because this is expected
    to run on ``http://localhost`` during development, where a Secure cookie is
    never sent and sign-in would appear to succeed and then not stick.
    """
    app.secret_key = settings.secret_key
    app.config.update(
        # A ceiling on the request body, enforced before anything reads it.
        # Pydantic already caps the fields it validates -- a job posting at
        # 12000 characters, notes at 2000 -- but it only gets to say so after
        # Flask has buffered and JSON-parsed whatever arrived, so a 500 MB body
        # was 500 MB of work for a 422. A megabyte is far more than the largest
        # legitimate request here, which is a whole profile section in two
        # languages.
        MAX_CONTENT_LENGTH=MAX_BODY_BYTES,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=settings.cookie_secure,
        # The signed cookie carries its own age and Flask refuses one older
        # than this, so it is an absolute ceiling enforced by the server rather
        # than an expiry the client could choose to ignore. Days rather than
        # months because there is no server-side revocation here: a stolen
        # cookie stays good until it expires, and this is the only thing that
        # bounds that window.
        PERMANENT_SESSION_LIFETIME=timedelta(days=settings.session_days),
    )
