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

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ...domain.documents import is_document
from ...domain.models import CreditReason, ImportedPosting, JobInsight, Resume, ResumeContent
from ...domain.payments import DOCUMENT_SHAPE, NAME, PHONE_DIGITS, canonical
from ...domain.payments import EMAIL as EMAIL_SHAPE
from ...domain.resume_templates import DEFAULT_TEMPLATE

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
    template: str = Field(
        default=DEFAULT_TEMPLATE,
        description='Which layout to print it in. See `GET /api/templates`.',
        examples=['classic'],
    )
    insight_id: str | None = Field(
        default=None,
        description=(
            'UUID of the reading this posting was shown with, from '
            '`POST /api/postings/reading`. Optional, and recorded on the resume when given.'
        ),
    )


class ResumeTemplateModel(BaseModel):
    """One layout on offer."""

    code: str
    name: str
    blurb: str = Field(description='One line: what the layout is for.')
    preview: str = Field(description='Which shape the picker sketches: centered, dense, accent.')


class TemplateList(BaseModel):
    """The layouts this deployment can print."""

    default: str
    templates: list[ResumeTemplateModel] = Field(default_factory=list)


class PostingImportRequest(BaseModel):
    """A link to open, so its posting can be read out of the page."""

    link: str = Field(
        min_length=4,
        max_length=2000,
        description=(
            'The address of one job posting. `https://` is assumed when no scheme is '
            'given. Only http and https on their standard ports, and only hosts that '
            'resolve to the public internet -- see `AddressNotAllowed`.'
        ),
        examples=['https://boards.greenhouse.io/acme/jobs/4123456'],
    )
    language: Language = Field(
        default='en', description='Language the refusal reason is written in.'
    )


class ImportedPostingModel(BaseModel):
    """One job posting, lifted out of the page it was published on."""

    link: str = Field(description='The address that was opened, normalised.')
    final_url: str = Field(description='Where it ended up, after any redirects.')
    title: str = Field(description='The role, as the posting names it.')
    company: str = Field(description='The hiring company, when the page says.')
    job_posting: str = Field(
        description=(
            'The advert, copied out of the page with its navigation and banners removed. '
            'This is what to send back as `job_posting` when generating -- it is editable '
            'first, because the page it came from is not under anybody\'s control.'
        )
    )
    provider: str = Field(default='', description='Which model read the page.')

    @classmethod
    def of(cls, imported: ImportedPosting) -> ImportedPostingModel:
        return cls(
            link=imported.link,
            final_url=imported.final_url,
            title=imported.title,
            company=imported.company,
            job_posting=imported.job_posting,
            provider=imported.provider,
        )


class PostingReadingRequest(BaseModel):
    """A posting to read before deciding whether to spend a credit on it."""

    job_posting: str = Field(
        min_length=40,
        max_length=12000,
        description='The full text of the posting, pasted as it is.',
    )
    link: str = Field(
        default='',
        max_length=500,
        description='Where the posting was found. Kept with the reading; never fetched.',
    )
    language: Language = Field(default='en', description='Language to answer in.')


class ProfileQuestion(BaseModel):
    """One thing the posting asks for that the profile does not mention.

    Asked before the résumé is written, and answered into the profile: a yes
    puts `skill` where every other fact about this person lives, which is the
    only place the generator may take a claim from.
    """

    skill: str = Field(description='The thing itself, named as the posting names it.')
    question: str = Field(description='One sentence, answerable yes or no, in the language asked for.')
    family: str = Field(
        default='',
        description='Which group of skills it would join in the profile. Empty when the model did not say.',
    )


class ProfileQuestionsRequest(BaseModel):
    """A posting to compare against the profile, before generating from it."""

    job_posting: str = Field(
        min_length=40,
        max_length=12000,
        description='The full text of the posting, as it will be sent to generate.',
    )
    language: Language = Field(default='en', description='Language the questions are written in.')


class ProfileQuestions(BaseModel):
    """What to ask, or nothing.

    An empty list is a complete answer and the common one: it means the profile
    already covers what this posting names, and the generator has everything it
    needs. It is also what comes back when no small model is configured, so a
    deployment without one simply never asks.
    """

    questions: list[ProfileQuestion] = Field(default_factory=list)


