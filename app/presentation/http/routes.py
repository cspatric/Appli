"""The HTTP surface: the page and the API behind it.

The generation request generates nothing. It validates, records the intent and
returns the id; the queue does the work and the page asks for the state. The only
path that may take its time on purpose is the PDF, and only when the file has
aged off disk and has to be recompiled from the stored ``.tex``.

Every view is thin by design: parse, delegate to a port, serialise. The rules
live in ``domain`` and the orchestration in ``application`` -- a route that grows
a decision is a route that has taken someone else's job.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import replace
from typing import Any
from uuid import UUID

from flask import Blueprint, Response, jsonify, request, send_file
from pydantic import ValidationError

from ...application.billing import CREDITS_PER_RESUME
from ...application.checkout import Buyer, Card
from ...application.import_posting import PostingNotVerified
from ...application.read_posting import PostingUnreadable
from ...config import LANGUAGES
from ...domain.errors import (
    AddressNotAllowed,
    FetchingUnavailable,
    InsufficientCredits,
    NotAJobPosting,
    PageUnreachable,
    PaymentFailed,
    PaymentUnavailable,
)
from ...domain.models import ResumeStatus
from ...domain.photos import MAX_BYTES as MAX_PHOTO_BYTES
from ...domain.photos import TOO_LARGE, TOO_SMALL, UNSUPPORTED, PhotoRefused, accept
from ...domain.plans import PLANS, find_plan
from ...domain.ports import EDITABLE_SECTIONS
from ...domain.readiness import has_material
from ...domain.referrals import link_for
from ...domain.resume_templates import DEFAULT_TEMPLATE
from .openapi import document
from .schemas import (
    AccountClosed,
    CheckoutClosed,
    CheckoutRequest,
    CheckoutResponse,
    CheckoutStatus,
    CreditBalance,
    CreditEntryModel,
    ErrorResponse,
    GenerationAccepted,
    GenerationRequest,
    ImportedPostingModel,
    InvitedModel,
    JobInsightModel,
    Liveness,
    PaymentConfig,
    PlanList,
    PlanModel,
    PostingImportRequest,
    PostingReadingRequest,
    ProfileEntry,
    ProfileOverview,
    ProfileProject,
    ProfileQuestions,
    ProfileQuestionsRequest,
    ProfileSectionUpdate,
    PurchaseRequest,
    PurchaseResult,
    ReferralSummaryModel,
    ResumeDetail,
    ResumeList,
    ResumeState,
    ResumeSummary,
    ResumeTemplateModel,
    RoadmapStep,
    SavedSection,
    SpokenLanguage,
    TemplateList,
)
from .security import (
    current_identity,
    current_owner,
    login_required,
    require_user,
    services,
    sign_out,
)

log = logging.getLogger(__name__)

blueprint = Blueprint('resumes', __name__)

TAG = 'resumes'


def _fail(message: str, status: int) -> tuple[Any, int]:
    return jsonify(ErrorResponse(error=message).model_dump()), status


def _first_validation_message(error: ValidationError) -> str:
    """One sentence out of Pydantic's report.

    The full report is a list of dicts, which is right for a client and wrong for
    the strip of text under the form. The first problem is the one worth showing;
    ``/docs`` carries the whole contract for anyone who needs it.
    """
    first = error.errors()[0]
    where = '.'.join(str(part) for part in first.get('loc', ())) or 'body'

    return f"{where}: {first.get('msg', 'invalid value')}"


@blueprint.get('/api/profile')
@login_required
@document(
    summary='What the profile holds',
    description="""
    The material a resume may be built from. Consult it before claiming the
    candidate does or does not have something: nothing outside this list can
    appear in a generated resume.
    """,
    tags=[TAG],
    responses={200: ProfileOverview, 401: ErrorResponse},
)
def profile_overview() -> Any:
    pieces = services()
    # Bound to whoever is asking. These tables had no owner once, and one
    # profile per deployment meant a new account opening this page saw the
    # previous account's name, jobs and roadmap.
    profile = pieces.profile.for_owner(current_owner())
    # The profile is multilingual; a page showing it should be able to ask for
    # the language it is displaying in.
    language = request.args.get('language', default='en')
    language = language if language in LANGUAGES else 'en'
    material = profile.material(language)

    return jsonify(ProfileOverview(
        header=profile.header(language),
        skills=profile.skills(),
        # Resolved into the language being read, unlike the raw maps the editor
        # posts back: this is the page's view, and a page shows one language.
        languages=[
            SpokenLanguage(
                name=_in_language(row['name'], language),
                level=str(row['level'] or ''),
            )
            for row in profile.languages()
        ],
        experience=[ProfileEntry.model_validate(entry) for entry in material.experience],
        education=[ProfileEntry.model_validate(entry) for entry in material.education],
        courses=[ProfileEntry.model_validate(entry) for entry in material.courses],
        certificates=[ProfileEntry.model_validate(entry) for entry in material.certificates],
        projects=[ProfileProject.model_validate(entry) for entry in material.projects],
        # Not from `material`: the roadmap is what somebody is learning, which
        # is precisely the list a resume may not claim from. It travels with the
        # profile because it is edited on the same screens, and it stops here.
        roadmap=[RoadmapStep.model_validate(step) for step in profile.roadmap()],
        compiler_available=pieces.compiler.is_available(),
        # What the generate page needs to know before it draws its first
        # field: whether asking for a link is a question this server can
        # answer, or whether it has to ask for the text.
        link_import_available=pieces.import_posting.is_available,
    ).model_dump())


#: Each way a file is refused, as a sentence and a status. 413 for a file over
#: the limit and 415 for one that is not a picture: the two are different things
#: to do about it, and "too big" told to somebody holding a PDF is a wrong
#: answer that sends them to compress it.
PHOTO_REFUSALS: dict[str, tuple[str, int]] = {
    TOO_LARGE: (f'The image is larger than {MAX_PHOTO_BYTES // (1024 * 1024)} MB.', 413),
    TOO_SMALL: ('The file is empty or incomplete.', 415),
    UNSUPPORTED: ('Unsupported format. Send a PNG, JPEG or WebP.', 415),
}


@blueprint.get('/api/profile/photo')
@login_required
@document(
    summary="The profile photograph",
    description="""
    The picture as bytes, from this origin. Not a link to the provider's avatar
    host: that would have to be allowed by the content security policy, would
    tell that host who is looking at what, and expires.

    404 when there is none, which is what the page draws the fallback avatar on.
    Cached privately for a short while and revalidated with an `ETag`: this is
    on every screen, and it changes about once a year.
    """,
    tags=[TAG],
    responses={200: None, 401: ErrorResponse, 404: ErrorResponse},
)
def profile_photo() -> Any:
    photo = services().photos.get(current_owner())

    if photo is None:
        return _fail('This profile has no photo.', 404)

    # The stamp, not the bytes: hashing an image on every request to avoid
    # sending it is only worth it if the hash is cheaper than the send, and the
    # row already carries the moment it last changed.
    tag = f'"{photo.updated_at}"'

    if request.headers.get('If-None-Match') == tag:
        return Response(status=304)

    answer = Response(photo.data, mimetype=photo.mime)
    answer.headers['ETag'] = tag
    # Private: it is one person's face, and a shared cache holding it would hand
    # it to the next person through the same proxy.
    answer.headers['Cache-Control'] = 'private, max-age=60, must-revalidate'

    return answer


@blueprint.post('/api/profile/photo')
@login_required
@document(
    summary='Replace the profile photograph',
    description="""
    One `multipart/form-data` field named `file`. PNG, JPEG or WebP, up to 2 MB.

    The type is read from the first bytes of the file and not from the request:
    a browser sends whatever it likes in `Content-Type`, and SVG — a document
    that can carry script — is refused for that reason rather than for its size.
    """,
    tags=[TAG],
    responses={
        204: None, 401: ErrorResponse, 413: ErrorResponse, 415: ErrorResponse,
        422: ErrorResponse,
    },
)
def replace_profile_photo() -> Any:
    sent = request.files.get('file')

    if sent is None:
        return _fail('Send the file in the "file" field.', 422)

    # One byte past the limit is enough to know it is over it, and it is what
    # stops a large upload from being read into memory to be refused.
    data = sent.read(MAX_PHOTO_BYTES + 1)

    try:
        photo = accept(data)
    except PhotoRefused as refused:
        # The sentence is worded here, from the reason. The rules are the
        # domain's; what language the reader speaks is not.
        return _fail(*PHOTO_REFUSALS[refused.reason])

    services().photos.put(current_owner(), photo)

    return Response(status=204)


@blueprint.delete('/api/profile/photo')
@login_required
@document(
    summary='Remove the profile photograph',
    description="""
    Back to the drawn avatar. A later sign-in through a provider may put its own
    picture back, which is the point: removing is "I do not want this one", and
    an account with no photograph is one the provider may still have a face for.
    """,
    tags=[TAG],
    responses={204: None, 401: ErrorResponse},
)
def remove_profile_photo() -> Any:
    services().photos.forget(current_owner())

    return Response(status=204)


@blueprint.put('/api/profile/<section>')
@login_required
@document(
    summary='Replace one section of the profile',
    description="""
    The profile lives in the database and this is how it is edited. Sections are
    replaced whole: a record with an `id` is updated and keeps it, one without is
    created, and one that is not in the list is deleted — so adding, reordering
    and removing happen in a single request that either lands or does not.

    `?language=` says which translation the text is in. A plain string is merged
    into the translations that record already has, so editing the Portuguese of a
    description does not delete its English.

    Sections: `header`, `skills`, `languages`, `experience`, `education`,
    `courses`, `certificates`, `projects`, `roadmap`.
    """,
    tags=[TAG],
    request=ProfileSectionUpdate,
    responses={200: SavedSection, 401: ErrorResponse, 404: ErrorResponse, 422: ErrorResponse},
)
def replace_profile_section(section: str) -> Any:
    pieces = services()

    if section not in EDITABLE_SECTIONS:
        return _fail(f'{section!r} is not a section of the profile.', 404)

    try:
        payload = ProfileSectionUpdate.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return _fail(_first_validation_message(error), 422)

    language = request.args.get('language', default='en')
    language = language if language in LANGUAGES else 'en'

    content = _section_content(section, payload)

    if content is None:
        return _fail(f'This request carries nothing for {section!r}.', 422)

    pieces.profile_editor.for_owner(current_owner()).replace_section(
        section, content, language=language
    )

    return jsonify(SavedSection(
        section=section,
        saved=len(content) if isinstance(content, (list, dict)) else 0,
    ).model_dump())


def _in_language(raw: object, language: str) -> str:
    """One translation out of a stored map, falling back rather than blanking.

    A language added while reading Portuguese has only a `pt` entry, and showing
    an English reader nothing would be worse than showing them "Inglês".
    """
    if not isinstance(raw, dict):
        return str(raw or '')

    for code in (language, 'en', *LANGUAGES):
        found = raw.get(code)

        if isinstance(found, str) and found.strip():
            return found.strip()

    return ''


def _own_insight(insight_id: str | None, owner: str | None) -> int | None:
    """The reading's internal key, if the reading belongs to this caller.

    Takes the UUID a client sent and answers with the key the resume row
    stores. Nothing when it is not theirs, which is the same answer as "no
    reading" -- an id in a body is a value somebody can change, and a resume
    pointing at somebody else's reading would leak that it exists.
    """
    if not insight_id:
        return None

    found = services().insights.find_public(insight_id, owner=owner)

    return found.id if found else None


def _section_content(section: str, payload: ProfileSectionUpdate) -> Any:
    """The field of the request body that belongs to this section.

    One body with a field per shape, rather than a bare list, because that is
    what lets the OpenAPI document say what each section actually takes instead
    of shrugging with `any`.
    """
    if section == 'header':
        return payload.header

    if section == 'skills':
        return None if payload.skills is None else [item.model_dump() for item in payload.skills]

    if section == 'languages':
        return None if payload.languages is None else [
            item.model_dump() for item in payload.languages
        ]

    if section == 'projects':
        return None if payload.projects is None else [item.model_dump() for item in payload.projects]

    if section == 'roadmap':
        return None if payload.roadmap is None else [item.model_dump() for item in payload.roadmap]

    return None if payload.entries is None else [item.model_dump() for item in payload.entries]


@blueprint.delete('/api/account')
@login_required
@document(
    summary='Close the signed-in account',
    description="""
    Deletes what belongs to the account: its resumes, with the postings and the
    LaTeX in them, its ledger movements — the balance goes with them, and any
    credits already bought are lost — and its payment records. Model calls keep
    their token counts and lose their owner, so what a vendor charged this
    deployment still adds up while no longer naming anybody.

    The profile goes too — header, skills, spoken languages, every entry, every
    project and the roadmap. Those rows are keyed by account, and they are the
    most identifying material here.

    The session is closed on the way out. There is no undo.
    """,
    tags=[TAG],
    responses={200: AccountClosed, 401: ErrorResponse},
)
def close_account() -> Any:
    # There used to be a 409 here for "an instance without sign-in", from when
    # signing in was optional and this route could be reached by nobody in
    # particular. Two things happened to it. A password account needs nothing
    # configured, so every instance has accounts now; and the guard asked
    # whether a *provider* was configured, which meant a real password account
    # was told it did not exist. Behind `login_required` there is always
    # somebody, so the answer is to ask who rather than whether.
    closed = services().close_account(require_user().id)
    sign_out()

    return jsonify(AccountClosed(
        resumes=closed.resumes,
        credit_entries=closed.credit_entries,
        purchases=closed.purchases,
        model_calls=closed.model_calls,
        profile_rows=closed.profile_rows,
        photos=closed.photos,
    ).model_dump())


@blueprint.get('/api/templates')
@document(
    summary='The layouts a resume can be printed in',
    description="""
    They differ only in layout: the same chosen content, a different page. The
    `code` is what `POST /api/resumes` takes and what the resume row remembers,
    so a resume fetched again a year later comes out looking the way it did on
    the day.

    Read from the `resume_models` table, so a layout can be retired or reworded
    without a deploy. The `.tex.j2` files themselves stay in the repository,
    where a review can read them.

    Public, like the plan catalogue: somebody deciding whether to sign up should
    be able to see what they would get.
    """,
    tags=[TAG],
    responses={200: TemplateList},
)
def list_templates() -> Any:
    return jsonify(TemplateList(
        default=DEFAULT_TEMPLATE,
        templates=[
            ResumeTemplateModel(
                code=template.code,
                name=template.name,
                blurb=template.blurb,
                preview=template.preview,
            )
            # From the table, not from the built-in list: what this deployment
            # offers is what an operator left enabled in it.
            for template in services().models.all()
        ],
    ).model_dump())


@blueprint.get('/api/templates/<code>/example.svg')
@login_required
@document(
    summary='One layout, as a picture of a finished page',
    description="""
    The layout rendered through the same template and compiled by the same
    compiler that produces the finished article, then drawn as an SVG — so
    choosing a layout is looking at a page rather than at a sketch of one.

    **The person on it is fictional and the same for everybody.** A preview
    built from the visitor's own profile showed a blank sheet to exactly the
    people who had not filled one in yet, and read a name and a phone number to
    answer a question about typography.

    An SVG rather than a PDF: a PDF arrives wrapped in the browser's own viewer,
    and on a phone frequently does not render inline at all. The vector is the
    compiler's own output, sharp at any zoom, and roughly 8 KB gzipped.

    No model runs. Cached on disk per layout and language, in a folder the
    compiler sweeps daily. Answers 503 where there is no LaTeX or no Poppler,
    which is what `compiler_available` reports on the profile.
    """,
    tags=[TAG],
    responses={401: ErrorResponse, 404: ErrorResponse, 503: ErrorResponse},
)
def template_example(code: str) -> Any:
    pieces = services()
    template = pieces.models.find(code)

    if template is None:
        return _fail(f'{code!r} is not a template.', 404)

    if not pieces.example.is_available:
        return _fail('This server cannot build the example.', 503)

    language = request.args.get('language', default='en')
    language = language if language in LANGUAGES else 'en'

    try:
        # No owner: the example is one fictional resume, shared by every
        # account, which is why it is cached once rather than per person.
        path = pieces.example.path(template.code, language)
    except Exception as failure:  # noqa: BLE001 - a preview must not 500 the page
        log.warning('Could not build the %s example: %s', code, failure)

        return _fail('Could not build the example for this template right now.', 503)

    return send_file(
        path,
        mimetype='image/svg+xml',
        as_attachment=False,
        download_name=f'exemplo-{template.code}.svg',
    )


@blueprint.post('/api/postings/import')
@login_required
@document(
    summary='Open a link and read the job posting out of the page',
    description="""
    Headless Chromium opens the address, and a cheap model is then asked one
    narrow question about what came back: is this one specific vacancy, and if
    so, which part of the page is the advert? The advert is returned copied
    verbatim, with the page's navigation and banners removed.

    **This step is strict, and it is the only place in this API that is.** The
    posting gate in front of a generation fails *open* — text a person pasted is
    text they were looking at, and an outage in the classifier must not refuse
    paying work. Nothing here has that warrant: a browser pointed at a URL comes
    back just as confidently from a list of eighty vacancies, a login wall, a
    cookie notice or a 404. So this fails *closed*, and refuses three ways: the
    model has to say yes, what it hands back has to be long enough to be an
    advert, and the words in it have to actually be on the page — which is what
    catches a model writing a plausible posting for a page that has none.

    A refusal is a 422 carrying the classifier's own sentence about what the page
    actually is, which is what the page shows before offering to paste instead.

    **On what this server will open.** Only http and https, only standard ports,
    and only hostnames that resolve to public addresses — checked before
    navigating and again on every request the page makes, so a redirect cannot
    reach a private network. Anything else is a 422.

    The returned `job_posting` is editable before it is generated from. It came
    out of a page nobody here controls, so treating it as final would be trusting
    a stranger's markup with somebody's credit.
    """,
    tags=[TAG],
    request=PostingImportRequest,
    responses={
        200: ImportedPostingModel,
        401: ErrorResponse,
        422: ErrorResponse,
        429: ErrorResponse,
        502: ErrorResponse,
        503: ErrorResponse,
    },
)
def import_posting() -> Any:
    pieces = services()

    try:
        payload = PostingImportRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return _fail(_first_validation_message(error), 422)

    if not pieces.import_posting.is_available:
        return _fail(
            'This server cannot open links. Paste the posting text.', 503
        )

    # The ceiling on this route -- a browser launch and a model call, both
    # triggered by typing an address -- is in `throttling.py` with every other
    # one. It used to be three lines here, which is why the routes nobody
    # thought about had none.

    try:
        imported = pieces.import_posting(
            payload.link, language=payload.language, owner=current_owner()
        )
    except (AddressNotAllowed, NotAJobPosting) as refused:
        # The address is wrong, or the page is not a vacancy. Both are about
        # what was submitted, and both are final until it changes.
        return _fail(str(refused), 422)
    except FetchingUnavailable as missing:
        return _fail(str(missing), 503)
    except PostingNotVerified as unverified:
        # Fetched fine, could not be checked. Retryable, and deliberately not a
        # 422: telling somebody their link is not a vacancy when the truth is
        # that nothing could look at it is an argument they cannot win.
        return _fail(str(unverified), 503)
    except PageUnreachable as unreachable:
        return _fail(str(unreachable), 502)

    return jsonify(ImportedPostingModel.of(imported).model_dump())


@blueprint.post('/api/postings/reading')
@login_required
@document(
    summary='Read a posting with a cheap model, before paying to answer it',
    description="""
    One call to the price-ordered chain — Nova Lite first, the same chain the
    posting gate uses — which reports what the role is, what it pays, and how
    well the profile in this deployment fits it, scored 0 to 10.

    It is stored and returned with an id. That is deliberate: the call costs
    money, the answer is not deterministic, and the number somebody decided on
    should not quietly change between being read and being acted on. Pass the id
    back as `insight_id` when generating.

    Nothing here reaches the resume. The generator receives the posting text, as
    it always did, and remains unable to claim anything the profile does not
    back.

    A pay range is either quoted from the posting or estimated by the model, and
    `pay_is_stated` is which. A page that shows both the same way is lying about
    which one it has.
    """,
    tags=[TAG],
    request=PostingReadingRequest,
    responses={
        200: JobInsightModel,
        401: ErrorResponse,
        422: ErrorResponse,
        429: ErrorResponse,
        503: ErrorResponse,
    },
)
def read_posting() -> Any:
    pieces = services()

    try:
        payload = PostingReadingRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return _fail(_first_validation_message(error), 422)

    if not pieces.read_posting.is_available:
        return _fail('No small model is configured on this server.', 503)

    # Metered in `throttling.py`: a model call somebody can trigger by typing,
    # so a form that fired one per keystroke would be a way to spend the
    # deployment's money quickly.

    try:
        insight = pieces.read_posting(
            payload.job_posting,
            language=payload.language,
            link=payload.link,
            owner=current_owner(),
        )
    except PostingUnreadable as unreadable:
        return _fail(str(unreadable), 503)

    return jsonify(JobInsightModel.of(insight).model_dump())


@blueprint.post('/api/postings/questions')
@login_required
@document(
    summary='What to ask the candidate before writing this resume',
    description="""
    One call to the price-ordered chain, comparing the posting against what this
    account has written about itself. It answers with the named things the
    posting asks for that the profile does not show, each as a question that can
    be answered yes or no.

    It exists because a profile is always out of date. The generator may only
    claim what the profile backs, which is what keeps a resume honest and is
    also what costs somebody a job they were qualified for: the posting asks for
    BigQuery, the profile never mentioned it, and the page reports a gap to
    somebody who has used it for years.

    A yes belongs in the profile, not in the generation request. Write it with
    `PUT /api/profile/skills` before generating, and the resume picks it up the
    way it picks up everything else about this person. Nothing here reaches the
    generator by itself.

    An empty list is the usual answer and a complete one. So is the answer when
    no small model is configured: asking is an improvement on the way to a
    resume, never a gate in front of one.
    """,
    tags=[TAG],
    request=ProfileQuestionsRequest,
    responses={
        200: ProfileQuestions,
        401: ErrorResponse,
        422: ErrorResponse,
        429: ErrorResponse,
    },
)
def profile_questions() -> Any:
    pieces = services()

    try:
        payload = ProfileQuestionsRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return _fail(_first_validation_message(error), 422)

    questions = pieces.ask_about_profile(
        payload.job_posting,
        language=payload.language,
        owner=current_owner(),
    )

    # Validated rather than constructed: what comes back is a list of plain
    # dictionaries from the use case, and this is the boundary that turns them
    # into the published shape.
    return jsonify(ProfileQuestions.model_validate({'questions': questions}).model_dump())


@blueprint.get('/api/postings/reading/<uuid:insight_id>')
@login_required
@document(
    summary='One reading, as it was shown',
    description="""
    The stored reading, scoped to whoever owns it. What was on screen when
    somebody decided to spend a credit, rather than what a model would answer
    now.
    """,
    tags=[TAG],
    responses={200: JobInsightModel, 401: ErrorResponse, 404: ErrorResponse},
)
def posting_reading(insight_id: UUID) -> Any:
    pieces = services()
    insight = pieces.insights.find_public(str(insight_id), owner=current_owner())

    if insight is None:
        return _fail('That reading does not exist.', 404)

    return jsonify(JobInsightModel.of(insight).model_dump())


@blueprint.post('/api/resumes')
@login_required
@document(
    summary='Generate a resume for a job posting',
    description="""
    Records the request and returns its id. It does not wait for the resume: the
    model takes 15 to 90 seconds and the LaTeX compilation adds to that, so the
    work happens on a background thread and the state is polled at
    `/api/resumes/{resume_id}/state`.

    In synchronous mode (`RESUME_BACKGROUND=false`) the answer already carries the
    settled status, and a failure arrives as a 500 with the reason.

    `template` names the layout, from `GET /api/templates`; one this deployment
    does not offer is a 422 rather than a quiet substitution. `insight_id` is the
    reading the person was shown before deciding, and it is recorded with the
    resume so the two can be looked at together afterwards.

    **A reading answers once.** A second request carrying an `insight_id` that
    already produced a resume is refused with 409 and the id of that resume,
    rather than charged: a double-click, a refreshed tab and a retried request
    all look like this, and each of them would spend a credit on a decision
    somebody made once.
    """,
    tags=[TAG],
    request=GenerationRequest,
    responses={
        200: GenerationAccepted,
        401: ErrorResponse,
        402: ErrorResponse,
        409: ErrorResponse,
        422: ErrorResponse,
        429: ErrorResponse,
        500: ErrorResponse,
    },
)
def generate() -> Any:
    pieces = services()

    # JSON only, and no form fallback. A cross-site HTML form can post
    # url-encoded fields with no preflight; it cannot post application/json. That
    # is one more thing standing between a hostile page and this endpoint, and
    # nothing legitimate was using the form path.
    try:
        payload = GenerationRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return _fail(_first_validation_message(error), 422)

    owner = current_owner()

    # Checked before the record exists, so a refusal leaves nothing behind to
    # clean up and the answer can say what it would cost to proceed.
    try:
        pieces.billing.require_credit(owner)
    except InsufficientCredits as short:
        return jsonify(ErrorResponse(
            error=f'Out of credits. Balance: {short.balance}. Choose a plan to continue.',
        ).model_dump()), 402

    # Nothing to build from is refused here, before the record and before the
    # credit: with an empty profile the model is being asked to choose from
    # nothing, and the two things it can return are a page with a name on it or
    # an invention. See `domain/readiness.py`.
    reader = pieces.profile.for_owner(owner)

    if not has_material(reader.material(payload.language), reader.skills()):
        # English, like every other message this API returns: the page that
        # shows this to a person words it in whichever of the three languages
        # they are reading, and does it in a dialog rather than a red line.
        return _fail(
            'This profile has nothing to build from. Add an experience, a '
            'project or your skills before generating.',
            422,
        )

    # One resume per reading. A second POST carrying the same `insight_id` is a
    # double-click, a refreshed tab or a retried request — the decision was made
    # once and the credit was spent once, and the honest answer is to point at
    # what that decision already produced rather than to charge for it again.
    #
    # The screen disables its button for the same reason; this is the half that
    # holds when the button is not the thing making the request.
    reading = _own_insight(payload.insight_id, owner)

    if reading is not None:
        already = pieces.repository.for_insight(reading, owner=owner)

        if already is not None:
            # The public id, not the row's own number: this string is for a
            # client to open the résumé with, and the internal one addresses
            # nothing it can reach.
            return jsonify(ErrorResponse(
                error=(
                    f'This vacancy has already been answered, as resume '
                    f'{already.public_id}. Open it, or read the posting again to '
                    'generate another.'
                ),
            ).model_dump()), 409

    # The real title comes from the model; until then, something recognisable in
    # the history list.
    first_line = re.split(r'[\r\n]', payload.job_posting, maxsplit=1)[0].strip() or 'Resume'

    # A template this deployment does not offer is refused rather than silently
    # swapped: somebody chose a layout, and quietly printing another one is a
    # worse answer than saying the choice did not arrive.
    if pieces.models.find(payload.template) is None:
        return _fail(f'{payload.template!r} is not a template.', 422)

    created = pieces.repository.create(
        title=first_line[:120],
        language=payload.language,
        job_posting=payload.job_posting,
        notes=payload.notes,
        owner=owner,
        template=payload.template,
        # Already checked to be theirs: an id in a body is a number somebody can
        # change, and a resume pointing at somebody else's reading would leak
        # the fact that it exists.
        insight_id=reading,
    )

    # Charged on request rather than on delivery: this is the moment the queue
    # accepts work and the model call becomes inevitable. A failure refunds it.
    try:
        pieces.billing.charge(owner, created.id)
    except InsufficientCredits as short:
        # Lost a race with another tab. The record is marked rather than deleted,
        # so the history shows what happened instead of a gap.
        pieces.repository.mark(created.id, ResumeStatus.FAILED, error='Out of credits.')

        return jsonify(ErrorResponse(
            error=f'Out of credits. Balance: {short.balance}.',
        ).model_dump()), 402

    if pieces.settings.background:
        pieces.queue.submit(created.id)

        # The client is answered with the UUID and polls with it; the queue was
        # handed the key, because that is what every row inside points at.
        return jsonify(GenerationAccepted(id=created.public_id, status='running').model_dump())

    pieces.queue.run_now(created.id)
    resume = pieces.repository.find(created.id)
    failed = resume is not None and resume.status is ResumeStatus.FAILED

    return (
        jsonify(GenerationAccepted(
            id=created.public_id,
            status=resume.status.value if resume else 'failed',
            error=resume.error if resume else 'The record disappeared.',
        ).model_dump()),
        500 if failed else 200,
    )


@blueprint.get('/healthz')
@document(
    summary='Liveness',
    description="""
    Is this process up and serving? The cheapest route here: no session, no
    database, no model — a check that touched Postgres would turn a slow query
    into a restart loop, which is the outage a health check exists to prevent.
    """,
    tags=['operations'],
    responses={200: Liveness},
)
def liveness() -> Any:
    """Is this process up and serving?

    Deliberately the cheapest thing in the application: no session, no database,
    no model. That is what a liveness check is for -- it answers "is this
    container worth sending traffic to", and a check that touches Postgres turns
    a slow query into a restart loop, which is the outage a health check was
    supposed to prevent.

    Readiness is a different question and is not answered here. The application
    migrates on boot and only then binds, so a process that answers this has
    already finished the part that could fail.
    """
    return jsonify(Liveness(status='ok', version=services().settings.version).model_dump()), 200


@blueprint.get('/api/plans')
@document(
    summary='The plans on offer',
    description="""
    Prices are in cents of BRL. `credits_per_resume` is what one generation
    costs, so a client never has to assume it is one.

    Open on purpose: somebody deciding whether to sign up has to be able to see
    what it costs first.
    """,
    tags=['billing'],
    responses={200: PlanList},
)
def list_plans() -> Any:
    return jsonify(PlanList(
        plans=[
            PlanModel(
                code=plan.code,
                name=plan.name,
                credits=plan.credits,
                price_cents=plan.price_cents,
                price_per_resume_cents=round(plan.price_per_resume_cents, 2),
                blurb=plan.blurb,
                recurring=plan.recurring,
                months=plan.months,
                instalment_cents=round(plan.instalment_cents, 2),
                total_credits=plan.total_credits,
                highlighted=plan.highlighted,
            )
            for plan in PLANS
        ],
        credits_per_resume=CREDITS_PER_RESUME,
        payment=_payment_config(),
    ).model_dump())


def _payment_config() -> PaymentConfig:
    """What the checkout page is allowed to know about the provider.

    Read from the gateway rather than from the settings, so a provider that is
    half-configured -- a public key with no secret one behind it -- reports no
    card rather than a card form that tokenises and then cannot charge.
    """
    pieces = services()
    browser = pieces.gateway.browser_config()
    charging = pieces.gateway.name if pieces.gateway.is_available() else ''

    return PaymentConfig(
        provider=browser.get('provider', '') or charging,
        public_key=browser.get('public_key', ''),
        card_enabled=bool(browser.get('public_key')),
        test_mode=pieces.settings.mercadopago_test_mode,
    )


@blueprint.get('/api/credits')
@login_required
@document(
    summary='The balance, and how it got there',
    description="""
    `enabled` is false when generations are not metered — an instance with no
    sign-in has no customer to meter. The history is the ledger: every grant,
    every generation and every refund, newest first.
    """,
    tags=['billing'],
    responses={200: CreditBalance, 401: ErrorResponse},
)
def credit_balance() -> Any:
    pieces = services()
    owner = current_owner()

    return jsonify(CreditBalance(
        enabled=pieces.billing.is_enabled,
        balance=pieces.billing.balance(owner),
        credits_per_resume=CREDITS_PER_RESUME,
        history=[CreditEntryModel.model_validate(entry.as_dict())
                 for entry in pieces.billing.history(owner)],
    ).model_dump())


@blueprint.get('/api/referrals')
@login_required
@document(
    summary='The invite link, and who has used it',
    description="""
    The code is minted the first time this is read rather than at registration:
    most accounts never open this page, and a code per account would be a write
    and a unique index entry for a feature they will not use.

    `rewarded` and `pending` are shown apart on purpose. They are the difference
    between "nobody is clicking" and "they click and do not buy", which are two
    problems with nothing in common.
    """,
    tags=['billing'],
    responses={200: ReferralSummaryModel, 401: ErrorResponse},
)
def referrals() -> Any:
    pieces = services()
    owner = current_owner()

    if owner is None:
        return _fail('Entre para ter um link de indicação.', 401)

    summary = pieces.referrals.summary(owner)

    return jsonify(ReferralSummaryModel(
        code=summary.code,
        # Built from the configured origin rather than from the request. A link
        # made out of the Host header is a link an attacker can point at their
        # own domain by sending one request with a forged header, and this one
        # is meant to be copied and shared.
        link=link_for(summary.code, pieces.settings.oidc_redirect_base),
        reward=summary.reward,
        rewarded=summary.rewarded,
        pending=summary.pending,
        earned=summary.earned,
        invited=[
            InvitedModel(name=one.name, joined_at=one.joined_at, rewarded_at=one.rewarded_at)
            for one in summary.invited
        ],
    ).model_dump())


@blueprint.post('/api/credits/purchase')
@login_required
@document(
    summary='Buy a plan',
    description="""
    With Appmax configured this opens a hosted checkout and answers
    `awaiting_payment` plus a `checkout_url`; the credits arrive when the payment
    is confirmed, which happens on the webhook and only after the order is
    re-read through the API.

    With no merchant credentials it fulfils immediately and says so — that is a
    demo, not a shop, and `status` tells the two apart.
    """,
    tags=['billing'],
    request=PurchaseRequest,
    responses={
        200: PurchaseResult, 401: ErrorResponse, 404: ErrorResponse, 422: ErrorResponse,
        # The provider refused or could not be reached. A gateway failure,
        # not the caller's -- and the client retries this one.
        502: ErrorResponse,
    },
)
def purchase() -> Any:
    pieces = services()
    owner = current_owner()

    try:
        payload = PurchaseRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return _fail(_first_validation_message(error), 422)

    plan = find_plan(payload.plan)

    if plan is None or plan.code == 'free':
        return _fail(f'{payload.plan!r} is not a plan that can be bought.', 404)

    if not pieces.billing.is_enabled or owner is None:
        return _fail('This instance does not charge credits.', 422)

    identity = current_identity() or {}

    try:
        started = pieces.purchases.start(owner=owner, email=identity.get('email', ''), plan=plan)
    except PaymentFailed as failure:
        # The provider refused before anyone was charged. Its reason is written
        # for an operator, so it is logged and not repeated to the buyer.
        log.warning('Could not start a purchase of %s: %s', plan.code, failure)

        return _fail('Could not open the checkout right now. Try again in a few minutes.', 502)

    return jsonify(PurchaseResult(
        plan=started.plan,
        credits=started.credits,
        balance=started.balance,
        status=started.status,
        checkout_url=started.checkout_url,
        message=started.message,
    ).model_dump())


@blueprint.post('/api/checkout')
@login_required
@document(
    summary='Open a payment for a plan',
    description="""
    Two ways to pay, and they behave differently on purpose.

    **Pix** is charged here: the answer carries a QR code, a copy-and-paste
    string and an expiry, and the buyer never leaves the page. Poll
    `/api/checkout/{purchase_id}` while they pay.

    **Card** is charged here too, from the token the provider SDK produced in
    the browser: the answer is `paid` or `refused` and the buyer never leaves. The
    card number never reaches this server — the page sends the pan and the CVV
    straight to the provider and posts back only a single-use token.

    With no merchant credentials configured, both fulfil immediately and say so.
    """,
    tags=['billing'],
    request=CheckoutRequest,
    responses={
        200: CheckoutResponse,
        401: ErrorResponse,
        404: ErrorResponse,
        422: ErrorResponse,
        502: ErrorResponse,
    },
)
def open_checkout() -> Any:
    pieces = services()
    owner = current_owner()
    identity = current_identity() or {}

    try:
        payload = CheckoutRequest.model_validate(request.get_json(silent=True) or {})
    except ValidationError as error:
        return _fail(_first_validation_message(error), 422)

    plan = find_plan(payload.plan)

    if plan is None or plan.code == 'free':
        return _fail(f'{payload.plan!r} is not a plan that can be bought.', 404)

    if not pieces.billing.is_enabled or owner is None:
        return _fail('This instance does not charge credits.', 422)

    buyer = Buyer(
        name=payload.name or identity.get('name', ''),
        email=payload.email or identity.get('email', ''),
        phone=payload.phone,
        document=payload.document,
        # What the page saw, when it sent it. The provider scores the buyer's
        # address, and behind a proxy the connecting address is the proxy's --
        # so the browser's reading wins, and the connection is the fallback for
        # a client that did not run the script.
        ip=payload.ip.strip() or _buyer_ip(),
    )

    if not buyer.digits_document:
        # Both providers ask for it on both paths, and a checkout opened
        # without one fails at the provider with a message written for an
        # operator rather than for a buyer.
        return _fail('This payment needs the buyer\'s CPF.', 422)

    if payload.method == 'card' and not payload.card_token.strip():
        return _fail(
            'This card was not tokenised. The page has to run the provider SDK and '
            'send the token it produces.',
            422,
        )

    try:
        checkout = pieces.checkout.open(
            owner=owner,
            plan=plan,
            method=payload.method,
            buyer=buyer,
            card=Card(
                token=payload.card_token,
                installments=payload.installments,
                method=payload.card_method,
                issuer=payload.card_issuer,
                device_id=payload.device_id,
            ),
        )
    except PaymentUnavailable as failure:
        # The provider could not be reached, or was and answered 429 or 5xx.
        # Waiting helps, so the buyer is told to wait.
        log.warning('The provider was unavailable for %s of %s: %s', payload.method, plan.code, failure)

        return _fail('Could not open the payment right now. Try again in a few minutes.', 502)
    except PaymentFailed as failure:
        # The provider refused, and asking again in a minute will not change
        # that: an expired token, a card it will not take, a malformed body.
        #
        # Caught *after* `PaymentUnavailable`, which is a subclass of this. The
        # two were one handler and both answered "try again in a few minutes",
        # which is the wrong sentence for the commonest case by far -- a card
        # the provider would not accept -- and sends somebody to wait instead
        # of to check the number. The domain draws this line deliberately; see
        # `domain/errors.py`.
        log.warning('The provider refused a %s for %s: %s', payload.method, plan.code, failure)

        return _fail(
            'The payment was refused. Nothing was charged — check the details '
            'and try again, or pay by Pix.'
            if payload.method == 'card'
            else 'Could not open the payment. Nothing was charged — try again, '
                 'or use another method.',
            422,
        )

    return jsonify(CheckoutResponse(
        purchase_id=checkout.purchase_id,
        plan=checkout.plan,
        credits=checkout.credits,
        cents=checkout.cents,
        method=checkout.method,
        status=checkout.status,
        pix_qrcode=checkout.pix_qrcode,
        pix_code=checkout.pix_code,
        pix_expires_at=checkout.pix_expires_at,
        order_id=checkout.order_id,
        order_status=checkout.order_status,
        message=checkout.message,
    ).model_dump())


@blueprint.get('/api/checkout/<uuid:purchase_id>')
@login_required
@document(
    summary='Whether a payment has arrived',
    description="""
    Polled while a Pix is open. It asks the provider directly rather than
    trusting a webhook to have arrived — a webhook that never comes is a
    customer who paid and got nothing — and grants the credits at most once,
    whichever path gets there first.
    """,
    tags=['billing'],
    responses={200: CheckoutStatus, 401: ErrorResponse},
)
def checkout_status(purchase_id: UUID) -> Any:
    pieces = services()
    owner = current_owner()

    if owner is None:
        return jsonify(CheckoutStatus(status='unknown').model_dump())

    return jsonify(CheckoutStatus.model_validate(
        pieces.checkout.status(owner, str(purchase_id))
    ).model_dump())


@blueprint.delete('/api/checkout/<uuid:purchase_id>')
@login_required
@document(
    summary='Call off a payment nobody made',
    description="""
    For a buyer who opened a Pix and then changed their mind — switched to a
    card, or closed the page. The charge is cancelled at the provider and the
    purchase is closed here.

    It matters because an abandoned Pix stays payable. A QR code still sitting
    in somebody's banking app can be paid a day later, after they already paid
    by card: two payments for one plan, the second arriving with nothing
    waiting for it.

    Answers 200 either way. `cancelled` says this call closed it; `kept` says
    there was nothing to close — already paid, already closed, or not this
    account's. Nothing here is worth failing a request over, and a payment
    that arrived in the meantime stays paid.
    """,
    tags=['billing'],
    responses={200: CheckoutClosed, 401: ErrorResponse},
)
def close_checkout(purchase_id: UUID) -> Any:
    pieces = services()
    owner = current_owner()

    if owner is None:
        return jsonify(CheckoutClosed(status='kept').model_dump())

    cancelled = pieces.checkout.abandon(owner, str(purchase_id))

    return jsonify(CheckoutClosed(status='cancelled' if cancelled else 'kept').model_dump())


def _buyer_ip() -> str:
    """The buyer's address, for the provider's fraud score.

    Behind a proxy ``remote_addr`` is the proxy, so the first hop of
    ``X-Forwarded-For`` is used when it is there. It is client-controlled and
    therefore not to be trusted for anything that matters — this feeds a score,
    not a decision this application makes.
    """
    forwarded = request.headers.get('X-Forwarded-For', '')

    return (forwarded.split(',')[0].strip() or request.remote_addr or '127.0.0.1')


@blueprint.get('/api/resumes')
@login_required
@document(
    summary='List past generations',
    description="""
    Newest first, with how many claims did not line up with the profile. Scoped
    to the caller when sign-in is configured.
    """,
    tags=[TAG],
    responses={200: ResumeList, 401: ErrorResponse},
)
def list_resumes() -> Any:
    how_many = request.args.get('limit', default=20, type=int)
    resumes = services().repository.latest(max(1, min(how_many, 50)), owner=current_owner())

    return jsonify(ResumeList(
        count=len(resumes),
        resumes=[ResumeSummary.of(resume) for resume in resumes],
    ).model_dump())


@blueprint.get('/api/resumes/<uuid:resume_id>/state')
@login_required
@document(
    summary='Where a generation stands',
    description="""
    What the page polls while the thread works. `latex` and `content` are null
    while the status is `running`; when it is `failed`, `error` says why.
    """,
    tags=[TAG],
    responses={200: ResumeState, 401: ErrorResponse, 404: ErrorResponse},
)
def resume_state(resume_id: UUID) -> Any:
    resume = services().repository.find_public(str(resume_id), owner=current_owner())

    if resume is None:
        return _fail('Resume not found.', 404)

    return jsonify(ResumeState.of(resume).model_dump())


@blueprint.get('/api/resumes/<uuid:resume_id>')
@login_required
@document(
    summary='One whole generation',
    description='The chosen content, the LaTeX source, and the posting that asked for it.',
    tags=[TAG],
    responses={200: ResumeDetail, 401: ErrorResponse, 404: ErrorResponse},
)
def resume_detail(resume_id: UUID) -> Any:
    pieces = services()
    resume = pieces.repository.find_public(str(resume_id), owner=current_owner())

    if resume is None:
        return _fail('Resume not found.', 404)

    # `?language=` picks a translation. The resume itself is written once, in the
    # language it was asked for; the other two are said again afterwards by a
    # cheaper model and stored beside it. A language with no translation gets
    # the original rather than an error — the document exists, and refusing to
    # show it because it is not in Spanish yet would be absurd.
    # Read before the swap below: `written` is the language the resume was
    # generated in, and after a translation is put in place `resume.language` is
    # the one being *shown*. Conflating the two makes the list of what exists
    # name the same language twice.
    written = resume.language
    asked = request.args.get('language', default=written)
    # Allowlisted like every other language parameter on this surface. It only
    # reaches a lookup today, but a query string that flows into anything should
    # arrive as one of three known values, not as whatever was typed.
    wanted = asked if asked in LANGUAGES else written

    if wanted != written:
        found = pieces.translations.find(resume.id, wanted)

        if found is not None:
            content, latex = found
            resume = replace(resume, content=content, latex=latex, language=wanted)

    return jsonify(ResumeDetail.of(
        resume, languages=[written, *pieces.translations.languages(resume.id)],
    ).model_dump())


@blueprint.get('/api/resumes/<uuid:resume_id>.pdf')
@login_required
@document(
    summary='Download the PDF',
    description="""
    Serves the compiled file. The compilation folder is swept after a day, so an
    older resume is recompiled from its stored LaTeX: that costs no model call
    and gives an identical result, because the model was never part of that step.
    """,
    tags=[TAG],
    responses={200: None, 401: ErrorResponse, 404: ErrorResponse},
    produces='application/pdf',
)
def resume_pdf(resume_id: UUID) -> Any:
    pieces = services()
    resume = pieces.repository.find_public(str(resume_id), owner=current_owner())

    if resume is None:
        return _fail('Resume not found.', 404)

    wanted = request.args.get('language', default=resume.language)
    translated = (
        pieces.translations.find(resume.id, wanted) if wanted != resume.language else None
    )

    if translated is not None:
        # A translation is a different document, so it is compiled from its own
        # stored LaTeX. Not cached against the resume's token: that one belongs
        # to the original, and one token cannot point at two PDFs.
        _, latex = translated

        return send_file(
            pieces.compiler.compile(latex),
            mimetype='application/pdf',
            as_attachment=False,
            download_name=f'{_file_name(resume.title)}-{wanted}.pdf',
        )

    path = pieces.compiler.find_pdf(resume.token)

    if path is None:
        if not resume.latex.strip():
            return _fail('This resume never became a file.', 404)

        path = pieces.compiler.compile(resume.latex)
        pieces.repository.update(resume.id, token=path.parent.name)

    return send_file(
        path,
        mimetype='application/pdf',
        as_attachment=False,
        download_name=f'{_file_name(resume.title)}.pdf',
    )


def _file_name(title: str) -> str:
    # An accent becomes its unaccented letter rather than a hyphen: "Resume
    # Engineer, Curacao" keeps its letters instead of downloading as
    # `cura-ao`, which is what stripping non-ASCII to hyphens produces.
    unaccented = unicodedata.normalize('NFKD', title or 'resume').encode('ascii', 'ignore').decode()
    cleaned = re.sub(r'[^a-z0-9]+', '-', unaccented.lower()).strip('-')

    return cleaned[:60] or 'resume'
