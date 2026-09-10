# The API and the worker: one image, two roles, same code.
#
# The frontend is not in here. It is its own repository and its own image now,
# and the edge decides which of the two answers a request -- see the Caddyfile.
# This image used to build the React app in a first stage, which meant a backend
# deploy waited on npm and a frontend fix rebuilt Python.

# The worker is the process that compiles, so LaTeX is installed here rather than
# in a separate image -- and since both roles share it, an API asked to recompile
# an aged-off PDF can still do it.
#
# tectonic would be the lighter choice (a single binary that fetches what it
# needs), but it is not in Debian's archive; the texlive packages below are what
# the templates actually use, and nothing more.
#
# `lmodern` is its own package and easy to miss: it is the one font the
# templates ask for by name, it is not pulled in by texlive-fonts-recommended,
# and without it *every* compilation fails with "File `lmodern.sty' not found"
# -- a worker that starts, accepts work, charges a credit and produces no PDF.
# `docker compose --profile tools run --rm tests` is what caught it; on a host
# with a full TeX Live installed, nothing does.
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        texlive-latex-recommended \
        texlive-latex-extra \
        texlive-fonts-recommended \
        lmodern \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first, so a code change does not reinstall the world.
COPY pyproject.toml ./
# Every package `pyproject.toml` declares, before the install: an editable
# install reads that list and fails on a directory that is not there yet.
COPY app ./app
COPY entrypoints ./entrypoints
COPY evaluation ./evaluation
# Every extra the deployed process actually uses. `rag` and
# `observability` are optional in the sense that the application runs
# without them -- and this image is the deployment, where retrieval and
# traces are both wanted.
RUN pip install --no-cache-dir -e ".[queue,mcp,scrape,rag,observability]"

# Chromium, and the system libraries it links against. `--with-deps` is what
# installs the second half; without it the browser is present and refuses to
# start, which looks like a bug in the fetcher rather than a missing package.
#
# Installed as root and into a shared path, because the browser is downloaded
# here and run by the unprivileged user below. This is the expensive layer in
# the image -- drop `scrape` from the install above and delete this line for a
# deployment that would rather ask people to paste the text.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN playwright install --with-deps --only-shell chromium \
    && chmod -R a+rX /opt/playwright

# The revisions, and the ini that points at them. Without these the container
# starts against a database it cannot create.
COPY alembic.ini ./
COPY migrations ./migrations

COPY resources ./resources

# Nothing here runs as root: a process that compiles attacker-influenced
# documents is exactly the one that should not be able to write to /app.
RUN useradd --create-home --uid 1000 resume \
    && mkdir -p /data \
    && chown -R resume:resume /data /app
USER resume

# Only the compiled PDFs live on the volume now. The records are in Postgres,
# and DATABASE_URL comes from the compose file rather than being baked in: an
# image with a database address in it is an image that only runs in one place.
ENV OUTPUT=/data/compilations

EXPOSE 5000

# Two workers, so the counters have to be pooled somewhere both can write.
# Without this a scrape reaches one worker and reports half the traffic -- a
# different half every fifteen seconds, which on a dashboard looks like a
# service dropping requests rather than a metric being read wrong. The directory
# is cleared at start because `prometheus_client` leaves a file per process id
# and a restart would otherwise resurrect the counters of workers that are gone.
ENV PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus

# The directory the variable above names has to exist before the first metric
# is constructed, and creating it in the `CMD` -- as this did -- covers exactly
# the one service that does not override `command`. The other two are the
# Celery workers, and both crash-looped on `FileNotFoundError` at import,
# before reaching a task.
#
# An entrypoint runs whatever the command is, which is what makes it the right
# place for a decision that is not the API's alone. It has to be declared here
# rather than in the `app` stage below: an `ENTRYPOINT` in a stage that
# inherited its `CMD` resets that `CMD` to empty, and the API answered by
# starting nothing and exiting 0.
COPY --chmod=755 deploy/app-entrypoint.sh /usr/local/bin/app-entrypoint.sh
ENTRYPOINT ["/usr/local/bin/app-entrypoint.sh"]

# Threads, and the reason is the shape of what this server does rather than a
# preference between worker classes.
#
# gunicorn's default `sync` worker serves one request at a time, so `--workers 2`
# with no `--threads` meant the whole API answered exactly two callers at once.
# That is not a theoretical ceiling here: every client watching a generation
# polls `/state` every two and a half seconds, and two of the routes -- reading a
# posting, and importing one -- do a model call, or a Chromium launch and a model
# call, inside the request. Two people pasting a link at the same time held both
# workers for as long as it took, and everybody else's polling waited behind
# them, which looks from the outside like the generations themselves stalling.
#
# Eight threads per worker rather than more: the connection pool is ten per
# process (`POOL_MAXIMUM`), and threads that outnumber it would queue on the
# pool instead of on the socket, which is the same wait moved somewhere harder
# to see.
CMD ["gunicorn", "entrypoints.wsgi:app", \
     "--bind", "0.0.0.0:5000", \
     "--workers", "2", "--worker-class", "gthread", "--threads", "8", \
     "--timeout", "120"]

# --- Tests -------------------------------------------------------------------
#
# The application image plus the tooling, and nothing about it reaches
# production: `docker compose --profile tools run --rm tests` builds this
# target, `docker compose up` builds the one above.
#
# It exists so there is no virtualenv on the host to keep in step with the
# image. The suite runs against the same Python, the same LaTeX and the same
# Postgres the deploy uses -- which is how an import that is missing from the
# image gets caught by the tests rather than by a container that will not boot.
FROM base AS tests

USER root
RUN pip install --no-cache-dir -e ".[dev]"
USER resume

# Out of Prometheus' multiprocess mode, which the base image turns on for
# gunicorn's two workers. `prometheus_client` switches on the variable being
# *present*, not on its value, so it cannot be turned off with an empty string
# -- and in that mode the per-process collectors are not exported, because they
# would each report one worker's garbage collector. The suite is one process and
# asserts on those collectors, so it runs the way a single process does.
ENTRYPOINT ["sh", "-c", "unset PROMETHEUS_MULTIPROC_DIR; exec \"$@\"", "--"]

CMD ["pytest", "tests/unit", "tests/integration", "-q"]

# --- Application -------------------------------------------------------------
#
# Last on purpose, and it adds nothing. A build with no `--target` gets the
# final stage, so putting the tests above this one is what makes plain
# `docker build .` -- and every compose service that names no target -- produce
# the production image. With the order the other way round the API container
# starts, inherits pytest's CMD, and reports itself unhealthy while trying to
# run a test suite that is not in the image.
FROM base AS app