class SkillGap(BaseModel):
    """Something the posting asks for that the profile does not show.

    The reason is the useful half. A list of missing words is a list anybody
    could write; what earns its place on the page is why *this* one is worth
    learning for *this* profile — what it builds on and what it opens.
    """

    skill: str
    why: str = Field(default='', description='Empty when the model did not say.')
    kind: str = Field(
        default='skill',
        description=(
            'What kind of thing it is, which decides whether a roadmap can honestly '
            'offer a step for it. `skill` can be learned and shown; `credential` is a '
            "certification or a degree, earned on somebody else's schedule; `exposure` "
            'is time or a setting -- years of seniority, an industry, "startup '
            'experience". Defaults to `skill`, which is the forgiving direction: a '
            'skill drawn as a credential is something somebody could have done and was '
            'told not to bother with.'
        ),
    )


class MatchPart(BaseModel):
    """One of the four things the headline match is weighed out of.

    The score on its own was a number with no handle -- 30% says how far away
    without saying from what, or which part of it is worth doing something
    about. Split, the same evidence says the skills are there and the seniority
    is short, which is a different message.
    """

    part: str = Field(description='`skills`, `experience`, `profile` or `edge`.')
    score: int = Field(ge=0, le=10, description='0 to 10 for that part alone.')
    note: str = Field(default='', description='At most a dozen words on why that number.')


class InsightReading(BaseModel):
    """One reading's prose, in one language."""

    summary: str = ''
    seniority: str = ''
    arrangement: str = ''


class JobInsightModel(BaseModel):
    """What a cheap model read out of a posting, and how it scored the fit.

    None of it reaches the resume. The generator gets the posting text, as it
    always did, and can still only claim what the profile backs — so a role this
    reading calls a good match is not a role the resume may say was held.
    """

    id: str = Field(description='UUID. Send it back as `insight_id` when generating.')
    title: str
    company: str = ''
    summary: str = ''
    seniority: str = ''
    arrangement: str = Field(default='', description='Remote, hybrid or on-site, when stated.')
    pay_low: float = Field(default=0, description='0 when there was nothing to state or estimate.')
    pay_high: float = 0
    pay_currency: str = ''
    pay_period: str = Field(default='', description='month, year or hour.')
    pay_is_stated: bool = Field(
        default=False,
        description=(
            'True when the posting itself gives the numbers; false when they are the '
            "model's estimate of the market rate. The page has to say which."
        ),
    )
    provider: str = Field(default='', description='Which model answered.')
    language: str = Field(
        default='en',
        description=(
            'Which language the reading was written in. Every other entry of `readings` '
            'is a translation of it, made afterwards by a cheaper model.'
        ),
    )
    readings: dict[str, InsightReading] = Field(
        default_factory=dict,
        description=(
            'The same reading in each interface language, keyed by `pt`, `en`, `es`. One '
            'of them — the one `language` names — is what the model wrote; the others are '
            'translations of it, bought separately and cheaply, so a language that could '
            'not be translated is simply absent. Fall back to the flat fields when a code '
            'is missing: that is what a reading made before any of this existed has.'
        ),
    )
    link: str = ''
    created_at: str = ''

    @classmethod
    def of(cls, insight: JobInsight) -> JobInsightModel:
        return cls(
            id=insight.public_id,
            title=insight.title,
            company=insight.company,
            readings={
                code: InsightReading.model_validate(reading)
                for code, reading in (insight.readings or {}).items()
            },
            summary=insight.summary,
            seniority=insight.seniority,
            arrangement=insight.arrangement,
            pay_low=insight.pay_low,
            pay_high=insight.pay_high,
            pay_currency=insight.pay_currency,
            pay_period=insight.pay_period,
            pay_is_stated=insight.pay_is_stated,
            provider=insight.provider,
            language=insight.language,
            link=insight.link,
            created_at=insight.created_at,
        )


class FidelityFindingModel(BaseModel):
    """Something the resume claims that the profile does not support."""

    field: str = Field(description='Path of the offending field, e.g. `skills[3].technologies`.')
    value: str = Field(description='What the model wrote there.')
    reason: str = Field(description='Why the profile does not support it.')


class ResumeAnnotation(BaseModel):
    """Why one part of the finished resume reads the way it does.

    Commentary, not content: it makes no claim about the candidate, which is why
    the fidelity check leaves it alone. It is shown beside the PDF, next to the
    section it is about.
    """

    section: str = Field(description='summary, skills, experience, projects, education…')
    anchor: str = Field(default='', description='A short quote from that section, to point at.')
    keywords: list[str] = Field(default_factory=list, description="The posting's own words this answers.")
    note: str


