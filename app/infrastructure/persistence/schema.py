"""Where the schema used to live.

Every table was declared here as one idempotent SQL string, replayed on every
boot. The docstring said where the line was: *the moment a column has to be
changed rather than added, this is the file that gets replaced by a migration
tool rather than extended.* Multi-tenancy crossed it -- ``profile_header`` had
its primary key dropped and rebuilt around an owner -- so the tool arrived.

The contents were frozen verbatim into ``migrations/versions/0001_baseline.py``
and every change since is its own revision. Nothing imports this module any
more; it is left as a signpost, because a file that has been the answer to
"where is the schema?" for the life of a project is the first place anybody
looks, including six months from now.

    .venv/bin/alembic revision -m "what it does"
    .venv/bin/alembic upgrade head

See ``migrations/README`` for the rest, and ``persistence/migrate.py`` for how
the application applies them itself on boot.
"""

from __future__ import annotations
