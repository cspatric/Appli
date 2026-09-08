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
from typing import Any

from flask import Blueprint, jsonify, request, send_file
from pydantic import ValidationError

from ...application.billing import CREDITS_PER_RESUME
from ...application.checkout import Buyer
from ...config import LANGUAGES
from ...domain.errors import InsufficientCredits, PaymentFailed
from ...domain.models import ResumeStatus
from ...domain.plans import PLANS, find_plan
from ...domain.ports import EDITABLE_SECTIONS
from .openapi import document
from .schemas import (
    CheckoutRequest,
    CheckoutResponse,
    CheckoutStatus,
    CreditBalance,
    CreditEntryModel,
    ErrorResponse,
    GenerationAccepted,
    GenerationRequest,
    PlanList,
    PlanModel,
    ProfileEntry,
    ProfileOverview,
    ProfileProject,
    ProfileSectionUpdate,
    PurchaseRequest,
    PurchaseResult,
    ResumeDetail,
    ResumeList,
    ResumeState,
    ResumeSummary,
    SavedSection,
)
from .security import current_identity, current_owner, login_required, services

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
    # The profile is multilingual; a page showing it should be able to ask for
    # the language it is displaying in.
    language = request.args.get('language', default='en')
    language = language if language in LANGUAGES else 'en'
    material = pieces.profile.material(language)

    return jsonify(ProfileOverview(
        header=pieces.profile.header(language),
        skills=pieces.profile.skills(),
        experience=[ProfileEntry.model_validate(entry) for entry in material.experience],
        education=[ProfileEntry.model_validate(entry) for entry in material.education],
        courses=[ProfileEntry.model_validate(entry) for entry in material.courses],
        certificates=[ProfileEntry.model_validate(entry) for entry in material.certificates],
        projects=[ProfileProject.model_validate(entry) for entry in material.projects],
        compiler_available=pieces.compiler.is_available(),
    ).model_dump())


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
    `courses`, `certificates`, `projects`.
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

    pieces.profile_editor.replace_section(section, content, language=language)

    return jsonify(SavedSection(
        section=section,
        saved=len(content) if isinstance(content, (list, dict)) else 0,
    ).model_dump())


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
        return payload.languages

    if section == 'projects':
        return None if payload.projects is None else [item.model_dump() for item in payload.projects]

    return None if payload.entries is None else [item.model_dump() for item in payload.entries]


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
    """,
    tags=[TAG],
    request=GenerationRequest,
    responses={
        200: GenerationAccepted,
        401: ErrorResponse,
        402: ErrorResponse,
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

    if not pieces.rate_limiter.allow(request.remote_addr or 'unknown'):
        return _fail('Too many generations in a row. Try again shortly.', 429)

    owner = current_owner()

    # Checked before the record exists, so a refusal leaves nothing behind to
    # clean up and the answer can say what it would cost to proceed.
    try:
        pieces.billing.require_credit(owner)
    except InsufficientCredits as short:
        return jsonify(ErrorResponse(
            error=f'Sem créditos. Saldo: {short.balance}. Escolha um plano para continuar.',
        ).model_dump()), 402

    # The real title comes from the model; until then, something recognisable in
    # the history list.
    first_line = re.split(r'[\r\n]', payload.job_posting, maxsplit=1)[0].strip() or 'Resume'

    resume_id = pieces.repository.create(
        title=first_line[:120],
        language=payload.language,
        job_posting=payload.job_posting,
        notes=payload.notes,
        owner=owner,
    )

    # Charged on request rather than on delivery: this is the moment the queue
    # accepts work and the model call becomes inevitable. A failure refunds it.
    try:
        pieces.billing.charge(owner, resume_id)
    except InsufficientCredits as short:
        # Lost a race with another tab. The record is marked rather than deleted,
        # so the history shows what happened instead of a gap.
        pieces.repository.mark(resume_id, ResumeStatus.FAILED, error='Sem créditos.')

        return jsonify(ErrorResponse(
            error=f'Sem créditos. Saldo: {short.balance}.',
        ).model_dump()), 402

    if pieces.settings.background:
        pieces.queue.submit(resume_id)

        return jsonify(GenerationAccepted(id=resume_id, status='running').model_dump())

    pieces.queue.run_now(resume_id)
    resume = pieces.repository.find(resume_id)
    failed = resume is not None and resume.status is ResumeStatus.FAILED

    return (
        jsonify(GenerationAccepted(
            id=resume_id,
            status=resume.status.value if resume else 'failed',
            error=resume.error if resume else 'The record disappeared.',
        ).model_dump()),
        500 if failed else 200,
    )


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
                highlighted=plan.highlighted,
            )
            for plan in PLANS
        ],
        credits_per_resume=CREDITS_PER_RESUME,
    ).model_dump())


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
    responses={200: PurchaseResult, 401: ErrorResponse, 404: ErrorResponse, 422: ErrorResponse},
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
        return _fail('Esta instância não cobra créditos.', 422)

    identity = current_identity() or {}

    try:
        started = pieces.purchases.start(owner=owner, email=identity.get('email', ''), plan=plan)
    except PaymentFailed as failure:
        # The provider refused before anyone was charged. Its reason is written
        # for an operator, so it is logged and not repeated to the buyer.
        log.warning('Could not start a purchase of %s: %s', plan.code, failure)

        return _fail('Não consegui abrir o checkout agora. Tente de novo em alguns minutos.', 502)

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

    **Card** answers `redirect` and a `checkout_url` for the provider's hosted
    page. The card number never reaches this server — taking one would put it in
    PCI scope to sell a PDF.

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
        return _fail('Esta instância não cobra créditos.', 422)

    buyer = Buyer(
        name=payload.name or identity.get('name', ''),
        email=payload.email or identity.get('email', ''),
        phone=payload.phone,
        document=payload.document,
        ip=_buyer_ip(),
    )

    if payload.method == 'pix' and not buyer.digits_document:
        # Appmax asks for it, and a Pix opened without one fails at the provider
        # with a message written for an operator rather than a buyer.
        return _fail('O Pix precisa do CPF.', 422)

    try:
        checkout = pieces.checkout.open(owner=owner, plan=plan, method=payload.method, buyer=buyer)
    except PaymentFailed as failure:
        log.warning('Could not open a %s checkout for %s: %s', payload.method, plan.code, failure)

        return _fail('Não consegui abrir o pagamento agora. Tente de novo em alguns minutos.', 502)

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
        checkout_url=checkout.checkout_url,
        message=checkout.message,
    ).model_dump())


@blueprint.get('/api/checkout/<int:purchase_id>')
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
def checkout_status(purchase_id: int) -> Any:
    pieces = services()
    owner = current_owner()

    if owner is None:
        return jsonify(CheckoutStatus(status='unknown').model_dump())

    return jsonify(CheckoutStatus.model_validate(
        pieces.checkout.status(owner, purchase_id)
    ).model_dump())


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


@blueprint.get('/api/resumes/<int:resume_id>/state')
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
def resume_state(resume_id: int) -> Any:
    resume = services().repository.find(resume_id, owner=current_owner())

    if resume is None:
        return _fail('Resume not found.', 404)

    return jsonify(ResumeState.of(resume).model_dump())


@blueprint.get('/api/resumes/<int:resume_id>')
@login_required
@document(
    summary='One whole generation',
    description='The chosen content, the LaTeX source, and the posting that asked for it.',
    tags=[TAG],
    responses={200: ResumeDetail, 401: ErrorResponse, 404: ErrorResponse},
)
def resume_detail(resume_id: int) -> Any:
    resume = services().repository.find(resume_id, owner=current_owner())

    if resume is None:
        return _fail('Resume not found.', 404)

    return jsonify(ResumeDetail.of(resume).model_dump())


@blueprint.get('/api/resumes/<int:resume_id>.pdf')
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
def resume_pdf(resume_id: int) -> Any:
    pieces = services()
    resume = pieces.repository.find(resume_id, owner=current_owner())

    if resume is None:
        return _fail('Resume not found.', 404)

    path = pieces.compiler.find_pdf(resume.token)

    if path is None:
        if not resume.latex.strip():
            return _fail('This resume never became a file.', 404)

        path = pieces.compiler.compile(resume.latex)
        pieces.repository.update(resume_id, token=path.parent.name)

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