class ResumeTip(BaseModel):
    """One card of the FAQ printed above the finished page.

    A question the candidate would ask before sending this application, and the
    answer. Both halves always: the parser drops a pair with either side
    missing, because a heading with nothing under it reads as a card that
    failed to load.
    """

    question: str = Field(description='As the candidate would ask it, short enough to be a heading.')
    answer: str = Field(description='Two or three sentences, naming something from this profile or posting.')


class CoverageArea(BaseModel):
    """One axis of the radar: what the posting asks, and what the profile shows.

    Two numbers rather than one because the useful picture is where they differ.
    A single "fit per area" score would be the match score cut into pieces, and
    a chart of it says nothing the number above it did not.

    It rides on the generated content rather than on the cheap posting reading,
    and that is a pricing decision: the reading runs on every keystroke of a
    pasted advert, and six scored areas on each of those is a bill nobody agreed
    to. This is produced by the call a credit pays for.
    """

    area: str = Field(description="The area, at most three words, in the resume's language.")
    required: int = Field(default=0, ge=0, le=10, description='How hard the posting leans on it.')
    covered: int = Field(default=0, ge=0, le=10, description='How much the profile shows of it.')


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
    annotations: list[ResumeAnnotation] = Field(
        default_factory=list,
        description='Why each part reads the way it does, shown beside the page it is about.',
    )
    match_score: int = Field(
        default=0, ge=0, le=10,
        description=(
            'How the profile fits this posting, 0 to 10. It used to come back from the '
            'cheap posting reading; it is decided by the generation now, because judging '
            'a candidate needs their profile in the prompt and that call runs for free '
            'on every keystroke of a pasted advert.'
        ),
    )
    match_summary: str = Field(default='', description='One sentence on why that score.')
    match_parts: list[MatchPart] = Field(
        default_factory=list,
        description=(
            'The four parts `match_score` is weighed out of: skills, experience, '
            'profile and the posting\'s own nice-to-haves. The weights live on the '
            'server and are not equal -- what somebody can change decides most of the '
            'number, and the nice-to-haves move it least. Empty on a résumé generated '
            'before this existed, where `match_score` is the number the model gave.'
        ),
    )
    strengths: list[str] = Field(
        default_factory=list,
        description='Up to four things the profile already covers that this posting asks for.',
    )
    gaps: list[SkillGap] = Field(
        default_factory=list,
        description='What the posting asks for that the profile does not show, and why it is worth closing.',
    )
    coverage: list[CoverageArea] = Field(
        default_factory=list,
        description=(
            'Four to six areas, each scored for what the posting asks and what the '
            'profile shows, drawn as a radar under the finished page. Empty on a resume '
            'generated before this existed, and on one where the model gave fewer than '
            'three usable areas — the page draws no chart rather than a triangle '
            'pretending to be a reading.'
        ),
    )
    odds: int = Field(
        default=0,
        ge=0,
        le=100,
        description=(
            'The chance, out of a hundred, that this application is called for an '
            'interview — the sentence above the résumé. A different judgement from '
            '`match_score`, which is about how well the page answers the advert: this '
            'one weighs the pile it lands on. Zero on a resume generated before this '
            'existed, and the page then says nothing rather than "0%".'
        ),
    )
    tips: list[ResumeTip] = Field(
        default_factory=list,
        description=(
            'Four to six questions this candidate would ask before applying, answered. '
            'Drawn as a two-column FAQ over the page. Empty on a resume generated '
            'before this existed.'
        ),
    )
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

    id: str = Field(description='UUID. Poll /api/resumes/{id}/state with it.')
    status: Status = Field(description='`running` in background mode, already settled in synchronous mode.')
    error: str | None = None


class ResumeState(BaseModel):
    """Where a generation stands. What the page polls."""

    id: str = Field(
        description='UUID. The internal key is never published: a sequential id in a '
                    'URL invites walking the range and publishes how many exist.',
    )
    status: Status
    title: str
    error: str | None = None
    latex: str | None = Field(default=None, description='Null while the generation is still running.')
    content: ResumeContentModel | None = Field(default=None, description='Null while still running.')

    @classmethod
    def of(cls, resume: Resume) -> ResumeState:
        running = resume.is_running

        return cls(
            id=resume.public_id,
            status=resume.status.value,
            title=resume.title,
            error=resume.error,
            latex=None if running else resume.latex,
            content=None if running else ResumeContentModel.of(resume.content),
        )


