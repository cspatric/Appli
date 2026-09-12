"""The interfaces the application depends on.

This module is the Dependency Inversion Principle made concrete: the use case
in ``application/`` imports only from here, never from ``infrastructure/``. The
arrows point inward -- high-level policy owns the interfaces, and the details
(Postgres, httpx, Jinja, pdflatex, Pinecone) implement them.

They are ``Protocol`` rather than base classes on purpose. Structural typing
means an adapter satisfies a port by having the right shape, so no
infrastructure class has to inherit from the domain to be usable by it, and a
test double is a plain object with two methods.

The ports are deliberately narrow, which is the Interface Segregation Principle
at work: reading and writing resumes are two protocols, because the download
route only ever reads and the worker only ever writes. A route that cannot
write cannot corrupt a record by accident.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .models import (
    Created,
    CreditEntry,
    CreditReason,
    EmbeddingResult,
    FetchedPage,
    FidelityFinding,
    Identity,
    JobInsight,
    LoginAttempt,
    ModelUsage,
    ProfileMaterial,
    ProviderAnswer,
    Resume,
    ResumeContent,
    ResumeStatus,
)
from .photos import Photo
from .referrals import ReferralSummary
from .resume_templates import ResumeTemplate
from .retrieval import Chunk, Match


@runtime_checkable
class LlmProvider(Protocol):
    """A model that can answer with an object in a requested shape.

    The interface is small on purpose: the caller picks no provider, knows of no
    key or endpoint, and handles no vendor's particular error. It hands over a
    prompt and a JSON Schema and gets a dictionary back. The chain decides the
    order.
    """

    @property
    def name(self) -> str:
        """Short name, as it appears in the configured chain: claude, nova, gemini."""

    def is_available(self) -> bool:
        """Configured well enough to be worth the attempt?"""

    def structure(
        self, prompt: str, schema: dict[str, Any], system: str | None = None
    ) -> ProviderAnswer:
        """Answer the prompt in the schema's shape, with what it consumed.

        Any failure must raise: that is how the chain knows to move on. An empty
        object counts as a failure too.
        """


@runtime_checkable
class IdentityProvider(Protocol):
    """An OpenID Connect provider this application can sign people in with.

    Two calls, one per leg of the authorization code flow. The port says nothing
    about Google: everything specific to a vendor is configuration behind the
    adapter, which is what makes adding a second provider a matter of settings
    rather than of code.
    """

    @property
    def name(self) -> str:
        """Slug used in URLs and in configuration: google, microsoft, …"""

    @property
    def label(self) -> str:
        """Name shown on the button."""

    def is_available(self) -> bool:
        """Configured well enough to sign somebody in?"""

    def authorization_url(self, attempt: LoginAttempt) -> str:
        """Where to send the browser to start the flow."""

    def exchange(self, code: str, attempt: LoginAttempt) -> Identity:
        """Trade the one-time code for the identity behind it.

        Must raise rather than return a half-trusted identity: everything the
        caller does next assumes this answer was verified.
        """


@runtime_checkable
class LoginAttemptStore(Protocol):
    """Remembers sign-ins this server started, so a callback can be believed.

    Single use is the whole point: a state that is only echoed back proves
    nothing, and one that has to be found and consumed is what makes a forged
    callback fail.
    """

    def issue(self, attempt: LoginAttempt, ttl_seconds: int) -> None: ...

    def consume(self, state: str) -> LoginAttempt | None:
        """Return the attempt and delete it, atomically. ``None`` if unknown."""


@dataclass(frozen=True, slots=True)
class RateLimitVerdict:
    """The answer to "may this caller do this again yet".

    ``retry_after`` is seconds, and it is the reason this is a record rather
    than a boolean: a 429 with no ``Retry-After`` tells a client to guess, and a
    client that guesses retries immediately. ``remaining`` is published on every
    answer, not only the refusals, so a well-behaved caller can slow down before
    it is stopped rather than after.
    """

    allowed: bool
    limit: int
    remaining: int
    retry_after: int


@runtime_checkable
class RateLimiter(Protocol):
    """How many times one caller may do one thing in a window of time.

    A port rather than one class because the honest implementation depends on
    the deployment. One process on a laptop can count in memory; two gunicorn
    workers behind Caddy cannot -- a ceiling counted separately in each is twice
    the ceiling, and a restart is an amnesty. The Redis adapter is the same rule
    with the count kept somewhere both workers can see it.

    ``hit`` records the attempt *and* answers whether it was inside the ceiling,
    in one call. A read followed by a write is two callers racing through the
    same last slot.
    """

    def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitVerdict:
        """Count one attempt against ``key`` and say whether it is allowed."""


@runtime_checkable
class ProfileReader(Protocol):
    """The real material -- what exists and cannot be invented."""

    def for_owner(self, owner: str | None) -> ProfileReader:
        """The same reader, bound to one account.

        Every other method on this protocol answers for whoever the reader is
        bound to. That is not a convenience: these records are somebody's name,
        jobs and plan, and a reader that is not bound to an account is a reader
        that will eventually be asked a question with no owner in it.

        ``None`` means the single account of a deployment with no sign-in — one
        account, not "everybody".
        """

    def header(self, language: str) -> dict[str, str]: ...

    def skills(self) -> dict[str, str]: ...

    def roadmap(self) -> list[dict[str, Any]]:
        """What is being learned, in order, and whether it has been.

        Not part of ``material``: a step on this list may be a skill nobody has
        yet, and a resume may only claim what the profile can back.
        """

    def spoken_languages(self, language: str) -> list[str]:
        """The lines a resume prints: "Inglês — B2", in one language."""

    def languages(self) -> list[dict[str, Any]]:
        """``{name, level}`` per spoken language, names as translation maps.

        The structured read, for the page that edits them. A CEFR level is the
        same string in every language, so it lives beside the translated name
        rather than inside it.
        """

    def material(self, language: str) -> ProfileMaterial: ...

    def raw(self) -> dict[str, Any]:
        """The profile as written on disk, all translations included.

        The fidelity check needs this rather than one resolved language: a
        period translated into another language is not an invention, and only
        the untranslated document can tell the two apart.
        """


#: The parts of a profile that can be edited, and nothing else.
#:
#: A closed set rather than "whatever key you send": the profile is a file this
#: application reads on every generation, and an endpoint that writes arbitrary
#: keys into it is an endpoint that can quietly make it unreadable.
EDITABLE_SECTIONS = (
    'header',
    'skills',
    'languages',
    'experience',
    'education',
    'courses',
    'certificates',
    'projects',
    'roadmap',
)


@runtime_checkable
class ProfileWriter(Protocol):
    """Changing the profile.

    Separate from ``ProfileReader`` for the same reason the resume repository is
    split: everything that generates a resume only reads, and a collaborator that
    cannot write cannot corrupt the one file this application trusts.
    """

    def for_owner(self, owner: str | None) -> ProfileWriter:
        """The same writer, bound to one account. See ``ProfileReader``."""

    def replace_section(self, section: str, content: Any, language: str = 'en') -> None:
        """Overwrite one section, atomically.

        ``language`` says which translation the incoming text is in, so an edit
        made in one language does not erase the others.
        """

    def forget(self, owner: str) -> int:
        """Delete one account's profile entirely, answering how many rows went.

        Takes the owner rather than using the binding: an unbound writer holds
        ``None``, which is a real account in a deployment with no sign-in, and a
        deletion that fell back to it would empty the wrong profile.
        """


@runtime_checkable
class ContentSelector(Protocol):
    """Chooses what goes into the resume for one job posting."""

    def select(
        self,
        job_posting: str,
        language: str,
        notes: str | None = None,
        owner: str | None = None,
        resume_id: int | None = None,
    ) -> ResumeContent:
        """``resume_id`` and ``owner`` are for attribution, not for choosing.

        Nothing about the selection depends on them. They are what lets a token
        count be filed against the resume that spent it and the account that
        will be billed for it, which is the difference between a total and a
        bill.
        """


@runtime_checkable
class FidelityChecker(Protocol):
    """Checks a chosen resume against the profile that must support it."""

    def check(self, content: ResumeContent, owner: str | None = None) -> list[FidelityFinding]:
        """What the resume claims that this account's profile does not support."""

    def drop_covered_gaps(self, content: ResumeContent, owner: str | None = None) -> list[str]:
        """Take out of ``content.gaps`` whatever the profile already names.

        The other direction of the same comparison: ``check`` catches a page
        claiming what the profile cannot support, and this catches a page
        telling somebody to go and learn a thing their profile says they have.
        Mutates the content and returns what it removed.
        """


