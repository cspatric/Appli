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

from .house_style import plain_tree
from .resume_templates import DEFAULT_TEMPLATE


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
    #: The provider's avatar, as a URL. Empty when it did not send one. It is
    #: fetched once and stored as bytes -- see `migrations/0005_profile_photo`.
    picture: str = ''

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
class User:
    """An account: the thing every owned row in this database points at.

    ``id`` is the owner key. It is a uuid and not the email, because an address
    changes hands and this value is written into resumes, credit entries,
    purchases and profile rows -- re-keying those is not a migration anybody
    wants to run because somebody switched jobs.

    ``has_password`` rather than the hash: nothing above the repository has any
    business holding a hash, and the only question the rest of the application
    asks is whether this account can be signed into with a password at all.

    ``onboarded_at`` and ``skipped_at`` are two facts, not one flag. Somebody who
    finished the questions and somebody who skipped them are in different places,
    and a product that offers to pick the thread up later needs to know which.
    """

    id: str
    email: str
    name: str
    has_password: bool
    password_version: int = 1
    created_at: str = ''
    onboarded_at: str = ''
    skipped_at: str = ''

    @property
    def owner_key(self) -> str:
        return self.id

    @property
    def needs_onboarding(self) -> bool:
        """Never asked, and never declined to answer."""
        return not self.onboarded_at and not self.skipped_at

    def as_session(self) -> dict[str, str]:
        """What the client is told about the person it has signed in."""
        return {
            'owner': self.id,
            'email': self.email,
            'name': self.name,
            'issuer': 'resume-builder',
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
    #: Somebody this account invited made their first purchase.
    REFERRAL = 'referral'
    #: One month of a plan that delivers over a year. Its own reason rather than
    #: another `purchase`: nothing was bought in month seven, and an extract that
    #: says otherwise is an extract somebody will query.
    INSTALMENT = 'instalment'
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


#: Two columns of three: more than six and the block under the headline is
#: taller than the résumé it is introducing.
MAX_TIPS = 6


def _odds(raw: Any) -> int:
    """The chance of being called, 0 to 100, or 0 when the model did not say.

    Clamped rather than trusted, like every other number that reaches a page:
    a model that answers 950 would otherwise print "950% chance" over somebody's
    résumé.
    """
    try:
        return max(0, min(100, int(raw)))
    except (TypeError, ValueError):
        return 0


def _tips(raw: Any) -> list[dict[str, str]]:
    """The question-and-answer pairs, dropping half-written ones.

    Both halves or neither: a question with no answer is worse than one fewer
    card, because the reader is left looking at a heading waiting for the rest
    of it to load.
    """
    if not isinstance(raw, list):
        return []

    found: list[dict[str, str]] = []

    for item in raw:
        if not isinstance(item, dict):
            continue

        question = str(item.get('question') or '').strip()
        answer = str(item.get('answer') or '').strip()

        if question and answer:
            found.append({'question': question, 'answer': answer})

    return found[:MAX_TIPS]


#: Four is the fewest a radar reads as a shape; six is where the captions around
#: a small chart start colliding.
MAX_COVERAGE = 6


def _coverage(raw: Any) -> list[dict[str, Any]]:
    """The scored areas, clamped, and dropped when they are not usable.

    A radar is the one thing on the result page that a bad answer breaks
    visibly: a missing axis leaves a hole in the outline and a value of 40 on a
    0-to-10 scale draws a spike off the card. So an entry needs a name and both
    numbers, and both numbers are clamped rather than trusted.

    Fewer than three usable entries is not a shape, and the page draws nothing
    rather than a triangle pretending to be a reading.
    """
    if not isinstance(raw, list):
        return []

    found: list[dict[str, Any]] = []

    for item in raw[:MAX_COVERAGE]:
        if not isinstance(item, dict):
            continue

        area = str(item.get('area') or '').strip()

        if not area:
            continue

        found.append({
            'area': area[:28],
            'required': _axis(item.get('required')),
            'covered': _axis(item.get('covered')),
        })

    return found if len(found) >= 3 else []


#: What a gap list may hold before it stops being a list somebody reads.
MAX_GAPS_ON_A_RESUME = 12


#: What a gap is, which decides whether it can go on a roadmap. See the schema.
GAP_KINDS = frozenset({'skill', 'credential', 'exposure'})


def _gaps_of(raw: Any) -> list[dict[str, str]]:
    """The missing skills, each with the reason it is worth closing.

    A model that answers with plain strings still produces usable gaps: the
    skill survives and the reason is simply absent, which the page draws as a
    name with no note under it.
    """
    if not isinstance(raw, list):
        return []

    found: list[dict[str, str]] = []

    for item in raw[:MAX_GAPS_ON_A_RESUME]:
        if isinstance(item, dict):
            skill = str(item.get('skill') or '').strip()
            why = str(item.get('why') or '').strip()
            kind = str(item.get('kind') or '').strip().lower()
        else:
            skill, why, kind = str(item).strip(), '', ''

        if skill:
            # `skill` when the model did not say, because that is what the page
            # can act on: an unlabelled gap drawn as a credential would offer a
            # roadmap step for something nobody can study for.
            found.append({
                'skill': skill,
                'why': why,
                'kind': kind if kind in GAP_KINDS else 'skill',
            })

    return found


#: The four parts of a match, and what each is worth in the headline.
#:
#: Weighted rather than averaged, and the order is the point. What somebody can
#: change decides most of the number: a skill is a weekend, a job is a year, a
#: degree or a decade in an industry is neither. The version before this asked
#: one model call for one number, and it read a missing nice-to-have the same
#: way it read a missing core skill -- so a profile that covered the stack
#: scored 30% because it had no startup on it and the degree said Software
#: Engineering rather than Computer Science. Neither is something to go and fix,
#: and a number driven by them is a number that only tells somebody to give up.
#:
#: `edge` is a tenth deliberately. It is the posting's own "preferred" and
#: "nice to have" list, and most candidates for most postings have little of it.
MATCH_WEIGHTS: dict[str, float] = {
    'skills': 0.40,
    'experience': 0.30,
    'profile': 0.20,
    'edge': 0.10,
}


def _match_parts(raw: Any) -> list[dict[str, Any]]:
    """The four scored parts, clamped, keeping only the ones we asked for."""
    if not isinstance(raw, list):
        return []

    found: dict[str, dict[str, Any]] = {}

    for item in raw:
        if not isinstance(item, dict):
            continue

        part = str(item.get('part') or '').strip().lower()

        # Unknown names are dropped rather than kept: the page draws one ring
        # per known part, and a fifth would have nowhere to go.
        if part not in MATCH_WEIGHTS or part in found:
            continue

        found[part] = {
            'part': part,
            'score': _axis(item.get('score')),
            'note': str(item.get('note') or '').strip(),
        }

    # In the declared order, so the rings are drawn the same way every time
    # rather than in whatever order the model happened to answer.
    return [found[part] for part in MATCH_WEIGHTS if part in found]


def _headline(parts: list[dict[str, Any]], fallback: int) -> int:
    """The one number, from the four.

    Computed here rather than asked for, which is what makes the weighting a
    rule instead of a request. A model asked to "weigh the nice-to-haves less"
    sometimes does; arithmetic always does.

    Weighted over the parts that came back rather than over all four, so three
    good parts and a missing one is not silently a tenth off. With none of them
    the model's own number stands, which is what an older stored résumé has.
    """
    usable = [one for one in parts if one['part'] in MATCH_WEIGHTS]

    if not usable:
        return fallback

    total = sum(MATCH_WEIGHTS[one['part']] for one in usable)

    return _axis(sum(one['score'] * MATCH_WEIGHTS[one['part']] for one in usable) / total)


def _axis(raw: Any) -> int:
    """A 0-to-10 value, whatever the model said."""
    try:
        value = int(round(float(raw)))
    except (TypeError, ValueError):
        return 0

    return max(0, min(10, value))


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
    #: Why the page reads the way it does, one note per section, shown beside
    #: the finished PDF. Commentary rather than content: the fidelity check
    #: leaves them alone because they make no claim about the candidate.
    annotations: list[dict[str, Any]] = field(default_factory=list)
    #: How the profile fits this posting, 0 to 10, and one sentence on why.
    #:
    #: These four — the score, the sentence, the strengths and the gaps — used
    #: to come back from the cheap reading that runs while somebody is still
    #: pasting an advert. Everything here compares the candidate *against* the
    #: posting, which means every one of them needs the profile in the prompt
    #: and a model good enough to judge it, on a call that fires on every
    #: keystroke and costs the person nothing. They are produced by the
    #: generation now: the reading reads the advert, and the comparison is part
    #: of the work a credit pays for.
    match_score: int = 0
    match_summary: str = ''
    #: ``{part, score, note}`` for each of `skills`, `experience`, `profile` and
    #: `edge`. The headline above is computed from these -- see `MATCH_WEIGHTS`
    #: for the weights and why they are not equal.
    match_parts: list[dict[str, Any]] = field(default_factory=list)
    #: Up to four things the profile already covers that this posting asks for.
    strengths: list[str] = field(default_factory=list)
    #: ``{skill, why}``: what the posting asks for that the profile does not
    #: show, and why that one is worth learning for *this* person. The reason is
    #: the useful half — a list of missing words is a list anybody could write.
    gaps: list[dict[str, str]] = field(default_factory=list)
    #: ``{area, required, covered}`` per area, four to six of them, drawn as a
    #: radar under the finished page.
    coverage: list[dict[str, Any]] = field(default_factory=list)
    #: The model's estimate, 0 to 100, of being called for an interview off this
    #: page. A different question from ``match_score`` — see the schema — and
    #: printed above the résumé as the first thing anybody reads.
    odds: int = 0
    #: ``{question, answer}``: what this person would ask before sending this
    #: application, answered. Drawn as a two-column FAQ over the page.
    tips: list[dict[str, str]] = field(default_factory=list)

    provider: str = ''
    findings: list[FidelityFinding] = field(default_factory=list)

    @classmethod
    def from_model_output(cls, payload: dict[str, Any]) -> ResumeContent:
        """Build from the object a provider returned, ignoring extra keys."""
        # Every string in it, dash free, before anything reads one. The prompt
        # asks for the same thing and a model mostly complies; `mostly` is the
        # reason this is here and not only there. Done once over the whole
        # payload rather than field by field, because the bullets live inside
        # `experience` and the notes inside `annotations`, and both are read
        # through as lists -- so the fields somebody remembered would be clean
        # and the ones inside them would not.
        payload = plain_tree(payload)

        # Read before the constructor because two fields are built from it: the
        # parts themselves, and the headline weighed out of them.
        parts = _match_parts(payload.get('match_parts'))

        return cls(
            title=str(payload.get('title') or ''),
            summary=str(payload.get('summary') or ''),
            skills=list(payload.get('skills') or []),
            experience=list(payload.get('experience') or []),
            projects=list(payload.get('projects') or []),
            education=list(payload.get('education') or []),
            certificates=list(payload.get('certificates') or []),
            rationale=str(payload.get('rationale') or ''),
            match_score=_headline(parts, _axis(payload.get('match_score'))),
            match_summary=str(payload.get('match_summary') or ''),
            match_parts=parts,
            strengths=[
                str(line).strip()
                for line in (payload.get('strengths') or [])
                if str(line).strip()
            ][:4],
            gaps=_gaps_of(payload.get('gaps')),
            coverage=_coverage(payload.get('coverage')),
            odds=_odds(payload.get('odds')),
            tips=_tips(payload.get('tips')),
            annotations=[
                {
                    'section': str(note.get('section') or '').strip().lower(),
                    'anchor': str(note.get('anchor') or '').strip(),
                    'keywords': [
                        str(word).strip()
                        for word in (note.get('keywords') or [])
                        if str(word).strip()
                    ],
                    'note': str(note.get('note') or '').strip(),
                }
                for note in (payload.get('annotations') or [])
                if str(note.get('note') or '').strip()
            ],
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
            'annotations': self.annotations,
            'match_score': self.match_score,
            'match_summary': self.match_summary,
            'match_parts': self.match_parts,
            # These two were missing, and the page above them was cheerful
            # about it: an absent list and an empty one are the same thing to a
            # reader, so "nothing the vacancy asks for is missing from your
            # profile" was printed over a field that had simply been dropped on
            # the way to the database.
            'strengths': self.strengths,
            'gaps': self.gaps,
            'coverage': self.coverage,
            'odds': self.odds,
            'tips': self.tips,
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


@dataclass(frozen=True)
class Created:
    """A row that was just made, under both of its names.

    The caller needs the key to queue the work and charge for it, and the UUID
    to answer the request with. Returning one and looking up the other would be
    a second query for something the INSERT already knew.
    """

    id: int
    public_id: str


@dataclass
class Resume:
    """One generation: the posting that asked for it and everything it produced.

    Two identifiers, and the split is deliberate. ``id`` is the key rows are
    joined on -- translations, credit entries and model calls all point at it --
    and it stays an integer because 8 bytes index better than 16 and nothing
    outside ever sees it. ``public_id`` is what a client is given and what a URL
    carries: a sequential id there invites walking the range and publishes how
    many resumes exist.
    """

    id: int
    public_id: str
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
    #: Which layout it was asked for. Stored on the row so a resume fetched
    #: again a year later comes out looking the way it did on the day.
    template: str = DEFAULT_TEMPLATE
    #: The reading's public name, when there was a reading. Brought along by the
    #: join so the boundary never has to publish the key.
    insight_public_id: str | None = None
    #: The reading of the posting that was on screen when this was asked for,
    #: when there was one.
    insight_id: int | None = None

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
class JobInsight:
    """What a cheap model read out of a posting, and how it scored the fit.

    Stored rather than recomputed on every render, for three reasons and the
    third is the important one: the call costs money, the answer is not
    deterministic, and the number on screen is the one the person decided on. A
    match score that quietly changed between reading it and clicking the button
    would be a different number than the one they agreed to.

    Nothing here reaches a resume. It is read by the page and by the check that
    the posting was looked at before a credit is spent -- the generator gets the
    posting text itself, like it always did, and can still only claim what the
    profile backs.
    """

    id: int
    #: What a client addresses this reading by. See ``Created``.
    public_id: str
    owner: str | None
    link: str
    job_posting: str
    title: str
    company: str
    summary: str
    seniority: str
    arrangement: str
    #: Zero when the posting states nothing and the model would not guess.
    pay_low: float
    pay_high: float
    pay_currency: str
    pay_period: str
    #: False when the range is the model's estimate rather than the posting's
    #: own words. The page has to say which, and this is how it knows.
    pay_is_stated: bool
    #: The same reading in each interface language, keyed by code:
    #: ``{'pt': {...}, 'en': {...}, 'es': {...}}``, each holding the prose
    #: fields -- summary, seniority, arrangement, match_summary, strengths, gaps.
    #:
    #: Written once, by the call that read the posting, and that is the point.
    #: The reading is stored rather than recomputed because the number on screen
    #: is the one somebody decided on; the same argument applies to the language
    #: they read it in. Translating later would mean a second model call to
    #: restate a judgement that was already made, and a switch that costs money
    #: and can fail is a switch people stop touching.
    #:
    #: The flat fields above hold whichever language was asked for when the
    #: reading was made, so a row written before this existed still reads.
    readings: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Which language the flat fields above are written in, and therefore which
    #: entry of ``readings`` is the original rather than a translation of it.
    language: str = 'en'
    provider: str = ''
    created_at: str = ''

    def reading_in(self, language: str) -> dict[str, Any]:
        """The prose for one language, falling back to what was stored flat.

        Never raises and never returns nothing: a reading from before this was
        added has an empty ``readings``, and a panel showing blank fields would
        be worse than one showing the language it was written in.
        """
        found = self.readings.get(language)

        if isinstance(found, dict) and found:
            return found

        return {
            'summary': self.summary,
            'seniority': self.seniority,
            'arrangement': self.arrangement,
        }

    @property
    def has_pay(self) -> bool:
        return self.pay_high > 0 or self.pay_low > 0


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


@dataclass(frozen=True)
class FetchedPage:
    """What came back from opening a link, before anything judged it.

    Deliberately dumb: an address, a title and a block of text. No opinion about
    whether the page is a job posting, because the thing that opened it cannot
    tell -- a browser reports a cookie wall, a login screen and a real advert
    with equal confidence, and every one of them is a page that loaded.

    ``final_url`` is separate from ``url`` because they differ exactly when it
    matters: a redirect. A posting that was reached through three hops of
    tracking links should be recorded as where it actually ended up.
    """

    url: str
    final_url: str
    title: str
    text: str

    #: What the page published *about itself*: its Open Graph tags and any
    #: ``schema.org`` JSON-LD, flattened to text.
    #:
    #: A second field rather than more ``text`` because the two are read
    #: differently and one of them is often the only one that works. A job board
    #: that shows a guest a sign-in wall still ships a ``JobPosting`` block with
    #: the whole description in it -- that is what its own link previews and
    #: Google's index are built from -- so a fetcher that read only the rendered
    #: body threw away the advert and reported a login screen. Which is exactly
    #: what a LinkedIn posting did.
    published: str = ''

    @property
    def is_empty(self) -> bool:
        """Nothing worth showing a model. A page can load and say nothing.

        Either source will do. A walled page with a full ``JobPosting`` in its
        metadata is not empty, and a page with no metadata at all is fine when
        the advert is simply on it.
        """
        return not self.text.strip() and not self.published.strip()


@dataclass(frozen=True)
class ImportedPosting:
    """A job posting pulled out of a page, once a model agreed it was one.

    ``job_posting`` is the advert with the page's furniture removed -- the nav,
    the cookie banner, the "similar roles" rail -- and it is what a resume gets
    tailored to. It is an extraction rather than a summary on purpose: the
    generator's whole guarantee is that it works from what the posting says, and
    a paraphrase would put a model's words where the requirements used to be.
    """

    link: str
    final_url: str
    title: str
    company: str
    job_posting: str
    provider: str = ''
