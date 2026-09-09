"""The ways this application is started.

Four processes run the same code and differ only in what wakes them: gunicorn
serving HTTP, a Celery worker draining the queues, Flower watching them, and an
MCP server answering an assistant. Each one is a few lines that build the
container and hand it to somebody else's runner, which is why they live together
and away from the application itself.

They were loose files in the repository root. That is where a Flask tutorial
puts `wsgi.py`, and it stops being tidy at the third one.
"""