@runtime_checkable
class DocumentRenderer(Protocol):
    """Turns chosen content into a LaTeX source document."""

    def render(
        self,
        content: ResumeContent,
        language: str,
        template: str | None = None,
        owner: str | None = None,
    ) -> str:
        """The content in one of the layouts, with that account's own header.

        ``owner`` is not decoration: the name, the address and the spoken
        languages come from the profile, and a renderer that read an unbound one
        would print somebody else's contact details on this resume.
        """


@runtime_checkable
class DocumentCompiler(Protocol):
    """Turns a LaTeX source document into a PDF on disk."""

    def is_available(self) -> bool: ...

    def compile(self, latex: str) -> Path: ...

    def find_pdf(self, token: str | None) -> Path | None:
        """The PDF for a past compilation, if it is still on disk."""


@runtime_checkable
class GrantStore(Protocol):
    """Credits a plan owes over time, and the claim that hands one month over.

    The annual plan is one sale that delivers monthly. This is the schedule; the
    ledger is still the only thing that moves a balance.
    """

    def open(self, owner: str, plan: str, credits: int, months: int) -> None:
        """Promise ``credits`` a month for ``months`` more months."""

    def claim_due(self, owner: str) -> list[tuple[str, int]]:
        """Take every month that has come due. Plan and credits, each."""

    def pending(self, owner: str) -> int:
        """How many months are still owed."""

    def forget(self, owner: str) -> int: ...