class ResumeDetail(BaseModel):
    """A whole generation, the posting that asked for it included."""

    id: str = Field(
        description='UUID. The internal key is never published: a sequential id in a '
                    'URL invites walking the range and publishes how many exist.',
    )
    status: Status
    title: str
    language: Language
    job_posting: str
    notes: str | None = None
    latex: str
    content: ResumeContentModel
    error: str | None = None
    template: str = Field(default=DEFAULT_TEMPLATE, description='Which layout it was printed in.')
    insight_id: str | None = Field(
        default=None,
        description='UUID of the reading this was decided from, when there was one.',
    )
    languages: list[str] = Field(
        default_factory=list,
        description=(
            'Which languages this resume can be read in: the one it was written in first, '
            'then the translations that exist. `?language=` on this route and on the PDF '
            'picks one.'
        ),
    )

    @classmethod
    def of(cls, resume: Resume, languages: list[str] | None = None) -> ResumeDetail:
        return cls(
            id=resume.public_id,
            status=resume.status.value,
            title=resume.title,
            language=resume.language,  # type: ignore[arg-type]
            job_posting=resume.job_posting,
            notes=resume.notes,
            latex=resume.latex,
            content=ResumeContentModel.of(resume.content),
            error=resume.error,
            template=resume.template,
            insight_id=resume.insight_public_id,
            languages=languages or [resume.language],
        )


