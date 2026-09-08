"""Finds a LaTeX compiler on this machine.

Split out from the compiler itself because it answers a different question, and
because the answer is needed where no compilation is happening: the page asks it
to warn, up front, that no PDF will come out of this machine.

The search is by absolute path rather than ``which``: the PATH of the process
serving a request is not the PATH of a terminal, and the binary was there but
went unfound.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

#: Tectonic is the better choice for production: a single binary that fetches
#: the packages it is missing and caches them. pdflatex comes first in practice
#: because it is what exists on a machine that already has TeX Live.
CANDIDATES = (
    ('tectonic', ('--keep-logs', '--print')),
    ('pdflatex', ('-interaction=nonstopmode', '-halt-on-error')),
)

SEARCH_PATHS = ('/usr/local/bin', '/usr/bin', '/bin', '/opt/homebrew/bin')


@dataclass(frozen=True)
class Compiler:
    """A compiler that exists, with the arguments it needs."""

    name: str
    path: str
    arguments: tuple[str, ...]

    @property
    def passes(self) -> int:
        """Tectonic resolves everything in one pass; pdflatex needs two to settle
        the ``\\hfill`` widths."""
        return 1 if self.name == 'tectonic' else 2


class CompilerLocator:
    """Looks for a usable LaTeX compiler."""

    def find(self) -> Compiler | None:
        folders = list(SEARCH_PATHS) + [p for p in (os.environ.get('PATH') or '').split(os.pathsep) if p]

        for program, arguments in CANDIDATES:
            for folder in dict.fromkeys(folders):
                candidate = Path(folder) / program

                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return Compiler(name=program, path=str(candidate), arguments=arguments)

        return None
