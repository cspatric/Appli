"""Request and response models.

These are Pydantic models for the same reason FastAPI uses them: one declaration
serves both jobs. They validate what comes in, and they generate the JSON Schema
that goes into the OpenAPI document -- so the published contract and the enforced
contract cannot drift apart, which is exactly what happens to a spec written by
hand in a separate file.

They are also the boundary of this layer. Domain entities never reach the wire:
these models are what the HTTP surface promises, and it can stay stable while
``domain/models.py`` changes shape.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ...domain.models import Resume, ResumeContent

Language = Literal['pt', 'en', 'es']
Status = Literal['running', 'ready', 'failed']


class GenerationRequest(BaseModel):
    """A resume to generate for one job posting."""

    job_posting: str = Field(
        min_length=40,
        max_length=12000,
        description='The full text of the job posting, pasted as it is.',
        examples=['Senior Backend Engineer (Python)\n\nFastAPI, PostgreSQL, Docker, AWS…'],
    )
    language: Language = Field(default='en', description='Language the resume is written in.')
    notes: str | None = Field(
        default=None,
        max_length=2000,
        description='An extra instruction from the person applying.',
        examples=['Lean on the observability work.'],
    )


class FidelityFindingModel(BaseModel):
    """Something the resume claims that the profile does not support."""

    field: str = Field(description='Path of the offending field, e.g. `skills[3].technologies`.')
    value: str = Field(description='What the model wrote there.')
    reason: str = Field(description='Why the profile does not support it.')


class ResumeContentModel(BaseModel):
    """The resume as data: what the model chose, and what the check found."""

    title: str = ''
    summary: str = ''
    skills: list[dict[str, str]] = Field(default_factory=list)
    experience: list[dict[str, Any]] = Field(default_factory=list)
    projects: list[dict[str, Any]] = Field(default_factory=list)
    education: list[dict[str, str]] = Field(default_factory=list)
    certificates: list[dict[str, str]] = Field(default_factory=list)
    rationale: str = Field(default='', description='Why the model prioritised what it did.')
    provider: str = Field(default='', description='Which model produced this content.')
    findings: list[FidelityFindingModel] = Field(
        default_factory=list,
        description='Empty when everything in the resume is backed by the profile.',
    )

    @classmethod
    def of(cls, content: ResumeContent) -> ResumeContentModel:
        return cls.model_validate(content.as_dict())


class GenerationAccepted(BaseModel):
    """The request was recorded. Generation happens outside it."""

    id: int
    status: Status = Field(description='`running` in background mode, already settled in synchronous mode.')
    error: str | None = None


class ResumeState(BaseModel):
    """Where a generation stands. What the page polls."""

    id: int
    status: Status
    title: str
    error: str | None = None
    latex: str | None = Field(default=None, description='Null while the generation is still running.')
    content: ResumeContentModel | None = Field(default=None, description='Null while still running.')

    @classmethod
    def of(cls, resume: Resume) -> ResumeState:
        running = resume.is_running

        return cls(
            id=resume.id,
            status=resume.status.value,
            title=resume.title,
            error=resume.error,
            latex=None if running else resume.latex,
            content=None if running else ResumeContentModel.of(resume.content),
        )


class ResumeDetail(BaseModel):
    """A whole generation, the posting that asked for it included."""

    id: int
    status: Status
    title: str
    language: Language
    job_posting: str
    notes: str | None = None
    latex: str
    content: ResumeContentModel
    error: str | None = None

    @classmethod
    def of(cls, resume: Resume) -> ResumeDetail:
        return cls(
            id=resume.id,
            status=resume.status.value,
            title=resume.title,
            language=resume.language,  # type: ignore[arg-type]
            job_posting=resume.job_posting,
            notes=resume.notes,
            latex=resume.latex,
            content=ResumeContentModel.of(resume.content),
            error=resume.error,
        )


class ResumeSummary(BaseModel):
    """One line in the history list."""

    id: int
    title: str
    language: str
    status: Status
    created_at: str = Field(description="Formatted in the reader's timezone.")
    findings: int = Field(description='How many claims do not line up with the profile.')

    @classmethod
    def of(cls, resume: Resume) -> ResumeSummary:
        return cls(
            id=resume.id,
            title=resume.title,
            language=resume.language,
            status=resume.status.value,
            created_at=resume.created_display,
            findings=len(resume.content.findings),
        )


class ResumeList(BaseModel):
    """The history, newest first."""

    count: int
    resumes: list[ResumeSummary]


class ProfileEntry(BaseModel):
    """One job, degree, course or certificate, as the profile holds it."""

    id: int | None = Field(default=None, description='Absent on a record being created.')
    title: str
    organization: str
    period: str
    description: str = ''
    tags: list[str] = Field(default_factory=list)


class ProfileProject(BaseModel):
    """One project."""

    id: int | None = None
    title: str
    description: str = ''
    technologies: list[str] = Field(default_factory=list)
    date: str = ''
    link: str = ''


class ProfileOverview(BaseModel):
    """What exists in the profile and may enter a resume.

    Structured rather than pre-formatted. It was a list of strings like
    "Acme — Engineer (Mar 2025)", which reads fine in a log and gives a page
    nothing to lay out: the frontend would have had to parse the sentence back
    apart to show a period next to a title.
    """

    header: dict[str, str]
    skills: dict[str, str]
    experience: list[ProfileEntry] = Field(default_factory=list)
    education: list[ProfileEntry] = Field(default_factory=list)
    courses: list[ProfileEntry] = Field(default_factory=list)
    certificates: list[ProfileEntry] = Field(default_factory=list)
    projects: list[ProfileProject] = Field(default_factory=list)
    compiler_available: bool = Field(description='False when this machine has no LaTeX installed.')


class SignInProviderModel(BaseModel):
    """One configured sign-in option."""

    name: str = Field(description='Slug used in the URLs, e.g. `google`.')
    label: str = Field(description='What the button says.')
    login_url: str = Field(description='Where to send the browser to start the flow.')


class AuthProviderList(BaseModel):
    """The sign-in options this deployment offers."""

    enabled: bool = Field(description='False when no provider is configured and every route is open.')
    providers: list[SignInProviderModel] = Field(default_factory=list)


class SessionResponse(BaseModel):
    """The caller's session."""

    enabled: bool = Field(default=True, description='Whether this deployment requires signing in at all.')
    authenticated: bool
    email: str | None = None
    name: str | None = None


