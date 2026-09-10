"""Entry point.

    flask --app entrypoints.wsgi run --debug        # development
    gunicorn entrypoints.wsgi:app                   # production

Two details matter under gunicorn.

**The server is threaded.** ``--worker-class gthread --threads 8``, set in the
`Dockerfile` with the reasoning beside it. The short version is that the default
`sync` worker answers one request at a time, and this API has routes that hold a
request for seconds -- a model call, a browser launch -- while every client
watching a generation polls for state every two and a half seconds. Everything
the request path touches is either thread-local (Flask's `g` and session), built
once and stateless (the services container), or locked (the connection pool, the
in-memory rate limiter).

**With ``QUEUE_BACKEND=thread`` the queue is in the process.** A generation then
happens on a pool inside the worker that served the POST, and the state lives in
Postgres, which every process reads -- which is why the page's polling works even
when it lands on a different one. Do not use ``--preload`` expecting that pool to
be shared between gunicorn workers: it is not. With ``QUEUE_BACKEND=celery``,
which is what the compose stack runs, none of this applies and the work is in a
worker container.
"""

from app import create_app

app = create_app()

if __name__ == '__main__':
    app.run(debug=True)
