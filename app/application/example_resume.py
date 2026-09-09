"""One layout, as a picture of a finished resume.

The picker shows five layouts and a drawing of each. A drawing says which shape
is which; it does not say what a resume *looks like* in it, and that is the
question somebody is asking before they spend a credit. So this builds the page
for real -- rendered through the same template and compiled by the same compiler
that produces the finished article -- and hands back a picture of it.

**The person on it is fictional.** It used to be the visitor's own profile,
which was wrong in both directions: somebody choosing a layout on their first
visit has an empty profile, so the honest preview of every layout was a blank
sheet, and the preview was the only thing in the application that read a name
and a phone number for a reason that had nothing to do with them. Now it is
``SampleProfile`` -- Ana Júlia Marques, the same for everybody -- which also
means one cached file per layout and language instead of one per account.

**No model runs.** The content is not chosen, it is taken. A preview that called
a model would cost money to answer a question about typography, and would be a
different resume every time somebody opened it.

**An SVG, not a PDF.** A PDF in an iframe arrives wrapped in the browser's own
viewer -- toolbar, grey surround, download button -- and on a phone often does
not render inline at all. The SVG is the same drawing the compiler produced,
sharp at any zoom, and about 8 KB over the wire. See ``PopplerPageImage``.

Both files are cached under the output folder, which the compiler sweeps daily:
an example nobody has looked at in a day is one worth rebuilding rather than
storing.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..domain.models import ResumeContent
from ..domain.ports import DocumentCompiler, DocumentRenderer, PageImager
from ..domain.sample_resume import NOTE, SampleProfile

log = logging.getLogger(__name__)

#: How much of the sample the example shows. Measured against the compiled page
#: rather than guessed: this is the most content that still fits on one A4 sheet
#: in all five layouts and all three languages, and one page is the requirement
#: because only page one is drawn -- a preview cut off mid-section reads as a
#: broken layout. `banner` is the binding constraint; it spills at two projects
#: where the other four have room to spare.
JOBS = 3
PROJECTS = 1
QUALIFICATIONS = 2
FAMILIES = 3


class ExampleResume:
    """Renders, compiles and draws one layout from the sample profile."""

    def __init__(
        self,
        sample: SampleProfile,
        renderer: DocumentRenderer,
        compiler: DocumentCompiler,
        images: PageImager,
        cache: Path,
    ) -> None:
        self._sample = sample
        self._renderer = renderer
        self._compiler = compiler
        self._images = images
        self._cache = cache

    @property
    def is_available(self) -> bool:
        """Whether this machine can produce a picture of a page at all.

        Two dependencies, and both have to be there: TeX to make the page and
        Poppler to draw it. Reported as one boolean because the page that asks
        can do exactly one thing about either answer.
        """
        return self._compiler.is_available() and self._images.is_available()

    def path(self, code: str, language: str = 'en') -> Path:
        """The example SVG for a layout, building it if it is not on disk.

        No owner in the key: the example is the same fictional resume for
        everybody, so the first person to open a layout builds it and everybody
        after that is served the file.
        """
        cached = self._cache / f'{code}-{language}.svg'

        if cached.is_file():
            return cached

        produced = self._compiler.compile(
            self._renderer.render(self.content(language), language, code)
        )

        self._cache.mkdir(parents=True, exist_ok=True)
        drawn = self._images.to_svg(produced, cached)
        log.info('Built the %s example in %s', code, language)

        return drawn

    def content(self, language: str) -> ResumeContent:
        """The sample as a resume, taken rather than chosen."""
        material = self._sample.material(language)
        header = self._sample.header(language)

        return ResumeContent(
            title=header.get('title', ''),
            summary=NOTE.get(language, NOTE['en']),
            skills=[
                {'label': str(family), 'technologies': str(technologies)}
                for family, technologies in list(self._sample.skills_in(language).items())[:FAMILIES]
            ],
            experience=[
                {
                    'role': _role(entry),
                    'period': str(entry.get('period', '')),
                    'bullets': _bullets(entry),
                }
                for entry in (material.experience or [])[:JOBS]
            ],
            projects=[
                {
                    'name': str(project.get('title', '')),
                    'period': str(project.get('date', '')),
                    'link': str(project.get('link', '')),
                    'bullets': _bullets(project),
                }
                for project in (material.projects or [])[:PROJECTS]
            ],
            education=[
                {
                    'course': str(entry.get('title', '')),
                    'institution': str(entry.get('organization', '')),
                    'period': str(entry.get('period', '')),
                }
                for entry in (material.education or [])[:QUALIFICATIONS]
            ],
            certificates=[
                {
                    'name': str(entry.get('title', '')),
                    'institution': str(entry.get('organization', '')),
                    'period': str(entry.get('period', '')),
                }
                for entry in (material.certificates or [])[:QUALIFICATIONS]
            ],
        )


def _role(entry: dict[str, Any]) -> str:
    """"Company | Title", which is what the templates print on one line."""
    organization = str(entry.get('organization', '')).strip()
    title = str(entry.get('title', '')).strip()

    return f'{organization} | {title}' if organization and title else organization or title


def _bullets(entry: dict[str, Any]) -> list[str]:
    description = str(entry.get('description', '')).strip()

    return [description] if description else []
