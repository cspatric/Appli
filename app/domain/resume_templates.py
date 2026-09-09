"""The layouts a resume can be printed in.

Five of them, and this list is the *seed*: the catalogue itself lives in the
``resume_models`` table, which is what the API serves and what an operator can
add to or retire from without a deploy. This module is what fills that table on
first boot and what answers when there is no database at all — the evaluation
suite and the unit tests build a renderer with no pool behind it.

Three of the five are the same document in different clothes: a preamble — page
geometry, what a section heading looks like, how a role line is built — over one
shared body file. Adding one of those means writing a preamble, not another six
sections of loops to drift apart one bug fix at a time.

The other two rearrange the page rather than restyle it, so they carry their own
body: ``banner`` puts every section label in the left margin, and ``sidebar``
splits the content between a tinted column and a wide one. A shared body could
not have done either without becoming a template language of its own.

The code is what travels: it is stored on the resume row, so a resume asked for
again a year later comes out in the layout it was chosen in, and a model retired
from the table stops being offered without breaking the rows that name it (see
``template_of``, which falls back rather than raising).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ResumeTemplate:
    """One layout on offer."""

    code: str
    name: str
    #: One line, shown under the name in the picker. What it is *for*, not what
    #: it is made of: nobody choosing a resume layout cares which packages it
    #: loads.
    blurb: str
    #: The Jinja file, in the template folder.
    file: str
    #: How the picker draws its little preview: which shape to sketch.
    preview: str


TEMPLATES: tuple[ResumeTemplate, ...] = (
    ResumeTemplate(
        code='classic',
        name='Clássico',
        blurb='Nome centralizado, seções com uma linha fina. O que um recrutador espera ver.',
        file='resume.tex.j2',
        preview='centered',
    ),
    ResumeTemplate(
        code='compact',
        name='Compacto',
        blurb='Margens e entrelinhas menores. Para quando há experiência demais para uma página.',
        file='resume_compact.tex.j2',
        preview='dense',
    ),
    ResumeTemplate(
        code='modern',
        name='Moderno',
        blurb='Nome à esquerda, títulos em cor, sem serifa. Para vagas de produto e startup.',
        file='resume_modern.tex.j2',
        preview='accent',
    ),
    ResumeTemplate(
        code='banner',
        name='Faixa',
        blurb='Nome numa faixa colorida e cada seção anunciada na margem. Fácil de varrer.',
        file='resume_banner.tex.j2',
        preview='banner',
    ),
    ResumeTemplate(
        code='sidebar',
        name='Coluna lateral',
        blurb='Contato e habilidades numa coluna à esquerda, a trajetória na direita.',
        file='resume_sidebar.tex.j2',
        preview='sidebar',
    ),
)

DEFAULT_TEMPLATE = TEMPLATES[0].code


def find_template(code: str | None) -> ResumeTemplate | None:
    """The template a code names, or ``None`` when it names nothing."""
    return next((template for template in TEMPLATES if template.code == code), None)


def template_of(code: str | None) -> ResumeTemplate:
    """The template to render with, falling back rather than failing.

    A row can name a template that has since been retired, and the honest answer
    to that is a resume in the default layout — not a 500 on a PDF somebody
    generated months ago.
    """
    return find_template(code) or TEMPLATES[0]


__all__ = ['DEFAULT_TEMPLATE', 'TEMPLATES', 'ResumeTemplate', 'find_template', 'template_of']