@runtime_checkable
class PhotoStore(Protocol):
    """The profile photograph, one per account.

    Bytes rather than a URL, and the reasoning is in the migration: a link to a
    provider's avatar host would put that host in the content security policy,
    tell it who is looking at what, and expire.
    """

    def get(self, owner: str | None) -> Photo | None: ...

    def put(self, owner: str | None, photo: Photo, *, keep_chosen: bool = False) -> bool:
        """Store it. ``keep_chosen`` leaves a picture somebody uploaded alone."""

    def forget(self, owner: str | None) -> int: ...


@runtime_checkable
class PageImager(Protocol):
    """Turns page one of a PDF into a picture of itself.

    A separate port from the compiler because it is a separate dependency with a
    separate failure mode: a machine can have TeX and no Poppler, and the page
    that shows a preview has to be able to say which of the two is missing.
    """

    def is_available(self) -> bool: ...

    def to_svg(self, pdf: Path, destination: Path) -> Path: ...


@runtime_checkable
class ResumeWriter(Protocol):
    """Creating and updating resume records."""

    def create(
        self,
        *,
        title: str,
        language: str,
        job_posting: str,
        notes: str | None,
        owner: str | None = None,
        template: str | None = None,
        insight_id: int | None = None,
    ) -> Created:
        """Record the request and return it under both of its names."""

    def update(self, resume_id: int, **fields: Any) -> None: ...

    def mark(self, resume_id: int, status: ResumeStatus, *, error: str | None = None) -> None: ...

    def forget(self, owner: str) -> int:
        """Delete every resume an account owns, returning how many there were.

        For closing an account. Scoped by owner and never global: a deletion
        that can be asked for by a person has to be one it cannot reach anybody
        else's rows with.
        """


