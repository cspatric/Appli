"""Entry point for the MCP server.

    .venv/bin/python mcp_server.py

Thin on purpose, like ``wsgi.py`` beside it: the surface itself lives in
``app/presentation/mcp/server.py``, next to the HTTP one, because both are
presentation layers over the same use case.

To register it with an MCP client, run it as a stdio server:

    /path/Resume.io/.venv/bin/python \\
        /path/Resume.io/entrypoints/mcp_server.py
"""

from app.presentation.mcp.server import run

if __name__ == '__main__':
    run()
