# What `flask run` uses when nothing on the command line says otherwise.
#
# Only two settings, and the first one exists because of a specific symptom:
# an empty Grafana next to an application that works fine in the browser.
#
# Flask binds 127.0.0.1 by default. Prometheus runs in the compose stack and its
# scrape of the development server arrives over the Docker bridge, from
# 172.17.0.1 -- which a loopback binding refuses, so every panel on
# "Appli — Requests & models" reads "No data" while every page loads normally.
# Binding all interfaces is what lets the scrape through.
#
# This file is for `flask run` only. Gunicorn already binds 0.0.0.0 in the
# Dockerfile, and application settings live in `.env` -- see `app/config.py`.
FLASK_RUN_HOST=0.0.0.0
FLASK_RUN_PORT=5000
