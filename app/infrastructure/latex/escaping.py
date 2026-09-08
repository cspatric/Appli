r"""Escaping for text that goes into a LaTeX document.

Two separate jobs, because they have different rules. Body text needs the ten
characters LaTeX treats as syntax neutralised. A URL inside ``\href`` needs the
opposite treatment: hyperref undoes the backslash escape and rebuilds the
address, so escaping there is the only way a link with ``_`` or ``%`` both
compiles and still points at the right place.
"""

from __future__ import annotations

import re
from typing import Any

#: Characters with a meaning of their own in LaTeX.
ESCAPES = {
    '\\': r'\textbackslash{}',
    '{': r'\{',
    '}': r'\}',
    '$': r'\$',
    '&': r'\&',
    '#': r'\#',
    '^': r'\textasciicircum{}',
    '_': r'\_',
    '%': r'\%',
    '~': r'\textasciitilde{}',
}

#: One pass over the text, replacing each character exactly once.
#:
#: This is not a micro-optimisation, it is the correctness of the whole thing.
#: Ten sequential ``str.replace`` calls re-process what the earlier ones wrote:
#: a backslash became ``\textbackslash{}`` and the next two rounds escaped the
#: braces inside that replacement, so ``\cmd`` came out as
#: ``\textbackslash\{\}cmd`` -- which compiles happily and prints the wrong
#: thing. A single regex pass has no second round to be caught by.
_ESCAPE_PATTERN = re.compile('|'.join(re.escape(character) for character in ESCAPES))

#: A URL that can enter an \href without turning into a command.
#:
#: The set is the one valid in URLs, which already excludes ``\``, ``{``, ``}``
#: and ``^``. A link outside it is dropped rather than escaped: if it does not
#: look like a URL, there is no honest destination to preserve.
ACCEPTED_URL = re.compile(r'^https?://[A-Za-z0-9._~:/?#\[\]@!$&\'()*+,;=%-]+$')

URL_ESCAPES = ('%', '#', '&', '_', '~', '$')


def escape(text: Any) -> str:
    """Neutralise LaTeX syntax in a piece of body text."""
    return _ESCAPE_PATTERN.sub(
        lambda match: ESCAPES[match.group()],
        '' if text is None else str(text),
    )


def escape_url(raw: Any) -> str:
    r"""Let only a real URL through, escaped to fit inside an \href."""
    cleaned = '' if raw is None else str(raw).strip()

    if not ACCEPTED_URL.fullmatch(cleaned):
        return ''

    for character in URL_ESCAPES:
        cleaned = cleaned.replace(character, '\\' + character)

    return cleaned
