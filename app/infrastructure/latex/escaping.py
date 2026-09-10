r"""Escaping for text that goes into a LaTeX document, and the links in it.

Two separate jobs, because they have different rules. Body text needs the ten
characters LaTeX treats as syntax neutralised. A URL inside ``\href`` needs the
opposite treatment: hyperref undoes the backslash escape and rebuilds the
address, so escaping there is the only way a link with ``_`` or ``%`` both
compiles and still points at the right place.

**Three kinds of link, because a resume has three.** A website is a URL. An
email address is a ``mailto:``. A phone number is a ``tel:``, and it is the one
that needs work: ``tel:`` takes digits, and a number written the way people
write them -- ``+55 31 98929-0301`` -- is not a valid target until the spaces
and the dash come out of it. Printed as text and left unlinked, which is what
this did until now, a phone number on a PDF is something the reader has to
retype into a keypad.

Every one of these returns an empty string for anything it cannot vouch for,
and the templates print plain text when they get one. A dead ``\href`` is worse
than no link: it looks clickable, and it goes nowhere.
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

#: An email address, loosely. Enough to know one is there and not to validate
#: it: the profile is what somebody typed, and the honest failure for a
#: malformed address is printing it rather than refusing to draw the resume.
ACCEPTED_EMAIL = re.compile(r"^[A-Za-z0-9._%+!$&*/=?^`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

#: Everything that is not a digit, once a leading ``+`` has been kept.
NOT_A_DIGIT = re.compile(r'\D')

#: The fewest digits worth linking. Below this it is an extension, a room
#: number or a typo, and `tel:` on any of those dials something wrong.
MIN_PHONE_DIGITS = 7

#: And the most. E.164 tops out at fifteen; a little room above it for numbers
#: written with a country code twice, which is common and still dialable.
MAX_PHONE_DIGITS = 18

#: Schemes a website field may already carry.
WEB_SCHEMES = ('http://', 'https://')

#: Anything shaped like a scheme at the front of a field.
#:
#: Used to tell "they pasted a full address" from "they typed a domain", and to
#: refuse the third case: `javascript:` and `data:` are not websites, and
#: prefixing one with `https://` produces a link that passes every check here
#: and points at nothing.
LOOKS_SCHEMED = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')


def escape(text: Any) -> str:
    """Neutralise LaTeX syntax in a piece of body text."""
    return _ESCAPE_PATTERN.sub(
        lambda match: ESCAPES[match.group()],
        '' if text is None else str(text),
    )


def _for_href(target: str) -> str:
    r"""One target, escaped to survive being read inside an \href group."""
    for character in URL_ESCAPES:
        target = target.replace(character, '\\' + character)

    return target


def escape_url(raw: Any) -> str:
    r"""Let only a real URL through, escaped to fit inside an \href."""
    cleaned = '' if raw is None else str(raw).strip()

    # The scheme is the one part of a URL that is case insensitive, and
    # `HTTP://example.dev` is a perfectly ordinary thing to paste.
    if cleaned[:8].lower().startswith(WEB_SCHEMES):
        head, rest = cleaned.split('://', 1)
        cleaned = f'{head.lower()}://{rest}'

    if not ACCEPTED_URL.fullmatch(cleaned):
        return ''

    return _for_href(cleaned)


def web_url(raw: Any) -> str:
    r"""A website field as an absolute address, or nothing.

    The scheme is added when it is missing and left alone when it is not. The
    templates used to write ``'https://' ~ website`` unconditionally, which is
    right for the ``www.example.dev`` people usually type and produces
    ``https://https://example.dev`` for the ones who paste a full address --
    a link that compiles, looks fine on the page and goes nowhere.
    """
    cleaned = '' if raw is None else str(raw).strip()

    if not cleaned:
        return ''

    if LOOKS_SCHEMED.match(cleaned):
        # It carries a scheme already. Either it is one of ours, or it is not a
        # website and nothing good comes of guessing.
        if not cleaned.lower().startswith(WEB_SCHEMES):
            return ''
    else:
        cleaned = f'https://{cleaned}'

    return escape_url(cleaned)


def mailto_url(raw: Any) -> str:
    r"""An email address as a ``mailto:`` target, or nothing."""
    cleaned = '' if raw is None else str(raw).strip()

    if not ACCEPTED_EMAIL.fullmatch(cleaned):
        return ''

    return _for_href(f'mailto:{cleaned}')


def tel_url(raw: Any) -> str:
    r"""A phone number as a ``tel:`` target, or nothing.

    ``tel:`` wants the number and nothing else, so the spaces, brackets and
    dashes people write numbers with are taken out and a leading ``+`` is kept
    -- it is the country code, and dropping it makes an international number
    dial the wrong place. Nothing here is escaped afterwards because nothing
    survives that needs it: the result is digits and at most one plus.
    """
    cleaned = '' if raw is None else str(raw).strip()

    if not cleaned:
        return ''

    international = cleaned.startswith('+')
    digits = NOT_A_DIGIT.sub('', cleaned)

    if not MIN_PHONE_DIGITS <= len(digits) <= MAX_PHONE_DIGITS:
        return ''

    return f'tel:{"+" if international else ""}{digits}'


def short_label(raw: Any) -> str:
    """A web address as somebody would say it out loud.

    ``https://www.linkedin.com/in/patrick-damasceno-20525327a/`` becomes
    ``linkedin.com/in/patrick-damasceno-20525327a``. The scheme, the ``www.``
    and the trailing slash are noise on paper: nobody types a resume's URL, and
    the header is the one line on the page competing hardest for width.

    Only the label is shortened. The ``\\href`` target keeps the full address,
    so a click still goes exactly where it went before -- see ``_contact``.

    The path is left alone. Trimming it to ``linkedin.com/in/patrick`` would be
    shorter and would print a handle that is not this person's, and a resume
    that misquotes its own profile is worse than one with a long line on it.
    """
    cleaned = '' if raw is None else str(raw).strip()

    if not cleaned:
        return ''

    without_scheme = re.sub(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', '', cleaned)
    without_www = re.sub(r'^www\.', '', without_scheme, flags=re.IGNORECASE)

    return without_www.rstrip('/')
