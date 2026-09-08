"""Compiles a LaTeX document into a PDF.

Every generation runs in a folder of its own, because LaTeX scatters .aux, .log
and .out next to the source and two concurrent compilations would trample each
other.

Implements ``DocumentCompiler``.
"""

from __future__ import annotations

import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from ...config import Settings
from ...domain.errors import CompilationFailed, CompilationTimedOut, CompilerMissing
from .locator import CompilerLocator

TIMEOUT = 180

#: One day. Each resume leaves a PDF and LaTeX's build litter beside it; without
#: sweeping, the folder grows forever, and nothing here needs to outlive the day
#: it was downloaded. The ``.tex`` lives in the database and recompiles.
RETENTION = 86400

TOKEN_PATTERN = re.compile(r'^[0-9a-f]{12}$')


class LatexCompiler:
    """Runs the LaTeX compiler and hands back the PDF."""

    def __init__(self, settings: Settings, locator: CompilerLocator | None = None) -> None:
        self._settings = settings
        self._locator = locator or CompilerLocator()

    def is_available(self) -> bool:
        return self._locator.find() is not None

    def compile(self, latex: str) -> Path:
        compiler = self._locator.find()

        if compiler is None:
            raise CompilerMissing('No LaTeX compiler found. Install tectonic or pdflatex.')

        base = self._settings.output
        folder = base / secrets.token_hex(6)
        folder.mkdir(parents=True, exist_ok=True)

        (folder / 'resume.tex').write_text(latex, encoding='utf-8')

        self._sweep(base)

        output = ''

        for _ in range(compiler.passes):
            try:
                process = subprocess.run(  # noqa: S603 - the program comes from a fixed candidate list
                    [compiler.path, *compiler.arguments, 'resume.tex'],
                    cwd=folder,
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT,
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise CompilationTimedOut('The compilation ran past its time limit.') from error

            output = f'{process.stdout}\n{process.stderr}'

        pdf = folder / 'resume.pdf'

        if not pdf.is_file():
            # The LaTeX log is long and the cause is usually on the lines
            # starting with "!".
            complaints = [line.strip() for line in output.splitlines() if line.strip().startswith('!')]
            detail = ' '.join(complaints[:4]) or f'See the log in {folder}'

            raise CompilationFailed(f'LaTeX produced no PDF. {detail}')

        return pdf

    def find_pdf(self, token: str | None) -> Path | None:
        """Is the PDF still on disk?

        The compilation folder is swept after a day, so an older resume has its
        ``.tex`` but not the file; in that case it is recompiled on demand, which
        costs no model call and gives an identical result, because the model was
        never part of this step.
        """
        if not token or not TOKEN_PATTERN.fullmatch(token):
            return None

        path = self._settings.output / token / 'resume.pdf'

        return path if path.is_file() else None

    @staticmethod
    def _sweep(base: Path) -> None:
        cutoff = time.time() - RETENTION

        for folder in base.glob('*'):
            if folder.is_dir() and folder.stat().st_mtime <= cutoff:
                shutil.rmtree(folder, ignore_errors=True)
