"""The entities the whole application talks about.

Plain dataclasses with no framework, no ORM and no HTTP in sight. They sit at
the centre of the dependency graph: every other layer may import this module,
and this module imports nothing of theirs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any


class ResumeStatus(str, Enum):  # noqa: UP042 - str-valued on purpose, see below
    """Where a generation stands.

    A ``str`` enum rather than ``StrEnum`` so the member compares equal to its
    own value: the status crosses into Postgres, into JSON and into a Pydantic
    ``Literal``, and each of those wants the plain string.
    """

    RUNNING = 'running'
    READY = 'ready'
    FAILED = 'failed'


@dataclass(frozen=True)
class FidelityFinding:
    """Something the resume claims that the profile does not support."""

    field: str
    value: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {'field': self.field, 'value': self.value, 'reason': self.reason}


@dataclass(frozen=True)
class Identity:
    """Who an identity provider says is signing in.

    The key is ``subject``, not the email: an address can change hands, and a
    provider's subject cannot. The email is what a person recognises and what an
    allow list is written against, so both travel together.

    ``email_verified`` is carried rather than assumed. An unverified address is
    the provider declining to say it controls that mailbox, and letting one
    through is how an account gets claimed by somebody who merely typed it.
    """

    issuer: str
    subject: str
    email: str
    email_verified: bool
    name: str

    @property
    def owner_key(self) -> str:
        """Stable identifier for the rows this person owns."""
        return f'{self.issuer}#{self.subject}'

    def as_session(self) -> dict[str, str]:
        """What the signed session cookie carries. No tokens, no claims blob."""
        return {
            'owner': self.owner_key,
            'email': self.email,
            'name': self.name,
            'issuer': self.issuer,
        }


@dataclass(frozen=True)
class LoginAttempt:
    """A sign-in this server started and has not yet seen come back.

    It exists so the callback can prove it belongs to a flow that began here.
    ``state`` answers "did I start this?", ``nonce`` binds the ID token to this
    attempt, and ``verifier`` is the PKCE secret whose hash was published in the
    authorization request.
    """

    state: str
    provider: str
    nonce: str
    verifier: str
    redirect_to: str


class CreditReason(str, Enum):  # noqa: UP042 - str-valued, it crosses into Postgres and JSON
    """Why credits moved.

    Every movement has one, and it is stored rather than inferred. Six months
    after a complaint, "where did my credits go" has to be answerable from the
    ledger alone.
    """

    WELCOME = 'welcome'
    PURCHASE = 'purchase'
    GENERATION = 'generation'
    REFUND = 'refund'
    ADJUSTMENT = 'adjustment'


@dataclass(frozen=True)
class CreditEntry:
    """One movement in an account. Append-only: nothing is ever updated.

    A balance column would be one number to get wrong; a ledger that only grows
    can be added up, argued with, and audited. At this volume the sum is free.
    """

    id: int
    owner: str
    amount: int
    reason: CreditReason
    note: str
    resume_id: int | None
    created_at: str

    @property
    def is_credit(self) -> bool:
        return self.amount > 0

    def as_dict(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'amount': self.amount,
            'reason': self.reason.value,
            'note': self.note,
            'resume_id': self.resume_id,
            'created_at': self.created_at,
        }


@dataclass(frozen=True)
class ProfileMaterial:
    """The real material, in one language, as the prompt receives it.

    ``courses`` and ``certificates`` are separate here and merged on the resume,
    under the one heading a resume has for them. They are different things to
    keep track of -- a course is something attended, a certificate something
    awarded -- and the same thing to a reader of the PDF.
    """

    experience: list[dict[str, Any]] = field(default_factory=list)
    education: list[dict[str, Any]] = field(default_factory=list)
    courses: list[dict[str, Any]] = field(default_factory=list)
    certificates: list[dict[str, Any]] = field(default_factory=list)
    projects: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, list[dict[str, Any]]]:
        return {
            'experience': self.experience,
            'education': self.education,
            # One list for the prompt: the resume has a single section for both,
            # and asking the model to keep a distinction the PDF does not make
            # only gives it a way to get it wrong.
            'certificates': [*self.certificates, *self.courses],
            'projects': self.projects,
        }


@dataclass
class ResumeContent:
    """What the model chose: the resume as data, never as LaTeX.

    ``findings`` and ``provider`` are not the model's output -- they are what the
    application learned while producing it, and they travel with the content so
    the page can show both in the same glance.
    """

    title: str = ''
    summary: str = ''
    skills: list[dict[str, str]] = field(default_factory=list)
    experience: list[dict[str, Any]] = field(default_factory=list)
    projects: list[dict[str, Any]] = field(default_factory=list)
    education: list[dict[str, str]] = field(default_factory=list)
    certificates: list[dict[str, str]] = field(default_factory=list)
    rationale: str = ''

    provider: str = ''
    findings: list[FidelityFinding] = field(default_factory=list)

    @classmethod
    def from_model_output(cls, payload: dict[str, Any]) -> ResumeContent:
        """Build from the object a provider returned, ignoring extra keys."""
        return cls(
            title=str(payload.get('title') or ''),
            summary=str(payload.get('summary') or ''),
            skills=list(payload.get('skills') or []),
            experience=list(payload.get('experience') or []),
            projects=list(payload.get('projects') or []),
            education=list(payload.get('education') or []),
            certificates=list(payload.get('certificates') or []),
            rationale=str(payload.get('rationale') or ''),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            'title': self.title,
            'summary': self.summary,
            'skills': self.skills,
            'experience': self.experience,
            'projects': self.projects,
            'education': self.education,
            'certificates': self.certificates,
            'rationale': self.rationale,
            'provider': self.provider,
            'findings': [finding.as_dict() for finding in self.findings],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ResumeContent:
        """Rebuild a stored content blob, findings and provider included."""
        content = cls.from_model_output(payload)
        content.provider = str(payload.get('provider') or '')
        content.findings = [
            FidelityFinding(
                field=str(raw.get('field') or ''),
                value=str(raw.get('value') or ''),
                reason=str(raw.get('reason') or ''),
            )
            for raw in payload.get('findings') or []
        ]

        return content


@dataclass
class Resume:
    """One generation: the posting that asked for it and everything it produced."""

    id: int
    #: Which signed-in identity owns this row. ``None`` for resumes created
    #: while authentication was switched off.
    owner: str | None
    title: str
    language: str
    status: ResumeStatus
    job_posting: str
    notes: str | None
    content: ResumeContent
    latex: str
    token: str | None
    error: str | None
    created_at: str
    updated_at: str

    @property
    def is_running(self) -> bool:
        return self.status is ResumeStatus.RUNNING

    def is_orphaned(self, timeout_seconds: int) -> bool:
        """Stuck in ``running`` long past the point anything could still finish it.

        A restart drops the thread that was working. With nobody left to write
        the outcome the record would sit in ``running`` forever and the page
        would wait on work that no longer exists. Past the maximum, silence is
        the answer.
        """
        if not self.is_running:
            return False

        try:
            last_seen = datetime.fromisoformat(self.updated_at)
        except ValueError:
            return False

        return (datetime.now(UTC) - last_seen).total_seconds() >= timeout_seconds

    @property
    def created_display(self) -> str:
        """Creation time in the timezone of whoever is looking at the page."""
        try:
            return datetime.fromisoformat(self.created_at).astimezone().strftime('%d/%m/%Y %H:%M')
        except ValueError:
            return self.created_at

@dataclass(frozen=True)
class ModelUsage:
    """What one call to one model consumed.

    Tokens and milliseconds, never money. The rate belongs to a price table that
    an operator can correct; a cost baked in here would be a number that was
    right on the day it was written and wrong from then on.

    ``attempt`` is which pass of the selection graph's retry cycle this was.
    Anything above 1 is a call the fidelity check caused, which is the only way
    to answer whether that cycle pays for itself.
    """

    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    purpose: str = 'selection'
    attempt: int = 1
    ok: bool = True

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class ProviderAnswer:
    """One provider's answer, with what it cost to get.

    The usage travels *with* the payload rather than being asked for afterwards.
    A provider that remembered its last call on itself would be a shared object
    with mutable state, and the generating thread and a request thread reach the
    same one.
    """

    payload: dict[str, Any]
    usage: ModelUsage


@dataclass(frozen=True)
class EmbeddingResult:
    """Vectors, and what producing them consumed.

    The usage is returned rather than recorded, and that direction is the point.
    The embedder is the only thing that knows the token count; the only thing
    that knows *whose* generation asked for it is the caller. Having the
    embedder write the row made every embedding land with no account against it,
    so a per-account bill counted the model call and silently missed the
    retrieval that fed it.

    A list, not one entry: a batch above the vendor's limit is several calls.
    """

    vectors: list[list[float]]
    usage: list[ModelUsage] = field(default_factory=list)