@runtime_checkable
class ResumeReader(Protocol):
    """Reading resume records."""

    def find_public(self, public_id: str, *, owner: str | None) -> Resume | None:
        """One resume by the id a client knows it as, scoped to an account.

        The identifier that crosses the boundary, so the scope crosses it too:
        ``owner`` has no default, and an implementation must filter on it rather
        than check afterwards. ``None`` is a scope like any other -- the single
        account of a deployment with no sign-in -- and never "any account".

        A malformed id is nothing rather than an error: a typo in a URL is a
        404, not a 500.
        """

    def find(self, resume_id: int) -> Resume | None:
        """One resume by its internal key, unscoped.

        For callers that already hold the key, which only this server ever does:
        the queue and the hooks it calls. Nothing arriving from a client reaches
        this -- a client knows the public id, and that one is scoped.
        """

    def latest(self, how_many: int = 20, *, owner: str | None = None) -> list[Resume]:
        """The most recent resumes, scoped to an owner when one is given."""

    def for_insight(self, insight_id: int, *, owner: str | None = None) -> Resume | None:
        """A resume already generated from this reading, ignoring failed ones.

        What makes "generate" refuse a second time. Failed rows do not count:
        that is the case where asking again is right, and the credit has already
        gone back.
        """


@runtime_checkable
class ResumeRepository(ResumeReader, ResumeWriter, Protocol):
    """Both halves, for the composition root that wires one object into both."""


@runtime_checkable
class CreditLedger(Protocol):
    """The account behind a person, as a list of movements.

    ``spend`` is the only method that can fail, and it fails rather than going
    negative: a balance that can go below zero is a balance that will, on the
    day two requests arrive together.
    """

    def balance(self, owner: str) -> int: ...

    def grant(self, owner: str, amount: int, reason: CreditReason, note: str = '') -> int:
        """Add credits and return the new balance."""

    def spend(self, owner: str, resume_id: int, amount: int = 1) -> int:
        """Take credits for a generation, or raise ``InsufficientCredits``."""

    def refund(self, owner: str, resume_id: int, note: str = '') -> int:
        """Give back what a failed generation took. Idempotent."""

    def history(self, owner: str, limit: int = 50) -> list[CreditEntry]: ...

    def has_been_welcomed(self, owner: str) -> bool:
        """Whether the sign-up credits were already given to this account."""

    def forget(self, owner: str) -> int:
        """Delete an account's movements, returning how many there were.

        The balance goes with them, which is the point: a closed account has no
        balance. Anything already paid for is gone too, and the person asking
        for this is told so before they are asked to confirm.
        """


@runtime_checkable
class ResumeModelReader(Protocol):
    """The catalogue of layouts a resume can be printed in.

    Narrow on purpose: the renderer only ever needs to turn a code into a file,
    and the page only ever needs the list. Nothing here writes — a layout is
    added by a migration or by an operator, not by the application.
    """

    def all(self) -> list[ResumeTemplate]:
        """Every layout on offer, in the order to draw them."""

    def find(self, code: str | None) -> ResumeTemplate | None:
        """One layout, or ``None`` when the code names nothing offered."""

    def file_for(self, code: str | None) -> str:
        """The template file to render with, falling back to the default."""


@runtime_checkable
class TranslationStore(Protocol):
    """Where a resume's other languages are kept.

    One entry per resume per language, holding the translated content and the
    LaTeX rendered from it. Written after the resume is finished, so a
    translation that fails is a language that is missing rather than a
    generation that broke.
    """

    def save(self, resume_id: int, language: str, content: ResumeContent, latex: str,
             provider: str = '') -> None:
        """Write one translation, replacing whatever that language had."""

    def find(self, resume_id: int, language: str) -> tuple[ResumeContent, str] | None:
        """The content and the LaTeX for one language, or ``None``."""

    def languages(self, resume_id: int) -> list[str]:
        """Which languages this resume has been translated into."""


@runtime_checkable
class InsightStore(Protocol):
    """Where a posting's reading is kept.

    One row per reading, never updated: a second look at the same posting is a
    second row, because the two answers can differ and what matters later is
    what the person was actually shown.
    """

    def record(self, insight: JobInsight) -> JobInsight:
        """Write one reading and return it with the id the database assigned."""

    def find_public(self, public_id: str, *, owner: str | None = None) -> JobInsight | None:
        """One reading by the id a client knows it as. Nothing for a malformed one."""

    def find(self, insight_id: int, *, owner: str | None = None) -> JobInsight | None:
        """One reading. With an ``owner``, only if it belongs to them."""

    def forget(self, owner: str) -> int:
        """Delete an account's readings, returning how many there were."""


