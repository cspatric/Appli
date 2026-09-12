"""Settings, read from the environment in one place.

No other module touches ``os.environ``: whoever needs a value asks ``Settings``
for it. That keeps every default visible in a single file and lets a test swap
one knob without mutating the process environment.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

# Loaded here, at import, and nowhere else. It used to happen inside
# ``build_services``, which was too late for anyone who built their own
# ``Settings`` first -- ``create_app(Settings())`` read an environment the .env
# had not touched yet and reported every model as "not configured". Settings are
# read at construction, so the file has to be in the environment before any
# instance exists, and the only moment that is guaranteed is import time.
load_dotenv(ROOT / '.env')

LANGUAGES = ('pt', 'en', 'es')

#: Issuers and button labels for providers whose OIDC discovery URL is common
#: knowledge. Anything not listed here still works -- it just has to bring its own
#: ``OIDC_<NAME>_ISSUER``, which is what keeps this dictionary from becoming a
#: registry nobody updates.
KNOWN_ISSUERS = {
    'google': ('https://accounts.google.com', 'Google'),
    'microsoft': ('https://login.microsoftonline.com/common/v2.0', 'Microsoft'),
}

#: Section headings, so the PDF comes out in the requested language.
SECTION_LABELS = {
    'pt': {
        # Two labels the newer layouts need: one puts the summary under a
        # heading of its own, and one gives the contact column a title.
        'summary': 'Perfil profissional',
        'contact': 'Contato',
        'skills': 'Competências técnicas',
        'experience': 'Experiência',
        'projects': 'Projetos',
        'education': 'Formação',
        'certificates': 'Certificações e cursos',
        'languages': 'Idiomas',
        'view': 'Ver projeto',
    },
    'en': {
        'summary': 'Professional profile',
        'contact': 'Contact',
        'skills': 'Technical Skills',
        'experience': 'Experience',
        'projects': 'Projects',
        'education': 'Education',
        'certificates': 'Certifications and courses',
        'languages': 'Languages',
        'view': 'View project',
    },
    'es': {
        'summary': 'Perfil profesional',
        'contact': 'Contacto',
        'skills': 'Competencias técnicas',
        'experience': 'Experiencia',
        'projects': 'Proyectos',
        'education': 'Formación',
        'certificates': 'Certificaciones y cursos',
        'languages': 'Idiomas',
        'view': 'Ver proyecto',
    },
}


def _text(key: str, default: str = '') -> str:
    return (os.environ.get(key) or default).strip()


def _integer(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key) or default)
    except ValueError:
        return default


def _flag(key: str, default: bool) -> bool:
    raw = (os.environ.get(key) or '').strip().lower()

    if raw == '':
        return default

    return raw in ('1', 'true', 'yes', 'on')


def _appmax_host(service: str) -> str:
    """Sandbox and production differ by hostname and by nothing else.

    Derived from ``APPMAX_ENVIRONMENT`` rather than configured twice, because a
    deployment pointing its auth at production and its API at sandbox fails with
    a 401 that blames the credentials.
    """
    production = _text('APPMAX_ENVIRONMENT', 'sandbox').lower() == 'production'

    return f'https://{service}.' + ('appmax.com.br' if production else 'sandboxappmax.com.br')


@dataclass(frozen=True)
class Settings:
    """Everything the application reads from its environment."""

    #: Where the real resume material lives.
    profile: Path = field(
        default_factory=lambda: Path(_text('PROFILE', str(ROOT / 'resources' / 'profile.yaml')))
    )

    #: Postgres. Everything the application stores is in one database: the
    #: profile, the generated resumes, the credit ledger, purchases and
    #: unfinished sign-ins.
    #:
    #: A URL rather than a file path, and that is the whole shape of the move
    #: off SQLite: the database is a service this process connects to, not a
    #: file it owns. Two processes write here -- the API charges a credit while
    #: a worker writes the generated content -- which is the case SQLite
    #: serialises at the file and Postgres serialises at the row.
    database_url: str = field(
        default_factory=lambda: _text(
            'DATABASE_URL', 'postgresql://resume:resume@localhost:5432/resume'
        )
    )

    #: Each generation compiles in its own folder here, and is swept after a day.
    output: Path = field(
        default_factory=lambda: Path(_text('OUTPUT', str(ROOT / 'data' / 'compilations')))
    )

    #: The order providers are tried in. An unknown name is ignored.
    chain: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            name
            for name in (part.strip() for part in _text('LLM_CHAIN', 'claude,nova,gemini').split(','))
            if name
        )
    )

    #: Per-call ceiling. It exists so a stalled model cannot hold a thread forever.
    timeout: int = field(default_factory=lambda: _integer('LLM_TIMEOUT', 240))

    max_tokens: int = field(default_factory=lambda: _integer('LLM_MAX_TOKENS', 8192))

    #: Bedrock API key (bearer), not SigV4 credentials.
    bedrock_api_key: str = field(default_factory=lambda: _text('BEDROCK_API_KEY'))

    bedrock_region: str = field(default_factory=lambda: _text('BEDROCK_REGION', 'us-east-1'))

    #: Inference profile ids, region prefix included. The base model id is not
    #: callable for these families: using ``anthropic.claude-haiku-4-5`` instead
    #: of ``us.anthropic.claude-haiku-4-5`` answers "not available for this
    #: account", which looks like a permission problem and is not one.
    #: The model that writes the resume.
    #:
    #: Sonnet 5 rather than Haiku 4.5, and the reason is a bug report: a profile
    #: naming Terraform among the fifty-odd technologies of one project came
    #: back with "lacks explicit work with Terraform" in its gaps. The word was
    #: in the prompt. Finding one item in a long list while also weighing a
    #: whole posting against a whole profile is the kind of work a bigger model
    #: is reliably better at, and this is the one call where it matters -- it
    #: runs once per generation, on a credit somebody paid for.
    #:
    #: Twice the price per token on the call that already costs the most. The
    #: cheap questions do not follow it -- see `bedrock_claude_gate_model`.
    #:
    #: **The full id, with the version and the date.** This default read
    #: `us.anthropic.claude-sonnet-5` for a while, which the Bedrock account
    #: cannot call: every generation answered 403, fell through the chain to
    #: Nova Lite, and produced resumes written by the cheapest model available
    #: while the service looked healthy. A wrong id here does not fail loudly on
    #: its own -- the chain is built to survive a provider going down -- so the
    #: value has to be one that has been called, and the chain now logs a 403 as
    #: the configuration error it is rather than as an outage.
    bedrock_claude_model: str = field(
        default_factory=lambda: _text('BEDROCK_CLAUDE_MODEL', 'us.anthropic.claude-sonnet-4-5-20250929-v1:0')
    )

    #: The same provider, for the questions that are not the resume.
    #:
    #: Its own setting because one name used to serve both chains, so making the
    #: generation smarter would have quietly bought the better model for "is
    #: this page a job advert" as well -- a yes/no that runs on every keystroke
    #: of a pasted link, where Claude is only the last fallback anyway.
    bedrock_claude_gate_model: str = field(
        default_factory=lambda: _text(
            'BEDROCK_CLAUDE_GATE_MODEL', 'us.anthropic.claude-haiku-4-5-20251001-v1:0'
        )
    )

    bedrock_nova_model: str = field(
        default_factory=lambda: _text('BEDROCK_NOVA_MODEL', 'us.amazon.nova-lite-v1:0')
    )

    gemini_api_key: str = field(default_factory=lambda: _text('GEMINI_API_KEY'))

    gemini_model: str = field(default_factory=lambda: _text('GEMINI_MODEL', 'gemini-flash-lite-latest'))

    gemini_api_version: str = field(default_factory=lambda: _text('GEMINI_API_VERSION', 'v1beta'))

    #: Generate on a background thread (the page polls for state) or inside the
    #: request? Background by default: the model takes 15 to 90 seconds and the
    #: compilation adds to that, which blows past the 120s most HTTP paths
    #: allow. Synchronous mode is for debugging -- the error lands in the
    #: response instead of only in the record.
    background: bool = field(default_factory=lambda: _flag('RESUME_BACKGROUND', True))

    #: Which queue runs the work: ``thread`` or ``celery``.
    #:
    #: Threads are the default because a laptop should not need a broker to
    #: generate a resume. ``celery`` is what a deployment wants: the work
    #: survives a restart, retries a bad minute, and can be looked at.
    queue_backend: str = field(default_factory=lambda: _text('QUEUE_BACKEND', 'thread').lower())

    broker_url: str = field(
        default_factory=lambda: _text('BROKER_URL', 'amqp://guest:guest@localhost:5672//')
    )

    #: Results live in Redis: small, short-lived, and read far more often than
    #: written. The broker is RabbitMQ, which is a different job.
    result_backend: str = field(
        default_factory=lambda: _text('RESULT_BACKEND', 'redis://localhost:6379/0')
    )

    #: A generation is 15-90s of model plus half a second of LaTeX. The soft
    #: limit raises an exception the task can record; the hard one kills it.
    task_soft_limit: int = field(default_factory=lambda: _integer('TASK_SOFT_LIMIT', 300))

    task_hard_limit: int = field(default_factory=lambda: _integer('TASK_HARD_LIMIT', 360))

    #: How many times a transient failure is worth retrying before the message
    #: goes to the dead letter queue.
    task_max_retries: int = field(default_factory=lambda: _integer('TASK_MAX_RETRIES', 3))

    result_expiry: int = field(default_factory=lambda: _integer('RESULT_EXPIRY', 3600))

    #: How many generations may run at once. Each one costs a model call and a
    #: compilation, so the queue is deliberately narrow.
    workers: int = field(default_factory=lambda: _integer('RESUME_WORKERS', 2))

    #: Per-IP hourly ceiling: a generation spends real money.
    hourly_limit: int = field(default_factory=lambda: _integer('RESUME_HOURLY_LIMIT', 20))

    #: How much this server writes down, and in what shape.
    #:
    #: JSON by default because the logs are read by a machine before they are
    #: read by a person: Loki indexes them and Grafana queries them, and a
    #: sentence cannot be queried. `LOG_FORMAT=text` gives the human line back
    #: for a terminal, which is the only place it is the better one.
    log_level: str = field(default_factory=lambda: _text('LOG_LEVEL', 'INFO'))
    log_format: str = field(default_factory=lambda: _text('LOG_FORMAT', 'json'))

    #: A second copy of the logs, on disk, for a shipper to tail.
    #:
    #: Empty in a container, where stdout is already collected. Set on a laptop,
    #: where `flask run` writes to a terminal nothing is reading -- pointing it
    #: at `deploy/observability/logs/dev.log` is what puts the development
    #: server's own logs into the same Grafana as everything else.
    log_file: str = field(default_factory=lambda: _text('LOG_FILE'))

    #: Where the rate limiter keeps its counts.
    #:
    #: Defaults to the Celery result backend, which is a Redis this deployment
    #: already runs -- one fewer thing to configure, and the counts land in the
    #: same place the workers already talk to. Set it empty to count in process
    #: memory instead, which multiplies every ceiling by the number of workers
    #: and is only honest on a laptop.
    rate_limit_url: str = field(
        default_factory=lambda: _text(
            'RATE_LIMIT_URL', _text('RESULT_BACKEND', 'redis://localhost:6379/0')
        )
    )

    #: Past this, a record still marked ``running`` is orphaned: whatever was
    #: generating it died with its process and nobody will write the outcome.
    running_timeout: int = field(default_factory=lambda: _integer('RESUME_RUNNING_TIMEOUT', 660))

    #: Signs the session cookie. Generated per process when unset, which is fine
    #: for a single dev server and wrong for anything else: with two workers, or
    #: after a restart, a cookie signed by one key is not readable by the next
    #: and everyone is silently logged out.
    secret_key: str = field(default_factory=lambda: _text('SECRET_KEY') or secrets.token_urlsafe(32))

    #: Where the provider sends the browser back. The callback path is appended,
    #: so this is the public origin of the application.
    oidc_redirect_base: str = field(
        default_factory=lambda: _text('OIDC_REDIRECT_BASE', 'http://localhost:5000').rstrip('/')
    )

    #: Which providers to offer. A name here reads its own
    #: ``OIDC_<NAME>_CLIENT_ID`` / ``_CLIENT_SECRET`` / ``_ISSUER`` / ``_LABEL``.
    oidc_provider_names: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            name.lower()
            for name in (part.strip() for part in _text('OIDC_PROVIDERS', 'google').split(','))
            if name
        )
    )

    #: Who may sign in. Empty means anybody with a verified address at a
    #: configured provider -- which is the right default for a tool on a laptop
    #: and the wrong one for a tool on the internet.
    allowed_emails: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            address.lower()
            for address in (part.strip() for part in _text('OIDC_ALLOWED_EMAILS').split(','))
            if address
        )
    )

    #: The built React application. Absent during development, when Vite serves
    #: it on its own port and proxies the API back here.
    frontend: Path = field(default_factory=lambda: Path(_text('FRONTEND', str(ROOT / 'frontend' / 'dist'))))

    #: How long a session cookie stays valid, in days. There is no server-side
    #: revocation, so this is what bounds a stolen cookie's usefulness.
    session_days: int = field(default_factory=lambda: _integer('SESSION_DAYS', 7))

    #: Sign-in attempts per IP per hour. Each one writes a row and, on the
    #: callback, makes this server talk to the provider.
    login_attempts_per_hour: int = field(default_factory=lambda: _integer('OIDC_LOGIN_LIMIT', 30))

    #: Whether generations cost credits. Unset means "follow sign-in": there is
    #: no customer to meter until somebody has an account. Set it explicitly to
    #: try the metering on a laptop, or to run an open instance that still counts.
    credits_enabled: bool | None = field(
        default_factory=lambda: None if not _text('CREDITS_ENABLED') else _flag('CREDITS_ENABLED', False)
    )

    # --- Observability ---
    #
    # All optional, and off by default. Nothing here buffers, connects or
    # retries unless an endpoint is configured: an application that traces into
    # nowhere spends its own memory doing it.

    #: The OTLP/HTTP collector. `docker compose up -d tempo grafana` publishes
    #: this. Empty means no tracer provider is installed at all, and every span
    #: in the codebase becomes the API's no-op.
    otlp_endpoint: str = field(default_factory=lambda: _text('OTEL_EXPORTER_OTLP_ENDPOINT'))

    #: What this process is called in a trace.
    otlp_service_name: str = field(default_factory=lambda: _text('OTEL_SERVICE_NAME', 'appli'))

    #: `api` or `worker`. They run the same code and the same graph, so a trace
    #: that cannot tell them apart cannot answer "is the queue the slow part".
    role: str = field(default_factory=lambda: _text('SERVICE_ROLE', 'api'))

    #: Reported as `service.version` on every span.
    version: str = field(default_factory=lambda: _text('SERVICE_VERSION', '1.0.0'))

    #: Whether `/metrics` is published. On by default: it costs a counter
    #: increment per request and it is the difference between knowing the
    #: request rate and guessing at it.
    metrics_enabled: bool = field(default_factory=lambda: _flag('METRICS_ENABLED', True))

    #: Whether the application brings the schema up to date when it starts.
    #:
    #: On by default, and that default is for the laptop and the compose stack:
    #: the alternative is an application that answers 500 to everything until
    #: somebody remembers a command. It is safe with several workers because the
    #: upgrade takes an advisory lock -- see `persistence/migrate.py`.
    #:
    #: Turn it off where migrating is its own deploy stage. The application then
    #: refuses to start against a database that is behind, which is a better
    #: failure than one query at a time.
    migrate_on_boot: bool = field(default_factory=lambda: _flag('MIGRATE_ON_BOOT', True))

    # --- Opening the link ---
    #
    # All optional. Without a browser the page hides the field and asks for the
    # pasted text, which is what it did before any of this existed.

    #: Whether this instance will open a URL a user submitted at all.
    #:
    #: On by default *only if* Playwright is importable, which is the honest
    #: default: the dependency is optional, and a flag defaulted to on would
    #: make every deployment without it fail on the first link instead of
    #: telling somebody up front. Set it to `false` to refuse on principle even
    #: where the browser exists -- see `infrastructure/scraping/addresses.py`
    #: for why an instance might want to.
    scrape_enabled: bool = field(default_factory=lambda: _flag('SCRAPE_ENABLED', True))

    #: How long one page gets, in milliseconds. This blocks a request worker for
    #: its duration, so it is short: a job board that has not rendered its
    #: advert in twenty seconds is one to paste from.
    scrape_timeout_ms: int = field(default_factory=lambda: _integer('SCRAPE_TIMEOUT_MS', 20000))

    #: How much of a page is kept. The classifier reads less than this again;
    #: the cap is here so a hostile page cannot hand back a hundred megabytes.
    scrape_max_characters: int = field(
        default_factory=lambda: _integer('SCRAPE_MAX_CHARACTERS', 20000)
    )

    #: How many pages may be open at the same moment, per process.
    #:
    #: A browser is started per fetch, and a Chromium is a few hundred megabytes
    #: of resident memory. Nothing used to bound how many ran at once: the API
    #: serves requests on threads, so a burst of people pasting links was a burst
    #: of browsers, and the ceiling was whatever the container had before the
    #: kernel picked a process to kill.
    #:
    #: Four, against eight request threads: half the server can be opening pages
    #: and the other half is still answering the polling of everybody waiting on
    #: a generation. Past this a fetch waits for a slot rather than being
    #: refused, because waiting twenty seconds for a link is a normal experience
    #: and being told to paste the text is not.
    scrape_concurrency: int = field(default_factory=lambda: _integer('SCRAPE_CONCURRENCY', 4))

    #: A Playwright channel (`chrome`, `msedge`) instead of its bundled build.
    #: Useful where the image already has a browser and downloading a second one
    #: is 400 MB of nothing.
    scrape_browser_channel: str = field(default_factory=lambda: _text('SCRAPE_BROWSER_CHANNEL'))

    #: An explicit browser binary, for the same reason, when it is not a channel
    #: Playwright knows by name.
    scrape_browser_path: str = field(default_factory=lambda: _text('SCRAPE_BROWSER_PATH'))

    # --- Retrieval ---
    #
    # Nothing here is required. Without a Pinecone key the whole profile goes
    # into the prompt, which is what happened before retrieval existed: the
    # application gets slower and more expensive per generation, not broken.

    #: Pinecone. The free tier needs no card and covers this by orders of
    #: magnitude -- 2 GB against roughly 400 KB of profile.
    pinecone_api_key: str = field(default_factory=lambda: _text('PINECONE_API_KEY'))

    #: The index name, or the literal ``memory`` to keep the vectors in this
    #: process. ``memory`` is what lets the feature be seen working before
    #: anybody has an account, and it is what the suite uses.
    pinecone_index: str = field(default_factory=lambda: _text('PINECONE_INDEX', 'appli-profile'))

    #: Where a serverless index is created, on first use.
    pinecone_cloud: str = field(default_factory=lambda: _text('PINECONE_CLOUD', 'aws'))

    pinecone_region: str = field(default_factory=lambda: _text('PINECONE_REGION', 'us-east-1'))

    #: How many chunks a posting retrieves. Generous: this decides what the model
    #: gets to choose from, not what goes in the resume.
    retrieval_top_k: int = field(default_factory=lambda: _integer('RETRIEVAL_TOP_K', 16))

    #: Set behind HTTPS. A session cookie without it travels in clear text.
    cookie_secure: bool = field(default_factory=lambda: _flag('COOKIE_SECURE', False))

    # --- The account this instance starts with ---
    #
    # Signing in is no longer optional: a password account needs nothing
    # configured, so every route that owns data is closed. Which leaves a
    # chicken and egg on a fresh database -- closed to everybody, with no way to
    # register that is not itself behind the door. This is the way in.
    #
    # The id is fixed to ``local``, which is the owner key everything written
    # before accounts existed is already filed under. So the seeded account
    # inherits that data instead of a migration re-keying it.

    default_account_email: str = field(
        default_factory=lambda: _text('DEFAULT_ACCOUNT_EMAIL', 'voce@localhost')
    )

    default_account_name: str = field(default_factory=lambda: _text('DEFAULT_ACCOUNT_NAME'))

    #: Empty means no account is seeded at all. That is the right default for a
    #: deployment -- a known password on a public host is a door, not a
    #: convenience -- and ``.env.example`` says so.
    default_account_password: str = field(
        default_factory=lambda: _text('DEFAULT_ACCOUNT_PASSWORD')
    )

    #: How long an unfinished sign-in stays usable. Long enough to sign in on a
    #: slow connection, short enough that an abandoned attempt is not still live
    #: when someone finds the link in a history file.
    login_attempt_ttl: int = field(default_factory=lambda: _integer('OIDC_LOGIN_TTL', 600))

    # --- Appmax (payments) ---
    #
    # Two pairs of credentials, with the same shape and different powers. The
    # app pair authorizes the installation flow and nothing else -- a token
    # minted with it answers 401 on ``/v1/customers``. The merchant pair, handed
    # back at the end of an installation, is the one that can charge money.
    # Confusing the two is the most common way this integration fails, which is
    # why they are separate settings rather than one pair used for everything.

    #: ``sandbox`` (default) or ``production``. Selects the hostnames below.
    appmax_environment: str = field(
        default_factory=lambda: _text('APPMAX_ENVIRONMENT', 'sandbox').lower()
    )

    #: Where tokens are minted. Not the API host: posting ``/oauth2/token`` to
    #: ``api.`` answers 403, which reads like a credential problem and is not one.
    appmax_auth_base: str = field(
        default_factory=lambda: (_text('APPMAX_AUTH_BASE') or _appmax_host('auth')).rstrip('/')
    )

    appmax_api_base: str = field(
        default_factory=lambda: (_text('APPMAX_API_BASE') or _appmax_host('api')).rstrip('/')
    )

    #: App UUID from the developer panel -- not the numerical id, which answers
    #: 422 on ``/app/authorize``.
    appmax_app_id: str = field(default_factory=lambda: _text('APPMAX_APP_ID'))

    appmax_app_client_id: str = field(default_factory=lambda: _text('APPMAX_APP_CLIENT_ID'))

    appmax_app_client_secret: str = field(default_factory=lambda: _text('APPMAX_APP_CLIENT_SECRET'))

    #: The merchant pair: one store's installation of this app.
    appmax_client_id: str = field(default_factory=lambda: _text('APPMAX_CLIENT_ID'))

    appmax_client_secret: str = field(default_factory=lambda: _text('APPMAX_CLIENT_SECRET'))

    #: This application's own name for the store, sent when the installation
    #: starts and echoed back on every webhook. It is what lets the webhook
    #: route refuse a payload addressed to somebody else's integration.
    appmax_external_key: str = field(default_factory=lambda: _text('APPMAX_EXTERNAL_KEY'))

    #: A payment call is a person waiting at a checkout, not a model thinking.
    appmax_timeout: int = field(default_factory=lambda: _integer('APPMAX_TIMEOUT', 30))

    #: Where the installation's ``external_id`` is kept. Appmax hands it to the
    #: checkout script later as a header, so the value this server invents
    #: during the health check has to survive a restart.
    appmax_installation: Path = field(
        default_factory=lambda: Path(
            _text('APPMAX_INSTALLATION', str(ROOT / 'data' / 'appmax-installation.json'))
        )
    )

    # --- Mercado Pago ---------------------------------------------------------
    #
    # The transparent checkout: Pix and cards charged from this server, with the
    # card tokenised in the browser by Mercado Pago's own script. Two keys, both
    # copied out of the same panel page, and the pairing is the thing to get
    # right -- a test public key with a production access token tokenises fine
    # and fails at the charge with a message about the token, which sends
    # whoever reads it looking in the wrong place.

    #: Publishable, and served to the browser. Starts ``TEST-`` on the test
    #: pair and ``APP_USR-`` on the production one.
    mercadopago_public_key: str = field(
        default_factory=lambda: _text('MERCADOPAGO_PUBLIC_KEY')
    )

    #: Secret. Charges money, and never leaves this process.
    mercadopago_access_token: str = field(
        default_factory=lambda: _text('MERCADOPAGO_ACCESS_TOKEN')
    )

    #: Signs the webhooks. Mercado Pago generates it when the notification URL
    #: is saved in the panel, and it is shown once. Empty means every webhook is
    #: rejected as unsigned -- see ``mercadopago_routes.py`` for why that is the
    #: safe direction to fail in when the poll is a second way in.
    mercadopago_webhook_secret: str = field(
        default_factory=lambda: _text('MERCADOPAGO_WEBHOOK_SECRET')
    )

    #: Told to Mercado Pago on every charge, so a payment notifies this
    #: deployment and not whichever one was configured in the panel last.
    #: Derived from ``PUBLIC_URL`` when it is not set, and empty on a laptop --
    #: an unroutable notification URL is a payment that never notifies.
    mercadopago_webhook_url: str = field(
        default_factory=lambda: _text('MERCADOPAGO_WEBHOOK_URL')
    )

    mercadopago_api_base: str = field(
        default_factory=lambda: _text(
            'MERCADOPAGO_API_BASE', 'https://api.mercadopago.com'
        ).rstrip('/')
    )

    #: A payment call is a person waiting at a checkout, not a model thinking.
    mercadopago_timeout: int = field(default_factory=lambda: _integer('MERCADOPAGO_TIMEOUT', 30))

    #: Which provider charges: ``mercadopago``, ``appmax``, ``none``, or unset
    #: for whichever one has credentials. See ``payments/factory.py``.
    payment_gateway: str = field(
        default_factory=lambda: _text('PAYMENT_GATEWAY').strip().lower()
    )

    #: A bearer token Prometheus has to present to scrape ``/metrics``.
    #:
    #: Empty means the endpoint is only served to a loopback client, which is
    #: the right default for a laptop and a compose stack where the scraper
    #: shares the network namespace. It was open to the whole internet before:
    #: no personal data in it, but request counts, error rates, model spend and
    #: the process's own internals are an operational map of the deployment, and
    #: a burst of 404s on it is the cheapest reconnaissance there is.
    metrics_token: str = field(default_factory=lambda: _text('METRICS_TOKEN'))

    # --- Email (Resend) -------------------------------------------------------
    #
    # One provider, one endpoint, no SDK: Resend's send is a single POST and
    # `httpx` is already a dependency, so an adapter here is smaller than the
    # package that would wrap it. See `infrastructure/email/resend.py`.
    #
    # Off until there is a key, and off means the reset flow tells the truth
    # instead of pretending: the endpoint answers that email is not configured
    # rather than accepting an address it can never write to.

    resend_api_key: str = field(default_factory=lambda: _text('RESEND_API_KEY'))

    #: The From: header. Resend refuses a domain it has not verified, so this
    #: has to be an address on a domain added to the account -- `onboarding@
    #: resend.dev` works for testing and only delivers to the account's own
    #: address.
    mail_from: str = field(
        default_factory=lambda: _text('MAIL_FROM', 'ProfPlan <onboarding@resend.dev>')
    )

    #: Where a person should reply, when that is not the sending address.
    mail_reply_to: str = field(default_factory=lambda: _text('MAIL_REPLY_TO'))

    #: A person waiting on a form, not a model thinking.
    mail_timeout: int = field(default_factory=lambda: _integer('MAIL_TIMEOUT', 15))

    #: How long a reset link stays usable. Long enough to walk to another device
    #: and find the message, short enough that a mailbox somebody else reads
    #: later is not a way in.
    password_reset_ttl: int = field(default_factory=lambda: _integer('PASSWORD_RESET_TTL', 3600))

    #: The origin links in email point at. Separate from `OIDC_REDIRECT_BASE`
    #: only because it can differ -- a callback URL Google compares character
    #: for character is not always the address a person types -- and it falls
    #: back to it so that a deployment that configured one has both.
    public_url: str = field(
        default_factory=lambda: (
            _text('PUBLIC_URL') or _text('OIDC_REDIRECT_BASE', 'http://localhost:5000')
        ).rstrip('/')
    )

    @property
    def email_enabled(self) -> bool:
        """Whether this deployment can send anything at all.

        A key and a From:. Without both, every path that would send says so up
        front rather than reporting success into a void.
        """
        return bool(self.resend_api_key and self.mail_from)


    def oidc_clients(self) -> dict[str, dict[str, str]]:
        """Raw credentials per provider, straight from the environment.

        Deliberately untyped data rather than provider objects: this module
        knows about the environment, and the adapter that knows about OIDC is the
        one that turns this into something with behaviour.
        """
        clients = {}

        for name in self.oidc_provider_names:
            prefix = f'OIDC_{name.upper()}'
            issuer, label = KNOWN_ISSUERS.get(name, ('', name.title()))

            clients[name] = {
                'client_id': _text(f'{prefix}_CLIENT_ID'),
                'client_secret': _text(f'{prefix}_CLIENT_SECRET'),
                'issuer': _text(f'{prefix}_ISSUER', issuer),
                'label': _text(f'{prefix}_LABEL', label),
                'redirect_uri': f'{self.oidc_redirect_base}/auth/callback/{name}',
            }

        return clients

    @property
    def authentication_enabled(self) -> bool:
        """Sign-in is off until a provider is configured.

        Off means the application behaves exactly as it did before: a tool on a
        laptop should not need an OAuth client to run. Configure one and every
        route that costs money or reveals someone's resumes closes behind it.
        """
        return any(
            client['client_id'] and client['client_secret'] and client['issuer']
            for client in self.oidc_clients().values()
        )

    @property
    def appmax_installable(self) -> bool:
        """Enough to run the installation flow: the app's own credentials."""
        return bool(self.appmax_app_id and self.appmax_app_client_id and self.appmax_app_client_secret)

    @property
    def appmax_configured(self) -> bool:
        """Is this deployment selling through Appmax at all?

        Deliberately looser than ``appmax_installable``, and the reason is an
        ordering problem: the two URLs Appmax calls have to answer *before* the
        app exists in its panel, because pasting them into the form is how the
        app gets created -- and the credentials only arrive after that. Gated on
        the app credentials, the validation URL was a 404 at exactly the moment
        somebody needed it to be a 200, and the installation aborts with a 500
        that says nothing about a path.

        ``APPMAX_EXTERNAL_KEY`` is enough, and it is a name this deployment
        chooses for itself rather than something the panel hands out. So the
        endpoints can be up before there is anything to install, and a
        deployment that sells nothing still publishes neither.
        """
        return bool(self.appmax_installable or self.appmax_external_key or self.payments_enabled)

    @property
    def payments_enabled(self) -> bool:
        """A store has installed this app and handed its credentials back.

        Off until then, the same way sign-in is off until a provider is
        configured: nothing about generating a resume should require a payment
        gateway to exist.
        """
        return bool(self.appmax_client_id and self.appmax_client_secret)

    @property
    def appmax_sandbox(self) -> bool:
        return self.appmax_environment != 'production'

    @property
    def mercadopago_configured(self) -> bool:
        """Enough to charge: the secret key. The public one only tokenises."""
        return bool(self.mercadopago_access_token)

    @property
    def mercadopago_test_mode(self) -> bool:
        """Their test credentials are marked in the key itself, not in a flag.

        Worth surfacing rather than inferring at the call site: it is the one
        thing that decides whether an approved payment moved money, and a
        deployment that has quietly stayed on the test pair looks exactly like
        one that is working.
        """
        return self.mercadopago_access_token.startswith('TEST-')

    def resolved_webhook_url(self) -> str:
        """Where Mercado Pago should post, spelled out or derived from the site.

        Derived rather than required, because there is only one sensible answer
        and asking for it twice is one more thing to get out of step with the
        route. Only ever https -- Mercado Pago will not call a plain-http
        endpoint, and a laptop with no public URL gets an empty string and no
        notifications, which is what polling is for.
        """
        if self.mercadopago_webhook_url:
            return self.mercadopago_webhook_url

        base = self.public_url.rstrip('/')

        return f'{base}/mercadopago/webhook' if base.startswith('https://') else ''

    def bedrock_models(self) -> dict[str, str]:
        return {'claude': self.bedrock_claude_model, 'nova': self.bedrock_nova_model}

    def bedrock_gate_models(self) -> dict[str, str]:
        """The same map, with Claude at the size the cheap questions want."""
        return {'claude': self.bedrock_claude_gate_model, 'nova': self.bedrock_nova_model}

    def labels(self, language: str) -> dict[str, str]:
        return SECTION_LABELS.get(language, SECTION_LABELS['en'])
