"""The first page of a PDF, as an SVG.

The template picker shows a finished page, and a PDF was the wrong way to show
one. In an ``<iframe>`` the browser's own PDF viewer comes with it -- a grey
surround, a toolbar, a download button, a scrollbar -- and on a phone it either
refuses to render inline or hands the file to another application. None of that
is the page somebody asked to look at.

**SVG rather than PNG**, and the difference is not size. ``pdftocairo`` emits
each glyph as a path in ``<defs>`` and places it with ``<use>``, so the file
carries no font reference and no bitmap: it is sharp at any zoom on any display,
and it is the same drawing the compiler produced rather than a photograph of it.
A one-page resume comes out around 45 KB, which gzips to about 8 KB -- smaller
than the PDF it came from and a quarter of the PNG.

**Poppler, not a Python library.** ``pdftocairo`` is one process, it is already
the tool that Poppler exists to be, and it does the whole job in about 130 ms.
The alternative is a rendering library in the request path.

**Page one only.** An example is a page; a two-page example would be a
scrolling widget in a modal, and this exists so the modal can be a picture.

Implements ``PageImager``.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

#: The binary. Poppler, which is also where `pdftoppm` and `pdfinfo` come from,
#: so a machine that can look at a PDF at all almost certainly has this.
TOOL = 'pdftocairo'

#: Generous for one page of text, and short enough that a wedged converter fails
#: the preview instead of holding a worker.
TIMEOUT = 20


class PopplerPageImage:
    """Turns page one of a PDF into an SVG, with `pdftocairo`."""

    def is_available(self) -> bool:
        return shutil.which(TOOL) is not None

    def to_svg(self, pdf: Path, destination: Path) -> Path:
        """Write page one of ``pdf`` to ``destination`` and return it.

        Raises rather than returning a flag: every caller of this is building a
        preview inside a ``try`` that answers 503, and a silent empty file would
        reach the browser as a blank sheet -- which looks like a broken layout
        rather than a broken server.
        """
        if not self.is_available():
            raise RuntimeError(f'{TOOL} is not installed, so there is no page to draw.')

        destination.parent.mkdir(parents=True, exist_ok=True)

        # `-f 1 -l 1` is first page to last page. Without them a multi-page
        # document writes one file per page and none of them is `destination`.
        finished = subprocess.run(  # noqa: S603 - fixed argv, paths built by this application
            [TOOL, '-svg', '-f', '1', '-l', '1', str(pdf), str(destination)],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )

        if finished.returncode != 0 or not destination.is_file():
            raise RuntimeError(
                f'{TOOL} failed on {pdf.name}: {finished.stderr.strip() or finished.returncode}'
            )

        log.info('Drew %s from %s (%d bytes)', destination.name, pdf.name,
                 destination.stat().st_size)

        return destination