@runtime_checkable
class GenerationQueue(Protocol):
    """Runs a generation outside the request that asked for it."""

    def submit(self, resume_id: int) -> None: ...

    def run_now(self, resume_id: int) -> None:
        """Run it on the calling thread, for synchronous and MCP paths."""

@runtime_checkable
class Embedder(Protocol):
    """Turns text into vectors.

    ``kind`` exists because asymmetric models want to know which side they are
    embedding: a stored record and the question being asked of it are encoded
    differently, and passing the wrong one quietly costs accuracy rather than
    raising. Cohere calls them ``search_document`` and ``search_query``; a
    symmetric model can ignore the distinction, which is why it is a hint on the
    port and not two methods.
    """

    @property
    def dimensions(self) -> int:
        """The width of the vectors this produces. The index is created to match."""

    def is_available(self) -> bool:
        """Whether it is configured well enough to be called."""

    def embed(self, texts: Sequence[str], *, kind: str = 'document') -> EmbeddingResult:
        """One vector per text, in the same order, with what it consumed."""


@runtime_checkable
class VectorStore(Protocol):
    """Where vectors live, and what is asked of them.

    ``owner`` is the tenant. Every method takes it and no method can be called
    without it, which is the same reasoning as the owner in the resume
    repository's WHERE clause: scoping that a caller has to remember to apply is
    scoping that leaks the first time somebody forgets.
    """

    def is_available(self) -> bool: ...

    def upsert(self, owner: str | None, chunks: Sequence[Chunk]) -> int:
        """Store or replace these chunks. Returns how many were written."""

    def search(
        self, owner: str | None, vector: Sequence[float], *, limit: int, kind: str | None = None
    ) -> list[Match]:
        """The closest chunks, best first."""

    def forget(self, owner: str | None, ids: Sequence[str]) -> None:
        """Remove these chunks, for a record that no longer exists."""

@runtime_checkable
class StructuredAnswer(Protocol):
    """What a model returned, who returned it, and what it consumed.

    The shape ``ProviderChain.structure`` already answers in. It is written here
    so a use case can name what it needs without importing the adapter that
    provides it.
    """

    # Read-only on purpose: what implements this is a frozen dataclass, and a
    # protocol whose members are plain attributes demands settable ones.
    @property
    def payload(self) -> dict[str, Any]: ...

    @property
    def provider(self) -> str: ...

    @property
    def usage(self) -> ModelUsage | None: ...


@runtime_checkable
class StructuredModel(Protocol):
    """A model that answers in the shape it is given, or does not answer.

    The port five use cases still do without: they name ``ProviderChain``, the
    concrete fallback chain, and ``test_architecture`` records that as debt. It
    is written here for the sixth, which needs nothing the chain's own class
    adds -- a prompt, a schema, an answer -- and paying the debt one file at a
    time is how it gets paid at all.

    ``structure`` raises when no link in the chain could answer. That is part of
    the contract: a caller decides for itself whether a missing answer is fatal
    (the reading) or simply a feature that does not happen this time (the
    questions).
    """

    @property
    def is_available(self) -> bool:
        """Whether anything is configured to answer at all."""

    def structure(self, prompt: str, schema: dict[str, Any]) -> StructuredAnswer:
        """Ask for an object of that shape. Raises when nothing answered."""


@runtime_checkable
class UsageLedger(Protocol):
    """Where a model call's token count is recorded.

    Separate from the credit ledger and it is worth being clear why: that one is
    what the *customer* is charged, in whole credits, and it has to refuse to go
    negative. This one is what the *vendor* charges us, in tokens, and it never
    refuses anything -- it is bookkeeping, and bookkeeping that can fail a
    generation is worse than bookkeeping that is missing a row.
    """

    def record(self, usage: ModelUsage, *, resume_id: int | None = None,
               owner: str | None = None) -> None:
        """Write one call. Must not raise into the caller."""

    def disown(self, owner: str) -> int:
        """Cut an account loose from its calls, returning how many were touched.

        Closing an account deletes what belongs to the person and keeps what
        belongs to the books. These rows are both: they are what a vendor
        charged us, and they name who caused it. Clearing the owner and keeping
        the tokens is the split that satisfies the deletion without making last
        month's costs disagree with themselves.
        """