class ResumeSummary(BaseModel):
    """One line in the history list."""

    id: str = Field(
        description='UUID. The internal key is never published: a sequential id in a '
                    'URL invites walking the range and publishes how many exist.',
    )
    title: str
    language: str
    status: Status
    created_at: str = Field(description="Formatted in the reader's timezone.")
    findings: int = Field(description='How many claims do not line up with the profile.')
    template: str = DEFAULT_TEMPLATE

    @classmethod
    def of(cls, resume: Resume) -> ResumeSummary:
        return cls(
            id=resume.public_id,
            title=resume.title,
            language=resume.language,
            status=resume.status.value,
            created_at=resume.created_display,
            findings=len(resume.content.findings),
            template=resume.template,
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


class RoadmapStep(BaseModel):
    """One skill on the learning path, and whether it has been learned.

    Not resume material. A step may name something nobody has yet, so this list
    is read by the roadmap page and by nothing that builds a resume — the
    generator may only claim what the rest of the profile can back.
    """

    skill: str
    learned: bool = Field(default=False, description='Whether this one is done.')
    note: str = Field(default='', description='Where it belongs, or what it is for.')


class ProfileOverview(BaseModel):
    """What exists in the profile and may enter a resume.

    Structured rather than pre-formatted. It was a list of strings like
    "Acme — Engineer (Mar 2025)", which reads fine in a log and gives a page
    nothing to lay out: the frontend would have had to parse the sentence back
    apart to show a period next to a title.
    """

    header: dict[str, str]
    skills: dict[str, str]
    languages: list[SpokenLanguage] = Field(
        default_factory=list,
        description=(
            'What the person speaks, and how well. The name is in the language the '
            'profile was asked for; the level is a code and is the same in all three.'
        ),
    )
    experience: list[ProfileEntry] = Field(default_factory=list)
    education: list[ProfileEntry] = Field(default_factory=list)
    courses: list[ProfileEntry] = Field(default_factory=list)
    certificates: list[ProfileEntry] = Field(default_factory=list)
    projects: list[ProfileProject] = Field(default_factory=list)
    roadmap: list[RoadmapStep] = Field(
        default_factory=list,
        description='The learning path. Shown to a reader, never given to a model.',
    )
    compiler_available: bool = Field(description='False when this machine has no LaTeX installed.')
    link_import_available: bool = Field(
        default=False,
        description=(
            'Whether `POST /api/postings/import` can work here: a browser is installed and '
            'a small model is configured. False means the posting has to be pasted, and the '
            'page should ask for the text rather than offer a link field that cannot work.'
        ),
    )


class SignInProviderModel(BaseModel):
    """One configured sign-in option."""

    name: str = Field(description='Slug used in the URLs, e.g. `google`.')
    label: str = Field(description='What the button says.')
    login_url: str = Field(description='Where to send the browser to start the flow.')


class AuthProviderList(BaseModel):
    """The sign-in options this deployment offers."""

    enabled: bool = Field(description='False when no provider is configured and every route is open.')
    providers: list[SignInProviderModel] = Field(default_factory=list)


#: Deliberately loose. A pattern cannot decide whether an address exists, and a
#: strict one rejects valid addresses that do -- the check that matters is
#: whether mail arrives, which this application does not perform either. So it
#: refuses the shapes that are certainly not addresses and lets the rest through.
EMAIL = r'^[^@\s]+@[^@\s]+\.[^@\s]+$'

#: Eight characters, matching ``accounts.MINIMUM_PASSWORD``. Declared here as
#: well so the form is refused at the boundary with a field error instead of
#: reaching the use case and coming back as a 403.
MINIMUM_PASSWORD = 8


class Liveness(BaseModel):
    """What the health check answers. Deliberately says nothing about state."""

    status: Literal['ok']
    version: str = Field(description='The build serving this request.')


class SessionResponse(BaseModel):
    """The caller's session."""

    enabled: bool = Field(default=True, description='Whether this deployment requires signing in at all.')
    authenticated: bool
    email: str | None = None
    name: str | None = None
    has_password: bool = Field(
        default=False,
        description='False for an account that has only ever arrived through a provider.',
    )
    needs_onboarding: bool = Field(
        default=False,
        description='Never answered the opening questions, and never skipped them.',
    )


class SignUpRequest(BaseModel):
    """A new account, by email and password."""

    email: str = Field(pattern=EMAIL, max_length=254, examples=['voce@exemplo.com'])
    name: str = Field(default='', max_length=120, description='How the person is addressed.')
    password: str = Field(
        min_length=MINIMUM_PASSWORD,
        # A ceiling, not for security -- scrypt does not care -- but because
        # hashing a megabyte of paste is a free way to tie up a worker.
        max_length=200,
    )
    ref: str = Field(
        default='',
        max_length=32,
        description=(
            'A referral code, from the `?ref=` on the link that brought them here. '
            'Ignored when it is unknown, malformed or their own: a bad code makes '
            'a visitor with no referrer, never a refused registration.'
        ),
    )


class SignInRequest(BaseModel):
    """An existing account's credentials."""

    email: str = Field(max_length=254, examples=['voce@exemplo.com'])
    password: str = Field(min_length=1, max_length=200)


class PasswordForgotRequest(BaseModel):
    """An address to send a reset link to."""

    email: str = Field(max_length=254, examples=['voce@exemplo.com'])
    language: Language = Field(
        default='pt', description='Which language to write the message in.'
    )


class PasswordResetRequest(BaseModel):
    """A token from the emailed link, and the password to set with it."""

    token: str = Field(min_length=16, max_length=200, description='From the `?token=` on the link.')
    password: str = Field(min_length=MINIMUM_PASSWORD, max_length=200)


class PasswordChangeRequest(BaseModel):
    """A new password for the signed-in account.

    `current` is required when the account already has a password and must be
    omitted — it is ignored either way — when it does not. An account that
    signed in through a provider has no old password to prove, and the session
    is what proves who is asking.
    """

    current: str = Field(default='', max_length=200)
    password: str = Field(min_length=MINIMUM_PASSWORD, max_length=200)


class PasswordState(BaseModel):
    """What the account page needs to draw the password block."""

    has_password: bool = Field(description='Whether this account can sign in with a password.')
    can_email: bool = Field(
        description=(
            'Whether this deployment can send a reset link. False means the recovery '
            'form is not offered, because no message would arrive.'
        )
    )


class Accepted(BaseModel):
    """A request taken, with nothing to report back about it.

    Used by the reset request, which answers the same way for an address that
    has an account and one that does not: told apart, it would be a way to find
    out who has signed up here.
    """

    ok: bool = True
    message: str = Field(default='', description='A sentence meant for a person to read.')


class SkillFamily(BaseModel):
    """One family and the technologies in it, comma separated."""

    label: str
    technologies: str = ''


#: The Common European Framework's six levels, in order. The same six strings
#: in every language, which is why a level is not part of the translated name.
CEFR = ('A1', 'A2', 'B1', 'B2', 'C1', 'C2')


class SpokenLanguage(BaseModel):
    """One language somebody speaks, and how well.

    The name is text they type, so it is translated like every other written
    field; the level is a code, so it is not. Keeping the two apart is what
    makes "add a language and pick A1 to C2" a form rather than a sentence to
    compose and parse back.

    `level` is not restricted to `CEFR`. The profiles that exist say things like
    "Nativo", which is not a CEFR level and is a true thing somebody wrote about
    themselves; refusing it to tidy a dropdown would be losing data to a menu.
    The page offers the six and keeps whatever else it finds.
    """

    name: str = Field(description='The language, in the interface language being edited.')
    level: str = Field(default='', max_length=24, examples=list(CEFR))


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
    languages: list[SpokenLanguage] | None = None
    entries: list[ProfileEntry] | None = Field(
        default=None,
        description='For experience, education, courses and certificates.',
    )
    projects: list[ProfileProject] | None = None
    roadmap: list[RoadmapStep] | None = None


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
    recurring: bool = Field(
        description='The credits arrive over time rather than all at once.',
    )
    months: int = Field(
        default=1,
        description=(
            'How many monthly grants this plan delivers, and how many card '
            'instalments it is charged in. One for a plan bought and delivered at '
            'once; twelve for the annual one.'
        ),
    )
    instalment_cents: float = Field(
        default=0,
        description=(
            'One instalment, in cents: `price_cents` divided by `months`. Sent '
            'rather than divided on the page, so the number somebody is quoted '
            'and the number the card is charged come from the same place.'
        ),
    )
    total_credits: int = Field(
        default=0,
        description='Everything the plan eventually grants: `credits` times `months`.',
    )
    highlighted: bool = Field(description='The one the page points at.')


class PaymentConfig(BaseModel):
    """What the page needs to take a card, and nothing secret.

    Served with the catalogue rather than from an endpoint of its own: the page
    that lists the plans is the page that opens the checkout, and a second
    request to find out whether the card tab can exist is a second way for the
    two answers to disagree.

    Everything here is publishable by definition -- it is handed to every
    browser that opens the site. The key that charges money is not in it and
    never leaves the server.
    """

    provider: str = Field(
        default='',
        description=(
            'Which provider takes the money: `mercadopago`, `appmax`, or empty when '
            'none is configured and the checkout grants credits without charging.'
        ),
    )
    public_key: str = Field(
        default='', description='The publishable key the provider SDK is initialised with.'
    )
    card_enabled: bool = Field(
        default=False,
        description=(
            'Whether the page can tokenise a card here. False means offer Pix alone: '
            'a card form with no SDK behind it collects a number that cannot be charged.'
        ),
    )
    test_mode: bool = Field(
        default=False,
        description='True on provider test credentials, where an approved payment moves no money.',
    )


class PlanList(BaseModel):
    """The catalogue, and what a generation costs."""

    plans: list[PlanModel]
    credits_per_resume: int
    currency: str = 'BRL'
    payment: PaymentConfig = Field(default_factory=PaymentConfig)


class CreditEntryModel(BaseModel):
    """One movement in an account."""

    id: int
    amount: int = Field(description='Negative for a generation, positive for anything that adds.')
    # The enum itself, not a hand-copied union of its values. It was written
    # out by hand and drifted: `referral` was added to `CreditReason` and to
    # the ledger and never here, so the first reward anybody earned made
    # `GET /api/credits` answer 500 for that account -- permanently, because the
    # row does not go away. Deriving it means a new reason cannot break the
    # endpoint that reports it, and the OpenAPI enum stays generated from one
    # place.
    reason: CreditReason
    note: str = ''
    resume_id: int | None = None
    created_at: str


class CreditBalance(BaseModel):
    """What an account has, and how it got there."""

    enabled: bool = Field(description='False when generations are not metered at all.')
    balance: int | None = Field(default=None, description='Null when metering is off.')
    credits_per_resume: int
    history: list[CreditEntryModel] = Field(default_factory=list)


class InvitedModel(BaseModel):
    """One person who accepted an invitation."""

    name: str = Field(
        description=(
            "Their name, or the first part of their address when they gave none. "
            "Never the whole address: this list is other people, shown to somebody "
            "who only knows they clicked a link."
        ),
    )
    joined_at: str
    rewarded_at: str = Field(
        default='', description='When the referrer was paid. Empty while they have not bought.'
    )


class ReferralSummaryModel(BaseModel):
    """The invite page."""

    code: str = Field(description='This account\'s code. Minted the first time this is read.')
    link: str = Field(description='The URL to share, built from the deployment\'s own origin.')
    reward: int = Field(description='Credits the referrer gets, per friend who buys.')
    rewarded: int = Field(description='Friends who have bought.')
    pending: int = Field(description='Friends who signed up and have not bought yet.')
    earned: int = Field(description='Credits this account has been paid for referrals.')
    invited: list[InvitedModel] = Field(default_factory=list)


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
    """Buying a plan, with the details the provider scores.

    Every field is checked here and again in the domain. That is not
    belt-and-braces for its own sake: this layer exists to answer 422 with a
    sentence naming the field, and ``Buyer.problems`` exists so that a caller
    who never goes through this layer is held to the same rules. Deleting
    either one leaves a real gap -- this one loses the message, that one
    loses the guarantee.

    What is being defended against is mostly not an attacker. It is a CPF
    field that took letters, and every one of those reached a payment
    provider and came back as an error written for whoever integrated the
    API. The attacker's share is the part that says a name may not contain
    control characters or angle brackets: this string is forwarded to a third
    party and printed on a bank statement.
    """

    plan: str = Field(
        description='The plan code, from /api/plans.',
        max_length=40,
        # A code, not a sentence. The route looks it up in a fixed catalogue,
        # so nothing unexpected can reach a query -- this is what stops the
        # attempt from being logged as though it were a plan name.
        pattern=r'^[a-z0-9_-]+$',
    )
    method: Literal['pix', 'card'] = Field(
        default='pix',
        description='Both are charged here. Neither sends the buyer anywhere else.',
    )
    name: str = Field(default='', max_length=120)
    email: str = Field(default='', max_length=254, description='Defaults to the signed-in address.')
    phone: str = Field(default='', max_length=30)
    document: str = Field(
        default='',
        max_length=20,
        description=(
            'CPF or CNPJ, with or without punctuation. Both methods ask for it, and the '
            'check digits are verified — eleven digits is not a CPF.'
        ),
    )

    card_token: str = Field(
        default='',
        max_length=200,
        description=(
            'For `card`: the single-use token the provider SDK produced in the browser. '
            'A card number is never accepted on this endpoint — the pan and the CVV '
            'go from the page straight to the provider and never reach this server.'
        ),
    )
    card_method: str = Field(
        default='',
        max_length=40,
        pattern=r'^[a-z0-9_-]*$',
        description=(
            'The brand the SDK identified — `master`, `visa`, `elo`. Mercado Pago wants '
            'to be told rather than to derive it, and the page already knows because it '
            'used the same answer to draw the instalment options. Ignored by providers '
            'that do not ask for it.'
        ),
    )
    card_issuer: str = Field(
        default='',
        max_length=20,
        pattern=r'^[0-9]*$',
        description='The issuing bank id from the SDK. Numeric, and optional.',
    )
    device_id: str = Field(
        default='',
        max_length=200,
        description=(
            'The fingerprint the provider security script left in the page. It raises '
            'the approval rate and costs nothing to forward; absent is not an error.'
        ),
    )
    installments: int = Field(
        default=1,
        ge=1,
        le=12,
        description='For `card`. Ask /api/plans and the provider what each one costs first.',
    )
    ip: str = Field(
        default='',
        max_length=45,
        description=(
            'The buyer address the page reported. The provider scores it, and it '
            'is not the same as the address this request arrived from when there '
            'is a proxy in between. Falls back to the connecting address.'
        ),
    )

    @field_validator('name', 'email', 'phone', 'document', 'card_token', mode='before')
    @classmethod
    def _trimmed(cls, value: Any) -> Any:
        """Leading and trailing space is a paste artefact, not an answer.

        Before the length limits rather than after, so `max_length` counts
        what will actually be stored and " a@b.co " is not measured with its
        spaces on.
        """
        return value.strip() if isinstance(value, str) else value

    @field_validator('document')
    @classmethod
    def _real_document(cls, value: str) -> str:
        """Check digits, and the shape. See ``domain/documents.py``.

        The shape matters as much as the arithmetic here: the digits are
        extracted before use, so ``12345678909'; --`` reduces to a perfectly
        good CPF. Nothing dangerous reaches anything -- but a field whose
        validation and whose use disagree is one that will eventually be read
        by something that does not strip.
        """
        if value and (not DOCUMENT_SHAPE.fullmatch(value) or not is_document(value)):
            raise ValueError(
                'This CPF is not valid. Check the digits — a number that is merely '
                'eleven digits long is not a CPF.'
            )

        return value

    @field_validator('name')
    @classmethod
    def _real_name(cls, value: str) -> str:
        if value and (len(canonical(value)) < 2 or not NAME.fullmatch(canonical(value))):
            raise ValueError(
                'This name has characters a name does not have. Letters, spaces, '
                "apostrophes, hyphens and full stops only."
            )

        return value

    @field_validator('email')
    @classmethod
    def _real_email(cls, value: str) -> str:
        if value and not EMAIL_SHAPE.fullmatch(value):
            raise ValueError('This e-mail address does not look like one.')

        return value

    @field_validator('phone')
    @classmethod
    def _real_phone(cls, value: str) -> str:
        if value and len(re.sub(r'\D+', '', value)) not in PHONE_DIGITS:
            raise ValueError(
                'A Brazilian phone number has ten digits with a landline area code '
                'and eleven with a mobile one.'
            )

        return value

    @model_validator(mode='after')
    def _card_needs_its_pieces(self) -> CheckoutRequest:
        """A card payment that cannot be charged is refused before it is opened.

        Checked as a pair rather than field by field: `card_token` is required
        only when the method is `card`, and a token sent with `pix` is a page
        confused about what it is doing.
        """
        if self.method == 'card' and not self.card_token:
            raise ValueError(
                'This card was not tokenised. The page has to run the provider SDK '
                'and send the token it produces.'
            )

        if self.method == 'pix' and self.card_token:
            raise ValueError('A Pix takes no card token.')

        return self


class CheckoutResponse(BaseModel):
    """What the buyer has to do next."""

    purchase_id: str = Field(description='UUID. Poll /api/checkout/{purchase_id} with it.')
    plan: str
    credits: int
    cents: int
    method: Literal['pix', 'card']
    status: Literal['pix_pending', 'paid', 'refused', 'fulfilled'] = Field(
        description=(
            '`pix_pending` waits for the QR code to be paid; `paid` and `refused` are '
            'a card settling in the page; `fulfilled` is an instance with no payment '
            'provider configured, which grants the credits and charges nothing.'
        )
    )

    pix_qrcode: str = Field(default='', description='Base64 PNG of the QR code.')
    pix_code: str = Field(default='', description='The copy-and-paste string.')
    pix_expires_at: str = ''
    order_id: str = ''

    order_status: str = Field(
        default='', description="The provider's own word for the order after a card charge."
    )
    message: str = ''


class CheckoutClosed(BaseModel):
    """What happened to a payment the buyer walked away from."""

    status: Literal['cancelled', 'kept'] = Field(
        description=(
            '`cancelled` means the charge is dead at the provider and the purchase is '
            'closed. `kept` means there was nothing to close — already paid, already '
            'closed, or not this account\'s — and is not an error.'
        )
    )


class CheckoutStatus(BaseModel):
    """Where a purchase stands. What the page polls while a Pix is open."""

    status: Literal['paid', 'awaiting_payment', 'unknown']
    balance: int | None = None


class AccountClosed(BaseModel):
    """What closing an account deleted.

    Counted rather than silent: somebody who has just asked for their data to
    go is owed a number, and a page that says "done" with nothing behind it is
    the same page whether or not anything happened.
    """

    resumes: int = Field(description='Resumes deleted, with their postings and LaTeX.')
    credit_entries: int = Field(description='Ledger movements deleted. The balance went with them.')
    purchases: int = Field(description='Payment records deleted.')
    model_calls: int = Field(
        description='Model calls whose owner was cleared. The token counts stay, for the books.',
    )
    profile_rows: int = Field(
        default=0,
        description='Profile rows deleted: the header, skills, languages, entries and roadmap.',
    )
    photos: int = Field(
        default=0,
        description='Profile photographs deleted. One, or none.',
    )


class ErrorResponse(BaseModel):
    """Every failure on this API has this shape."""

    error: str = Field(description='A sentence meant for a person to read.')
