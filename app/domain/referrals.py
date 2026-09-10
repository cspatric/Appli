"""Inviting somebody, and what that is worth.

The mechanic in one line: everybody gets a code, somebody who signs up with it is
attributed to whoever owns it, and the first time that person's purchase settles
the owner is paid.

Four rules decide the shape, and each of them is a way somebody would otherwise
be paid for nothing.

**One reward per referred person, not per purchase.** A friend who buys three
plans pays out once. Per purchase, one friend on a monthly plan becomes an
annuity, and the cheapest way to earn credits stops being inviting people.

**Attribution happens once, at account creation, and never moves.** Not on every
visit with a code in the URL, or the last link somebody clicked before buying
would win -- and that is a thing a referrer can arrange. It is a unique index on
the referred account, so a second attribution is refused by the database rather
than by a check somebody can forget to write.

**The reward lands on a settled purchase, never on a sign-up.** An account costs
nothing to create, so paying for one is paying for an email address. Money has to
have changed hands.

**Nobody refers themselves.** Checked, and cheap to check, because the version
that is not checked is the first thing anybody tries.

The code is generated here rather than derived from the account id. A derived
code leaks what it was derived from -- an id in a URL somebody puts on LinkedIn
-- and a random one can be regenerated if a link ends up somewhere it should not
be, which a derived one cannot.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field

#: What the referrer gets when a referred account first pays.
#:
#: Ten, and the number is here rather than in the pages that shout about it:
#: the flyer, the referral page and the ledger all read it from the API, so
#: raising it is this line and nothing else. A number typed into a headline is
#: a promise nobody can keep in sync with what is actually paid.
REFERRAL_REWARD_CREDITS = 10

#: The alphabet a code is drawn from.
#:
#: No 0/O, no 1/I/L. These are read off a screen and typed into another one, or
#: read aloud down a phone, and a code that cannot be transcribed reliably is a
#: referral that gets attributed to nobody.
ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'

CODE_LENGTH = 8

#: Anything that is not a code, so a lookup never reaches the database with it.
CODE_PATTERN = re.compile(f'^[{ALPHABET}]{{{CODE_LENGTH}}}$')


def make_code() -> str:
    """A fresh code.

    ``secrets`` rather than ``random``: this is a bearer token in a URL, and one
    somebody can predict is one somebody can attribute their own sign-ups to.
    Thirty-one characters over eight places is about 8.5e11 codes, which is a
    space nobody enumerates for ten credits a hit.
    """
    return ''.join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


def normalise(raw: str | None) -> str:
    """A code as typed, as the database stores it.

    Uppercased and stripped, because somebody pasting a link out of a chat
    brings whitespace with it, and somebody typing it by hand does not hold
    shift. Anything that is not a code becomes empty rather than raising: an
    invalid code in a URL is a visitor with no referrer, not an error page.
    """
    cleaned = (raw or '').strip().upper()

    return cleaned if CODE_PATTERN.match(cleaned) else ''


@dataclass(frozen=True)
class Invited:
    """One person who signed up with somebody's code."""

    name: str
    joined_at: str
    #: When the referrer was paid for them, or empty while they have not bought.
    rewarded_at: str = ''

    @property
    def has_paid(self) -> bool:
        return bool(self.rewarded_at)


@dataclass(frozen=True)
class ReferralSummary:
    """What the invite page shows.

    ``pending`` is the number worth showing next to ``rewarded``: it is the
    people who accepted and have not bought, which is the difference between "no
    one is clicking" and "they click and do not convert" -- two problems with
    nothing in common.
    """

    code: str
    reward: int = REFERRAL_REWARD_CREDITS
    invited: list[Invited] = field(default_factory=list)

    @property
    def rewarded(self) -> int:
        return sum(1 for one in self.invited if one.has_paid)

    @property
    def pending(self) -> int:
        return len(self.invited) - self.rewarded

    @property
    def earned(self) -> int:
        return self.rewarded * self.reward


def link_for(code: str, base: str) -> str:
    """The URL somebody shares.

    A query parameter on the root rather than a path, because the frontend is a
    single page: `/r/CODE` would need a server route whose only job is to serve
    the same document, and one more thing to remember when the deployment moves.
    """
    return f'{base.rstrip("/")}/?ref={code}'