class SkillFamily(BaseModel):
    """One family and the technologies in it, comma separated."""

    label: str
    technologies: str = ''


class ProfileSectionUpdate(BaseModel):
    """A whole section of the profile, as it should be from now on.

    Sections are replaced rather than patched item by item. An edit form holds
    the whole list anyway, and sending it back whole is what lets a row be
    added, reordered and removed in one request that either happens or does not.

    Records that carry an `id` are updated and keep it; records without one are
    created; records that are no longer in the list are deleted.
    """

    header: dict[str, str] | None = None
    skills: list[SkillFamily] | None = None
    languages: dict[str, list[str]] | None = None
    entries: list[ProfileEntry] | None = Field(
        default=None,
        description='For experience, education, courses and certificates.',
    )
    projects: list[ProfileProject] | None = None


class SavedSection(BaseModel):
    """What a section holds after being saved."""

    section: str
    saved: int = Field(description='How many records the section now has.')


class PlanModel(BaseModel):
    """One thing a person can buy."""

    code: str
    name: str
    credits: int
    price_cents: int = Field(description='In cents of BRL. Zero for the free plan.')
    price_per_resume_cents: float = Field(description='What one resume works out to on this plan.')
    blurb: str
    recurring: bool = Field(description='Charged again every month.')
    highlighted: bool = Field(description='The one the page points at.')


class PlanList(BaseModel):
    """The catalogue, and what a generation costs."""

    plans: list[PlanModel]
    credits_per_resume: int
    currency: str = 'BRL'


class CreditEntryModel(BaseModel):
    """One movement in an account."""

    id: int
    amount: int = Field(description='Negative for a generation, positive for anything that adds.')
    reason: Literal['welcome', 'purchase', 'generation', 'refund', 'adjustment']
    note: str = ''
    resume_id: int | None = None
    created_at: str


class CreditBalance(BaseModel):
    """What an account has, and how it got there."""

    enabled: bool = Field(description='False when generations are not metered at all.')
    balance: int | None = Field(default=None, description='Null when metering is off.')
    credits_per_resume: int
    history: list[CreditEntryModel] = Field(default_factory=list)


class PurchaseRequest(BaseModel):
    """An intent to buy a plan."""

    plan: str = Field(description='The plan code, from /api/plans.')


class PurchaseResult(BaseModel):
    """What happened to a purchase."""

    plan: str
    credits: int
    balance: int
    status: Literal['fulfilled', 'awaiting_payment'] = Field(
        description='`awaiting_payment` whenever a real payment provider is configured.',
    )
    checkout_url: str = Field(default='', description='Where to send the browser to pay.')
    message: str = ''


class CheckoutRequest(BaseModel):
    """Buying a plan, with the details the provider scores."""

    plan: str = Field(description='The plan code, from /api/plans.')
    method: Literal['pix', 'card'] = Field(
        default='pix',
        description='`pix` is charged here; `card` opens the provider\'s hosted page.',
    )
    name: str = Field(default='', max_length=120)
    email: str = Field(default='', max_length=200, description='Defaults to the signed-in address.')
    phone: str = Field(default='', max_length=30)
    document: str = Field(default='', max_length=20, description='CPF. Pix asks for it.')


class CheckoutResponse(BaseModel):
    """What the buyer has to do next."""

    purchase_id: int
    plan: str
    credits: int
    cents: int
    method: Literal['pix', 'card']
    status: Literal['pix_pending', 'redirect', 'fulfilled']

    pix_qrcode: str = Field(default='', description='Base64 PNG of the QR code.')
    pix_code: str = Field(default='', description='The copy-and-paste string.')
    pix_expires_at: str = ''
    order_id: str = ''

    checkout_url: str = Field(default='', description='Where to send the browser for a card.')
    message: str = ''


class CheckoutStatus(BaseModel):
    """Where a purchase stands. What the page polls while a Pix is open."""

    status: Literal['paid', 'awaiting_payment', 'unknown']
    balance: int | None = None


class ErrorResponse(BaseModel):
    """Every failure on this API has this shape."""

    error: str = Field(description='A sentence meant for a person to read.')
