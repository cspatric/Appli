# One image, two roles: the API and the worker run the same code.
#
# The worker is the process that compiles, so LaTeX is installed here rather than
# in a separate image -- and since both roles share it, an API asked to recompile
# an aged-off PDF can still do it.
#
# tectonic would be the lighter choice (a single binary that fetches what it
# needs), but it is not in Debian's archive; texlive-latex-recommended plus the
# two font packages is what the template actually uses, and nothing more.
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        texlive-latex-recommended \
        texlive-latex-extra \
        texlive-fonts-recommended \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first, so a code change does not reinstall the world.
COPY pyproject.toml ./
COPY app ./app
COPY evaluation ./evaluation
RUN pip install --no-cache-dir -e ".[queue,mcp]"

COPY templates ./templates
COPY profile.yaml wsgi.py celery_worker.py ./
COPY frontend/dist ./frontend/dist

# Nothing here runs as root: a process that compiles attacker-influenced
# documents is exactly the one that should not be able to write to /app.
RUN useradd --create-home --uid 1000 resume \
    && mkdir -p /data /app/frontend/dist \
    && chown -R resume:resume /data /app
USER resume

# Only the compiled PDFs live on the volume now. The records are in Postgres,
# and DATABASE_URL comes from the compose file rather than being baked in: an
# image with a database address in it is an image that only runs in one place.
ENV OUTPUT=/data/compilations

EXPOSE 5000

CMD ["gunicorn", "wsgi:app", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "120"]
