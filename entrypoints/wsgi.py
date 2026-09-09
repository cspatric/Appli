"""Entry point.

    flask --app entrypoints.wsgi run --debug        # development
    gunicorn entrypoints.wsgi:app                   # production

One detail matters under gunicorn: the queue is a ThreadPoolExecutor inside the
process, so a generation happens in the worker that served the POST. The state
lives in SQLite, which every worker reads, and that is why the page's polling
works even when it lands on a different worker. Do not use ``--preload`` with
several workers expecting the queue to be shared: it is not.
"""

from app import create_app

app = create_app()

if __name__ == '__main__':
    app.run(debug=True)