@runtime_checkable
class PageFetcher(Protocol):
    """Opens a URL and reports the text a reader would see.

    A browser rather than an HTTP client, and that is the whole reason this port
    exists. Job boards render the advert with JavaScript: fetching the document
    for a Greenhouse or Gupy posting returns an empty shell, and the requirements
    only exist after a script has run. Anything that satisfies this protocol has
    to execute the page, which is why the one implementation drives Chromium.

    It reports what loaded and makes no judgement about it. Deciding whether the
    text is a job posting is a separate step with a separate failure -- see
    ``ImportPosting`` -- because a fetcher cannot tell a real advert from a login
    wall, and one that guessed would be guessing in the place where a wrong
    answer is most expensive.
    """

    def is_available(self) -> bool:
        """Whether this deployment can open a link at all.

        Asked before the page offers the field, because a browser is a heavy
        optional dependency and an instance without one should say so rather
        than fail on the first attempt.
        """

    def fetch(self, url: str) -> FetchedPage:
        """Open the URL and come back with its text.

        Must raise ``AddressNotAllowed`` for anything it is not willing to open,
        ``PageUnreachable`` when the page did not come back, and
        ``FetchingUnavailable`` when there is no browser to do it with.
        """


@runtime_checkable
class ReferralStore(Protocol):
    """Codes, attributions and who is owed for them.

    It says who should be paid and never pays: the ledger is the only thing that
    moves a balance, and keeping that in one place is what makes "where did
    these credits come from" answerable from the ledger alone.
    """

    def code_for(self, owner: str) -> str:
        """This account's code, minted on first use."""

    def owner_of(self, code: str) -> str | None: ...

    def attribute(self, *, referred_id: str, code: str) -> str | None:
        """Record who invited this account, once. ``None`` when nobody did.

        Every failure is a normal outcome -- an unknown code, somebody's own
        code, an account already attributed -- and none of them may stop a
        registration that is otherwise fine.
        """

    def claim_reward(self, referred_id: str) -> str | None:
        """Take this account's unpaid referral. ``None`` if there is none left.

        Must be idempotent: the payment poll and the webhook both reach it for
        the same purchase.
        """

    def summary(self, owner: str) -> ReferralSummary: ...


class Mailer(Protocol):
    """Sending one message. The only way anything leaves this server by email.

    Deliberately this small. A template engine, a queue and a bounce webhook are
    all things an email product needs; what this application needs is to put a
    link in front of somebody who has forgotten their password, and a port that
    promised more would have to be honoured by every adapter and every stub.

    ``send`` answers rather than raises, because the two callers want opposite
    things from a failure: a reset that did not go must be reported to the person
    waiting, and a welcome that did not go must not fail a sign-up that worked.
    """

    def is_available(self) -> bool:
        """Whether this deployment can send at all. False is a normal state."""

    def send(self, *, to: str, subject: str, html: str, text: str) -> bool:
        """True when the provider accepted the message."""


class PasswordResetStore(Protocol):
    """One-shot tokens for setting a password without knowing the old one.

    Only the hash of a token is stored, for the same reason a password is
    hashed: the rows are a list of live ways into other people's accounts, and a
    database copy should not be one.
    """

    def open(self, *, user_id: str, token_hash: str, ttl_seconds: int) -> None:
        """Record a request. Any earlier unused one for the account is spent."""

    def claim(self, token_hash: str) -> str | None:
        """Spend a token and answer whose account it was, or ``None``.

        One statement, so two requests arriving with the same token cannot both
        be told yes.
        """

    def forget(self, user_id: str) -> int:
        """Drop every token for an account. Part of closing one."""
