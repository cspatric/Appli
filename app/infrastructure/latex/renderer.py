"""Builds the resume's LaTeX source.

The AI returns data, never LaTeX. That is deliberate: a model writing raw LaTeX
gets an escape wrong, forgets to close an environment, and brings the
compilation down for a reason that has nothing to do with the content. Here it
chooses what goes in and how it reads, and the layout always comes out of the
same template.

Rendering and compiling are two classes because they are two responsibilities
with two failure modes: a template that does not render is a programming error,
and a document that does not compile is an environment problem. Splitting them
also means the page can render a ``.tex`` on a machine with no TeX installed.
"""

from __future__ import annotations

from pathlib import Path

from jinja2 import ChainableUndefined, Environment, FileSystemLoader

from ...config import Settings
from ...domain.models import ResumeContent
from ...domain.ports import ProfileReader
from .escaping import escape, escape_url


class LatexRenderer:
    """Renders chosen content into a LaTeX document. Implements ``DocumentRenderer``."""

    def __init__(self, settings: Settings, profile: ProfileReader, template_folder: Path) -> None:
        self._settings = settings
        self._profile = profile

        # Delimiters are swapped: ``{`` and ``}`` are LaTeX syntax, and Jinja's
        # defaults (``{{``, ``{%``) collide with ``\command{{...}}`` and with any
        # nested group. With ``<< >>`` and ``<% %>`` the template stays readable
        # LaTeX that compiles on its own in a TeX editor while it is being
        # adjusted.
        self._jinja = Environment(
            loader=FileSystemLoader(str(template_folder)),
            block_start_string='<%',
            block_end_string='%>',
            variable_start_string='<<',
            variable_end_string='>>',
            comment_start_string='<#',
            comment_end_string='#>',
            trim_blocks=True,
            lstrip_blocks=True,
            # HTML escaping would be actively wrong: the output is LaTeX, and
            # every field already goes through the `tex` filter, which escapes
            # what LaTeX treats as syntax. Turning Jinja's HTML escaping on would
            # put `&amp;` in a PDF.
            autoescape=False,  # noqa: S701 - LaTeX output, escaped by the `tex` filter
            # A field the model did not send renders empty instead of bringing
            # the render down: the JSON comes from an LLM, and a resume without
            # the link line beats no resume at all.
            undefined=ChainableUndefined,
        )
        self._jinja.filters['tex'] = escape
        self._jinja.filters['url'] = escape_url

    def render(self, content: ResumeContent, language: str) -> str:
        header = self._profile.header(language)

        return self._jinja.get_template('resume.tex.j2').render(
            header=header,
            title=content.title or header.get('title', ''),
            summary=content.summary,
            skills=content.skills,
            experience=content.experience,
            projects=content.projects,
            education=content.education,
            certificates=content.certificates,
            # Not from the model: fixed profile data, in the requested language.
            languages=self._profile.spoken_languages(language),
            labels=self._settings.labels(language),
        )
