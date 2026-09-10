"""Builds the resume's LaTeX source.

The AI returns data, never LaTeX. That is deliberate: a model writing raw LaTeX
gets an escape wrong, forgets to close an environment, and brings the
compilation down for a reason that has nothing to do with the content. Here it
chooses what goes in and how it reads, and the layout comes out of one of the
templates in ``domain/resume_templates.py`` -- three preambles over one shared
body, so a layout differs in its geometry and never in what it says.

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
from ...domain.ports import ProfileReader, ResumeModelReader
from ...domain.resume_templates import template_of
from .escaping import escape, escape_url, mailto_url, short_label, tel_url, web_url


class LatexRenderer:
    """Renders chosen content into a LaTeX document. Implements ``DocumentRenderer``."""

    def __init__(
        self,
        settings: Settings,
        profile: ProfileReader,
        template_folder: Path,
        models: ResumeModelReader | None = None,
    ) -> None:
        self._settings = settings
        self._profile = profile
        # Optional, and its absence means the built-in list answers instead:
        # the evaluation suite and the unit tests render with no pool behind
        # them, and a renderer that required a database to lay out a page would
        # make those two carry one for nothing.
        self._models = models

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
        # The three kinds of link a resume carries. Each answers an empty
        # string for a value it cannot vouch for, and `_contact.tex.j2` prints
        # plain text when it gets one: a dead `\href` looks clickable and goes
        # nowhere, which is worse than no link at all.
        self._jinja.filters['link'] = web_url
        # The label a reader sees, as opposed to the target a click follows.
        self._jinja.filters['short'] = short_label
        self._jinja.filters['mailto'] = mailto_url
        self._jinja.filters['tel'] = tel_url

    def render(
        self,
        content: ResumeContent,
        language: str,
        template: str | None = None,
        owner: str | None = None,
    ) -> str:
        """The chosen content, in the chosen layout.

        Which layout is a code on the resume row, resolved here rather than in
        the caller: a row can name a template that has since been retired, and
        the honest answer to that is the default layout, not a 500 on a PDF
        somebody generated months ago.
        """
        # Bound before it is read. The header is somebody's name, address and
        # phone number; an unbound profile here printed the first account's
        # contact details on everybody's resume.
        profile = self._profile.for_owner(owner)
        header = profile.header(language)
        file = self._models.file_for(template) if self._models else template_of(template).file

        return self._jinja.get_template(file).render(
            header=header,
            title=content.title or header.get('title', ''),
            summary=content.summary,
            skills=content.skills,
            experience=content.experience,
            projects=content.projects,
            education=content.education,
            certificates=content.certificates,
            # Not from the model: fixed profile data, in the requested language.
            languages=profile.spoken_languages(language),
            labels=self._settings.labels(language),
        )
