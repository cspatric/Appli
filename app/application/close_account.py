"""Closing an account: what goes, what stays, and why.

A person asking to be deleted is asking for the rows that are about them. Not
every row that mentions them is one of those, and the difference decides this
use case:

**Their resumes go.** Job postings they pasted, the content a model chose for
them, the LaTeX. This is the most personal material in the database and none of
it is anybody else's record.

**Their ledger goes.** Movements, and with them the balance. Credits already
bought are lost, which is a real consequence and the reason the page says so
before asking anyone to confirm.

**Their purchases go.** A settled purchase has already put its credits in the
ledger; both sides leave together, or a name and an email stay behind attached
to an account that no longer exists.

**Their posting readings go.** Each one quotes a posting they pasted and scores
their profile against it. That is the same kind of row as a resume, and it goes
the same way.

**Their model calls are disowned, not deleted.** These rows are two things at
once: what a vendor charged this deployment, and who caused it. Deleting them
would make last month's costs disagree with themselves; keeping the owner would
keep a person on file. Clearing the owner and keeping the tokens is the split
that answers both.

**Any unspent password-reset link stops working.** Not counted, because it is
not a record of anything a person did — it is a door, and the deletion is the
moment to shut it.

**Their profile goes.** It did not, once, and the reason was that there was one
profile per deployment: it belonged to the deployment rather than to whoever was
signed in. That stopped being true when the profile tables grew an owner, and
what is left is a name, an address, a telephone number, every employer and a
study plan — the most identifying rows in the database, and exactly what a
person asking to be deleted means.

The order matters on failure, not on success: resumes first, because they are
the rows a person would most want gone, and each step is its own statement, so a
failure halfway through leaves less behind rather than more.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

from ..domain.ports import (
    CreditLedger,
    InsightStore,
    ProfileWriter,
    ResumeRepository,
    UsageLedger,
)

log = logging.getLogger(__name__)


class PurchaseStore(Protocol):
    """The half of the purchase store this use case needs."""

    def forget(self, owner: str) -> int: ...


class PhotoBin(Protocol):
    """The half of the photo store this use case needs.

    The photograph is the one piece of an account that is a picture of a person,
    and `profile_photo` has no foreign key to `users` -- the owner key is not
    always a row there. So it is deleted here, explicitly, rather than left to a
    cascade that does not exist.
    """

    def forget(self, owner: str | None) -> int: ...


class GrantBin(Protocol):
    """The half of the grant schedule this use case needs.

    A closed account must not keep a promise of credits: the row points at a
    `users` id that is about to stop meaning anybody, and a schedule that
    outlives its owner is a monthly grant looking for somewhere to go.
    """

    def forget(self, owner: str) -> int: ...


class ResetStore(Protocol):
    """The half of the password-reset store this use case needs.

    The rows cascade with the `users` row, and closing an account does not
    delete that row — the address stays claimed. So an unspent reset link would
    outlive the deletion: a live way into an account whose data is gone.
    """

    def forget(self, user_id: str) -> int: ...


@dataclass(frozen=True)
class ClosedAccount:
    """What the closing actually did, counted."""

    resumes: int
    credit_entries: int
    purchases: int
    model_calls: int
    insights: int = 0
    profile_rows: int = 0
    photos: int = 0
    grants: int = 0


class CloseAccount:
    """Deletes everything an account owns."""

    def __init__(
        self,
        repository: ResumeRepository,
        ledger: CreditLedger,
        purchases: PurchaseStore,
        usage: UsageLedger,
        insights: InsightStore,
        profile: ProfileWriter,
        resets: ResetStore,
        photos: PhotoBin,
        grants: GrantBin,
    ) -> None:
        self._repository = repository
        self._ledger = ledger
        self._purchases = purchases
        self._usage = usage
        self._insights = insights
        self._profile = profile
        self._resets = resets
        self._photos = photos
        self._grants = grants

    def __call__(self, owner: str) -> ClosedAccount:
        closed = ClosedAccount(
            resumes=self._repository.forget(owner),
            credit_entries=self._ledger.forget(owner),
            purchases=self._purchases.forget(owner),
            model_calls=self._usage.disown(owner),
            insights=self._insights.forget(owner),
            profile_rows=self._profile.forget(owner),
            photos=self._photos.forget(owner),
            grants=self._grants.forget(owner),
        )
        self._resets.forget(owner)

        # Logged without the owner: the point of the request was to stop having
        # that string on file, and a log line is a file.
        log.info(
            'Closed an account: %s resumes, %s ledger rows, %s purchases, %s readings,'
            ' %s calls disowned, %s profile rows, %s photos',
            closed.resumes, closed.credit_entries, closed.purchases, closed.insights,
            closed.model_calls, closed.profile_rows, closed.photos,
        )

        return closed
