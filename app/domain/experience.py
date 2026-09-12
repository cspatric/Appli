"""How long somebody has been working, and what a page may claim about it.

The number of years is the first thing a reader looks for and the one fact
nothing else on a resume states outright, so a model asked to write a summary
will produce one whether or not it has grounds to. On a real page it produced
"mais de 4 anos de experiencia" for a profile whose oldest dated entry was
March 2024, printed above an experience list starting in March 2024. The page
contradicted itself on one sheet.

Both directions are wrong and they are wrong differently:

- **Counted off the entries, it understates.** The oldest entry in a profile is
  the oldest one somebody chose to type, not the year they started. Four years
  of work came out as "two years of experience" because the earlier jobs were
  never entered.
- **Left to the model, it invents.** With nothing to count and a sentence that
  wants a number, the number arrives anyway.

So neither the model nor the entry list gets the last word. What the person
says about themselves wins, because they know their own history and it covers
work that never became a row in a list. Only when they say nothing does the
count from the entries stand, and the count is then a floor the page may not
exceed.

``stated_years`` reads three languages because that is what the product writes
in. It reads deliberately little else: a number immediately before the word for
"years". "Seven years of Python" and "over seven years" both give seven, and a
sentence with no such phrase gives nothing rather than a guess.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

#: Number words worth reading, in the three languages the product writes. Above
#: twelve a resume writes the digit, and every extra word is another chance to
#: match something that is not a span.
WORDS: dict[str, int] = {
    'um': 1, 'uma': 1, 'one': 1, 'dois': 2, 'duas': 2, 'two': 2, 'dos': 2,
    'tres': 3, 'three': 3, 'quatro': 4, 'four': 4, 'cuatro': 4,
    'cinco': 5, 'five': 5, 'seis': 6, 'six': 6, 'sete': 7, 'seven': 7, 'siete': 7,
    'oito': 8, 'eight': 8, 'ocho': 8, 'nove': 9, 'nine': 9, 'nueve': 9,
    'dez': 10, 'ten': 10, 'diez': 10, 'onze': 11, 'eleven': 11, 'once': 11,
    'doze': 12, 'twelve': 12, 'doce': 12,
}

#: The word itself, unaccented: `anos`, `años` and `years`. The text is
#: normalised before matching, so one spelling covers the accented form.
_YEARS = r'anos?|years?'

_SPAN = re.compile(rf'\b([\d]{{1,2}}|{"|".join(WORDS)})\s+(?:{_YEARS})\b')

_YEAR = re.compile(r'\b(?:19|20)\d{2}\b')

#: How much rounding a page is allowed over what the entries can show.
#:
#: One year. An entry list running from March 2024 to today is two years and
#: some months, and a summary calling that three is rounding rather than
#: inventing. Calling it four is inventing, which is the case this exists for.
ROUNDING = 1


def _plain(text: Any) -> str:
    """Lowercase and unaccented, so `anos` and `años` are one pattern."""
    import unicodedata

    raw = '' if text is None else str(text)
    stripped = unicodedata.normalize('NFKD', raw).encode('ascii', 'ignore').decode()

    return stripped.lower()


def stated_years(text: Any) -> int | None:
    """The span a sentence claims, or ``None`` if it claims none.

    The largest one it finds, because a summary may mention a span of a career
    and a span with one technology in the same breath, and the career is the
    claim being checked.
    """
    found = [
        int(one) if one.isdigit() else WORDS[one]
        for one in _SPAN.findall(_plain(text))
    ]

    return max(found) if found else None


def counted_years(entries: Any, today: date | None = None) -> int:
    """The span the dated entries can support, earliest year to this one.

    A floor rather than a truth. It is what the profile can be held to when its
    owner has said nothing, and it is only ever as good as how much of their
    history they typed in.
    """
    years = {
        int(year)
        for entry in entries or []
        if isinstance(entry, dict)
        for year in _YEAR.findall(str(entry.get('period') or ''))
    }

    if not years:
        return 0

    return max(0, (today or date.today()).year - min(years))


def claimable_years(header: Any, entries: Any, today: date | None = None) -> int | None:
    """The largest span this page may honestly claim.

    ``None`` when there is nothing to go on at all: no stated span and no dated
    entry. A summary then says what the person does rather than for how long,
    which is the honest sentence and not a smaller one.
    """
    said = max(
        (value for value in (stated_years(text) for text in (header or {}).values())
         if value is not None),
        default=None,
    )
    counted = counted_years(entries, today)

    if said is not None:
        # Theirs wins even when it is smaller: somebody writing "three years"
        # over a list that reaches back five is describing the part that counts.
        return said

    return counted or None


__all__ = ['ROUNDING', 'claimable_years', 'counted_years', 'stated_years']
