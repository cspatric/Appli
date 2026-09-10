"""How everything this product writes is supposed to read.

Two rules, and they are here rather than repeated in five prompts because a
rule stated in four places is a rule that is wrong in one of them.

**No em dash.** A model reaches for ``—`` constantly, and a page full of them
is the single clearest tell that nobody wrote it. There is always a comma, a
colon or a full stop that says the same thing, and every one of those reads as
though a person chose it.

**Write to the person, not about them.** The reader of a gap list or a match
summary is the candidate, and "the profile shows a bachelor's in progress"
addresses somebody else about them, in the third person, while they are the one
holding the page. "Your profile shows" is the same sentence with the reader put
back into it.

**Both are enforced, not requested.** ``HOUSE_STYLE`` goes into the prompts, and
that is worth doing because a model that is told tends to comply. But *tends to*
is the whole problem with asking: it is the same reason the fidelity check
exists rather than a firmer instruction not to invent things. ``plain`` runs
over what comes back, so the dash cannot reach a page even when the instruction
was ignored, and there is a test that a page never carries one.

``plain`` is deliberately narrow: it takes out the two dashes a model produces
as punctuation and leaves the hyphen alone. A hyphen is a different character
doing a different job -- ``e-mail``, ``back-end``, ``2021-2024`` -- and removing
it would be breaking words to fix a style note.
"""

from __future__ import annotations

import re
from typing import Any

#: Appended to every prompt whose answer somebody reads.
#:
#: Written as rules with an example each, because "be friendly" and "avoid em
#: dashes" are instructions a model agrees with and does not follow. A rule with
#: a rewritten sentence beside it is one it can copy.
HOUSE_STYLE = """
HOW TO PUNCTUATE. Never use an em dash or an en dash. Not "—", not "–", not
once, in any language. There is always a comma, a colon, a semicolon or a full
stop that says the same thing, and any of them reads as though a person chose
it. Write "Cut response time by 40%, which took the queue off checkout", never
"Cut response time by 40% — which took the queue off checkout".

WHO YOU ARE WRITING TO. The person reading this is the candidate, and they are
holding the page. Address them directly, in the second person, and never
describe them in the third. Write "your profile already shows this at Acme",
never "the profile shows this at Acme" or "the candidate already does this".
This holds in whichever language you are writing: use that language\'s word for
"your" and "you", and never its word for "the profile" or "the candidate".
Writing about somebody in the third person while they read it is a report filed
on them, not an answer given to them.
""".strip()

#: The two characters a model uses as punctuation and a person rarely does.
DASHES = '—–'

#: A dash after a number is a range, and a range wants a hyphen rather than a
#: comma. It has to reach past `2021-2024`: a resume's periods are written
#: `Mar 2025 - Present` and `mar 2025 - atual` just as often, and turning
#: either of those into `Mar 2025, Present` is worse than the dash was.
#:
#: A digit on the left is what makes it a range. `40% — o que tirou a fila` has
#: a percent sign there, not a digit, so it stays a clause and stays a comma.
_RANGE = re.compile(rf'(?<=\d)(\s*)[{DASHES}](\s*)(?=\w)')

#: One with a space on at least one side is punctuation between clauses.
_CLAUSE = re.compile(rf'\s*[{DASHES}]\s*')

#: And one opening or closing the whole string is a fragment marker, which
#: nothing needs.
_EDGE = re.compile(rf'^\s*[{DASHES}]\s*|\s*[{DASHES}]\s*$')


def plain(text: str) -> str:
    """The same sentence, with no dash in it.

    A range keeps a hyphen, an opening or closing dash is dropped, and anything
    else becomes a comma. The comma is the safe choice rather than the elegant
    one: it is grammatical wherever a dash was, which a full stop is not.
    """
    if not text:
        return text

    without = _EDGE.sub('', text)
    # The spacing is kept as written: `2021-2024` closes up and
    # `Mar 2025 - Present` stays open, which is how each is normally set.
    without = _RANGE.sub(lambda found: f'{found[1]}-{found[2]}', without)
    without = _CLAUSE.sub(', ', without)

    # A dash that survived both patterns is one with no space and no digits
    # around it, which is a hyphen's job.
    return without.replace('—', '-').replace('–', '-')


def plainly(value: object) -> str:
    """``plain`` over anything a model might have put in a string field."""
    return plain('' if value is None else str(value))


def plain_tree(value: Any) -> Any:
    """``plain`` over every string anywhere inside a decoded answer.

    One pass over the whole payload, at the door, rather than a call at each
    field. The field-by-field version is the obvious one and it is wrong: the
    resume's bullets live in a list of dicts inside `experience`, the notes
    live inside `annotations`, and both are read straight through as lists.
    Every one of those would have kept its dashes while the fields somebody
    remembered were clean.

    Keys are left alone. They are ours, not the model's, and a key with a dash
    in it is a key that no longer matches.
    """
    if isinstance(value, str):
        return plain(value)

    if isinstance(value, dict):
        return {key: plain_tree(item) for key, item in value.items()}

    if isinstance(value, list):
        return [plain_tree(item) for item in value]

    return value


__all__ = ['DASHES', 'HOUSE_STYLE', 'plain', 'plain_tree', 'plainly']
