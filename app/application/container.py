"""The composition root.

The one place that names concrete classes. Every other module depends on ports,
which is what makes Dependency Inversion real rather than decorative: the
dependency graph is wired here, at the outermost layer, and the direction of
every arrow inside points at the domain.

It is deliberately separate from the web application, because the web is not the
only way to generate a resume: the MCP server and the evaluation suite build the
same services with no Flask in sight. Having composition in one place is what
guarantees all three use the same prompt, the same chain and the same check.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import ROOT, Settings
from ..domain.fidelity import ProfileFidelityChecker
from ..domain.ports import (
    ContentSelector,
    DocumentCompiler,
    DocumentRenderer,
    GenerationQueue,
    ProfileReader,
    ProfileWriter,
    ResumeRepository,
)
from ..infrastructure.auth.registry import build_identity_providers
from ..infrastructure.latex.compiler import LatexCompiler
from ..infrastructure.latex.renderer import LatexRenderer
from ..infrastructure.llm.factory import build_provider_chain
from ..infrastructure.payments.appmax import AppmaxClient
from ..infrastructure.persistence.postgres import Database
from ..infrastructure.persistence.postgres_credits import PostgresCreditLedger
from ..infrastructure.persistence.postgres_login_store import PostgresLoginAttemptStore
from ..infrastructure.persistence.postgres_profile import PostgresProfileRepository
from ..infrastructure.persistence.postgres_purchases import PostgresPurchases
from ..infrastructure.persistence.postgres_repository import PostgresResumeRepository
from ..infrastructure.profile.seed import seed_from_yaml
from ..infrastructure.queue.thread_queue import ThreadGenerationQueue
from ..infrastructure.rate_limit import InMemoryRateLimiter
from .billing import LOCAL_OWNER, Billing
from .content_selector import LlmContentSelector
from .checkout import CheckoutService
from .generate_resume import GenerateResume
from .purchases import Purchases
from .sign_in import SignIn

TEMPLATE_FOLDER = ROOT / 'templates'
STATIC_FOLDER = ROOT / 'static'


@dataclass(frozen=True)
class Services:
    """The assembled pieces, each held behind the port it satisfies.

    The type annotations are the ports on purpose: a caller reading this class
    sees what it may ask for, not which vendor happens to answer. One piece per
    responsibility, all built once -- the chain holds the provider order, the
    repository opens the database, and the renderer compiles the Jinja
    environment. Rebuilding those per request would be repeated work for no gain.
    """

    settings: Settings
    #: Held as both ports: the same object reads and writes, and a caller only
    #: sees the half it asked for.
    profile: ProfileReader
    profile_editor: ProfileWriter
    repository: ResumeRepository
    renderer: DocumentRenderer
    compiler: DocumentCompiler
    selector: ContentSelector
    queue: GenerationQueue
    #: The use case itself, for callers that run a half at a time -- the Celery
    #: tasks do, because retry and idempotency are decided per half.
    generator: GenerateResume
    rate_limiter: InMemoryRateLimiter
    login_rate_limiter: InMemoryRateLimiter
    sign_in: SignIn
    billing: Billing
    #: The one concrete type held here rather than a port. There is no payment
    #: use case yet to define one for, and inventing a ``PaymentGateway``
    #: protocol with a single implementation and no caller would be an interface
    #: written from a guess. It gets one when something in ``application/``
    #: charges for a resume.
    payments: AppmaxClient
    purchases: Purchases
    checkout: CheckoutService


def _build_queue(settings: Settings, use_case: GenerateResume) -> GenerationQueue:
    """Threads or a broker, by configuration.

    Imported lazily on purpose: the Celery adapter pulls in kombu and a broker
    URL, and a laptop running the default thread queue should not have to have
    them installed, let alone reachable.
    """
    if settings.queue_backend == 'celery':
        from ..infrastructure.queue.celery_queue import CeleryGenerationQueue

        return CeleryGenerationQueue(use_case)

    return ThreadGenerationQueue(use_case, settings.workers)


def build_services(settings: Settings | None = None) -> Services:
    """Wire everything together."""
    settings = settings or Settings()

    # One pool for the process, opened here and shared by every store. Opening
    # it now rather than lazily is what makes an unreachable database a startup
    # failure instead of a 500 on the first request.
    database = Database(settings.database_url)
    database.start()

    profile = PostgresProfileRepository(database)

    # The YAML file seeds the database once and is never read again.
    seed_from_yaml(profile, settings.profile)
    repository = PostgresResumeRepository(database, settings.running_timeout)
    renderer = LatexRenderer(settings, profile, TEMPLATE_FOLDER)
    compiler = LatexCompiler(settings)

    selector = LlmContentSelector(
        profile=profile,
        chain=build_provider_chain(settings),
        fidelity=ProfileFidelityChecker(profile),
    )
    sign_in = SignIn(
        providers=build_identity_providers(settings),
        attempts=PostgresLoginAttemptStore(database),
        allowed_emails=settings.allowed_emails,
        attempt_ttl=settings.login_attempt_ttl,
    )

    # Credits mean nothing without an account to hold them, so they follow
    # sign-in unless the setting says otherwise.
    billing = Billing(
        PostgresCreditLedger(database),
        enabled=settings.credits_enabled if settings.credits_enabled is not None else sign_in.is_enabled,
    )

    # An instance that meters without signing anybody in has exactly one
    # account and no sign-in to hand it its welcome credits, so it gets them
    # here. The ledger refuses a second grant, which makes this safe to run on
    # every boot and in every worker.
    if billing.is_enabled and not sign_in.is_enabled:
        billing.welcome(LOCAL_OWNER)

    payments = AppmaxClient(settings)
    purchase_store = PostgresPurchases(database)

    def refund_on_failure(resume_id: int, failure: BaseException) -> None:
        """Nobody pays for a resume that never arrived."""
        resume = repository.find(resume_id)

        if resume and resume.owner:
            billing.refund(resume.owner, resume_id, note=f'Falhou: {failure}'[:120])

    use_case = GenerateResume(repository, selector, renderer, compiler, on_failure=refund_on_failure)

    settings.output.mkdir(parents=True, exist_ok=True)

    return Services(
        settings=settings,
        sign_in=sign_in,
        billing=billing,
        profile=profile,
        profile_editor=profile,
        repository=repository,
        renderer=renderer,
        compiler=compiler,
        selector=selector,
        queue=_build_queue(settings, use_case),
        generator=use_case,
        rate_limiter=InMemoryRateLimiter(settings.hourly_limit),
        login_rate_limiter=InMemoryRateLimiter(settings.login_attempts_per_hour),
        # Built unconditionally and inert until configured: it mints no token
        # and opens no connection until somebody calls it, and it answers
        # ``is_available()`` with the truth in the meantime.
        payments=payments,
        purchases=Purchases(billing, payments, purchase_store),
        checkout=CheckoutService(billing, payments, purchase_store),
    )
