#!/bin/sh
# Which Prometheus mode this container runs in, decided by what it was asked to
# run rather than by which service happened to start it.
#
# `prometheus_client` switches on `PROMETHEUS_MULTIPROC_DIR` being *present*,
# not on its value, and the first metric constructed at import time opens a
# file inside it. If the directory is not there the process dies before it has
# run a line of application code.
#
# gunicorn needs the mode. It has two workers, and a scrape that reached one of
# them would report half the traffic -- a different half every fifteen seconds,
# which reads on a dashboard as a service dropping requests. The directory is
# cleared first because a file is left behind per process id, and a restart
# would otherwise resurrect the counters of workers that no longer exist.
#
# Everything else built from this image is a single process -- a Celery worker,
# an `alembic` one-off, a shell to look at something -- and reports its own
# numbers correctly without the mode. `unset` rather than an empty string,
# because the switch is presence.
set -e

if [ "$1" = 'gunicorn' ]; then
    rm -rf "$PROMETHEUS_MULTIPROC_DIR"
    mkdir -p "$PROMETHEUS_MULTIPROC_DIR"
else
    unset PROMETHEUS_MULTIPROC_DIR
fi

exec "$@"
