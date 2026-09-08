"""The interfaces the application depends on.

This module is the Dependency Inversion Principle made concrete: the use case
in ``application/`` imports only from here, never from ``infrastructure/``. The
arrows point inward -- high-level policy owns the interfaces, and the details
(Postgres, httpx, Jinja, pdflatex, threads) implement them.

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

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from .models import (
    CreditEntry,
    CreditReason,
    FidelityFinding,
    Identity,
    LoginAttempt,
    ProfileMaterial,
    Resume,
    ResumeContent,
    ResumeStatus,
)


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

    def structure(self, prompt: str, schema: dict[str, Any], system: str | None = None) -> dict[str, Any]:
        """Answer the prompt in the schema's shape.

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


@runtime_checkable
class ProfileReader(Protocol):
    """The real material -- what exists and cannot be invented."""

    def header(self, language: str) -> dict[str, str]: ...

    def skills(self) -> dict[str, str]: ...

    def spoken_languages(self, language: str) -> list[str]: ...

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
)


@runtime_checkable
class ProfileWriter(Protocol):
    """Changing the profile.

    Separate from ``ProfileReader`` for the same reason the resume repository is
    split: everything that generates a resume only reads, and a collaborator that
    cannot write cannot corrupt the one file this application trusts.
    """

    def replace_section(self, section: str, content: Any, language: str = 'en') -> None:
        """Overwrite one section, atomically.

        ``language`` says which translation the incoming text is in, so an edit
        made in one language does not erase the others.
        """


@runtime_checkable
class ContentSelector(Protocol):
    """Chooses what goes into the resume for one job posting."""

    def select(self, job_posting: str, language: str, notes: str | None = None) -> ResumeContent: ...


@runtime_checkable
class FidelityChecker(Protocol):
    """Checks a chosen resume against the profile that must support it."""

    def check(self, content: ResumeContent) -> list[FidelityFinding]: ...


@runtime_checkable
class DocumentRenderer(Protocol):
    """Turns chosen content into a LaTeX source document."""

    def render(self, content: ResumeContent, language: str) -> str: ...


@runtime_checkable
class DocumentCompiler(Protocol):
    """Turns a LaTeX source document into a PDF on disk."""

    def is_available(self) -> bool: ...

    def compile(self, latex: str) -> Path: ...

    def find_pdf(self, token: str | None) -> Path | None:
        """The PDF for a past compilation, if it is still on disk."""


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
    ) -> int: ...

    def update(self, resume_id: int, **fields: Any) -> None: ...

    def mark(self, resume_id: int, status: ResumeStatus, *, error: str | None = None) -> None: ...


@runtime_checkable
class ResumeReader(Protocol):
    """Reading resume records."""

    def find(self, resume_id: int, *, owner: str | None = None) -> Resume | None:
        """One resume. With an ``owner``, only if it belongs to them."""

    def latest(self, how_many: int = 20, *, owner: str | None = None) -> list[Resume]:
        """The most recent resumes, scoped to an owner when one is given."""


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


@runtime_checkable
class GenerationQueue(Protocol):
    """Runs a generation outside the request that asked for it."""

    def submit(self, resume_id: int) -> None: ...

    def run_now(self, resume_id: int) -> None:
        """Run it on the calling thread, for synchronous and MCP paths."""
