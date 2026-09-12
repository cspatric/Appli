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
from ..domain.models import Resume, ResumeContent
from ..domain.payments import PaymentGateway
from ..domain.ports import (
    ContentSelector,
    DocumentCompiler,
    DocumentRenderer,
    GenerationQueue,
    InsightStore,
    PhotoStore,
    ProfileReader,
    ProfileWriter,
    RateLimiter,
    ReferralStore,
    ResumeModelReader,
    ResumeRepository,
    TranslationStore,
)
from ..domain.sample_resume import SampleProfile
from ..infrastructure.auth.registry import build_identity_providers
from ..infrastructure.auth.tokens import Tokens
from ..infrastructure.email.resend import ResendMailer
from ..infrastructure.embeddings.bedrock import BedrockEmbedder
from ..infrastructure.latex.compiler import LatexCompiler
from ..infrastructure.latex.page_image import PopplerPageImage
from ..infrastructure.latex.renderer import LatexRenderer
from ..infrastructure.llm.factory import build_gate_chain, build_provider_chain
from ..infrastructure.payments.appmax import AppmaxClient
from ..infrastructure.payments.factory import build_gateway
from ..infrastructure.persistence.postgres import Database
from ..infrastructure.persistence.postgres_credits import PostgresCreditLedger
from ..infrastructure.persistence.postgres_grants import PostgresGrants
from ..infrastructure.persistence.postgres_insights import PostgresInsightStore
from ..infrastructure.persistence.postgres_login_store import PostgresLoginAttemptStore
from ..infrastructure.persistence.postgres_models import PostgresResumeModels, seed_models
from ..infrastructure.persistence.postgres_password_resets import PostgresPasswordResets
from ..infrastructure.persistence.postgres_photo import PostgresPhotos
from ..infrastructure.persistence.postgres_profile import PostgresProfileRepository
from ..infrastructure.persistence.postgres_purchases import PostgresPurchases
from ..infrastructure.persistence.postgres_referrals import PostgresReferrals
from ..infrastructure.persistence.postgres_repository import PostgresResumeRepository
from ..infrastructure.persistence.postgres_translations import PostgresTranslations
from ..infrastructure.persistence.postgres_usage import PostgresUsageLedger
from ..infrastructure.persistence.postgres_users import PostgresUsers
from ..infrastructure.persistence.prices import seed_prices
from ..infrastructure.profile.seed import seed_from_yaml
from ..infrastructure.queue.thread_queue import ThreadGenerationQueue
from ..infrastructure.rate_limit import build_rate_limiter
from ..infrastructure.scraping.playwright_fetcher import NoPageFetcher, PlaywrightPageFetcher
from ..infrastructure.telemetry.recording_usage import RecordingUsageLedger
from ..infrastructure.vectors.factory import build_vector_store
from .accounts import Accounts
from .ask_about_profile import AskAboutProfile
from .avatars import Avatars
from .billing import LOCAL_OWNER, Billing
from .checkout import CheckoutService
from .close_account import CloseAccount
from .example_resume import ExampleResume
from .generate_resume import GenerateResume
from .import_posting import ImportPosting
from .passwords import Passwords
from .purchases import Purchases
from .read_posting import ReadPosting
from .retrieval import Retrieval
from .selection_graph import GraphContentSelector
from .sign_in import SignIn
from .translate import LANGUAGE_NAMES, Translator

TEMPLATE_FOLDER = ROOT / 'resources' / 'templates'
STATIC_FOLDER = ROOT / 'resources' / 'static'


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
    #: One limiter for the whole application, and the policy that decides what
    #: each route costs lives at the HTTP boundary -- see `throttling.py`. It
    #: used to be two limiters each carrying one ceiling, which meant a new
    #: route worth protecting needed a new field here.
    rate_limiter: RateLimiter
    sign_in: SignIn
    #: Who has an account here, and how a session is minted and read.
    accounts: Accounts
    #: Setting, changing and recovering a password. Held apart from ``accounts``
    #: because it is the only thing here that sends email, and because the
    #: recovery half works or does not depending on whether a key is configured.
    passwords: Passwords
    billing: Billing
    referrals: ReferralStore
    photos: PhotoStore
    #: The one concrete type held here rather than a port. There is no payment
    #: use case yet to define one for, and inventing a ``PaymentGateway``
    #: protocol with a single implementation and no caller would be an interface
    #: written from a guess. It gets one when something in ``application/``
    #: charges for a resume.
    payments: AppmaxClient
    #: Whoever actually charges: Mercado Pago, Appmax, or nobody. The two
    #: providers are kept side by side deliberately -- Appmax needs an
    #: application reviewed before it will take money, and an instance should
    #: not have to wait for that to start selling. See ``payments/factory.py``.
    gateway: PaymentGateway
    purchases: Purchases
    checkout: CheckoutService
    close_account: CloseAccount
    #: The cheap reading of a posting, shown beside the form that pastes it.
    read_posting: ReadPosting
    ask_about_profile: AskAboutProfile
    #: A link turned into the advert behind it, which is the first thing the
    #: generate page asks for. Refuses rather than guesses -- see
    #: ``import_posting.py``.
    import_posting: ImportPosting
    #: Held so a reading can be fetched back by id, which is what the page does
    #: when it reopens a posting it already paid to have read.
    insights: InsightStore
    #: Which layouts this deployment offers, from the table an operator can edit.
    models: ResumeModelReader
    #: The resume in the languages it was not written in.
    translations: TranslationStore
    #: One real PDF per layout, so choosing one is not a guess.
    example: ExampleResume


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
    database.start(migrate_on_boot=settings.migrate_on_boot)
    seed_prices(database)

    # The layouts live in a table so they can be retired or reworded without a
    # deploy; this fills it from the built-in list and never argues with an edit.
    models = PostgresResumeModels(database)
    seed_models(database)
    translations = PostgresTranslations(database)

    # Wrapped, so one recorded call reaches both the ledger that a bill is made
    # of and the counters that an alert is made of. See `metrics.py` for why
    # those are two different stores and not one.
    usage = RecordingUsageLedger(PostgresUsageLedger(database))

    # The cheap chain again, and for the same reason the reading uses it: saying
    # something again in another language is not the job the resume's quality
    # depends on. See `translate.py`.
    translator = Translator(build_gate_chain(settings), usage)

    profile = PostgresProfileRepository(database)

    # The YAML file seeds the database once and is never read again, and it is
    # seeded *as somebody*. Unbound, it landed under a NULL owner, which was the
    # single account of a deployment with no sign-in until there was no such
    # deployment left -- and then it was one person's real profile filed under an
    # owner no session can hold. ``LOCAL_OWNER`` is the id the seeded account is
    # fixed to, so this lands where the resumes and credits of the same era are.
    seed_from_yaml(profile.for_owner(LOCAL_OWNER), settings.profile)
    repository = PostgresResumeRepository(database, settings.running_timeout)
    renderer = LatexRenderer(settings, profile, TEMPLATE_FOLDER, models)
    compiler = LatexCompiler(settings)

    # A second renderer, bound to the fictional profile the template examples
    # are drawn from. Separate rather than a flag on the first: the renderer
    # reads a name and a phone number out of whatever profile it holds, and the
    # example holding the real one is exactly the mistake this replaced.
    sample = SampleProfile()
    example = ExampleResume(
        sample,
        LatexRenderer(settings, sample, TEMPLATE_FOLDER, models),
        compiler,
        PopplerPageImage(),
        settings.output / 'examples',
    )

    # Retrieval, and the two things it is made of. Built unconditionally: both
    # report their own availability, and a Retrieval whose embedder has no key
    # hands the whole profile through, which is what the prompt received before
    # any of this existed.
    embedder = BedrockEmbedder(settings)
    retrieval = Retrieval(
        profile=profile,
        embedder=embedder,
        store=build_vector_store(settings, embedder.dimensions),
        usage=usage,
        top_k=settings.retrieval_top_k,
    )

    # Indexed on the way up rather than on the first generation. It is one
    # embedding call for the whole profile and it means the first resume of the
    # process is as well-informed as the hundredth -- and re-running it is an
    # upsert, since chunk ids are derived from the rows.
    retrieval.index_profile()

    selector = GraphContentSelector(
        profile=profile,
        chain=build_provider_chain(settings),
        fidelity=ProfileFidelityChecker(profile),
        retrieval=retrieval,
        usage=usage,
        gate=build_gate_chain(settings),
    )
    sign_in = SignIn(
        providers=build_identity_providers(settings),
        attempts=PostgresLoginAttemptStore(database),
        allowed_emails=settings.allowed_emails,
        attempt_ttl=settings.login_attempt_ttl,
    )

    # Credits mean nothing without an account to hold them, so they follow
    # sign-in unless the setting says otherwise.
    #
    # Named rather than built inline: closing an account has to delete the same
    # ledger the billing reads, not a second object pointing at the same table.
    ledger = PostgresCreditLedger(database)
    # Held by both: `Accounts` records who invited a new account, `Billing` pays
    # them when that account first buys. One store, so the row written by the
    # first is the row claimed by the second.
    referrals = PostgresReferrals(database)
    grants = PostgresGrants(database)
    photos = PostgresPhotos(database)

    billing = Billing(
        ledger,
        referrals,
        grants,
        enabled=settings.credits_enabled if settings.credits_enabled is not None else sign_in.is_enabled,
    )

    mailer = ResendMailer(settings)
    resets = PostgresPasswordResets(database)
    # Recovery is the half that needs a provider; setting and changing a password
    # work on a deployment with no email at all, which is why they live behind
    # the same object and only `forget` refuses.
    passwords = Passwords(PostgresUsers(database), resets, mailer, settings)

    accounts = Accounts(
        PostgresUsers(database),
        Tokens(settings.secret_key, ttl_hours=settings.session_days * 24),
        billing,
        referrals,
        Avatars(photos),
        allowed_emails=settings.allowed_emails,
    )

    # The way into a closed application on a fresh database. Seeded only when a
    # password is configured, only when there is no account at all, and always
    # under the owner key the pre-accounts data is already filed under -- so the
    # profile, resumes and credits that exist belong to it from the first boot.
    if settings.default_account_password:
        seeded = PostgresUsers(database).ensure_default(
            user_id=LOCAL_OWNER,
            email=settings.default_account_email,
            name=settings.default_account_name,
            password=settings.default_account_password,
        )

        if seeded is not None and billing.is_enabled:
            billing.welcome(seeded.id)

    payments = AppmaxClient(settings)
    # The same client object, not a second one: two would mean two token caches
    # and twice the calls to an endpoint that rate-limits at five a second.
    gateway = build_gateway(settings, payments)
    purchase_store = PostgresPurchases(database)
    insights = PostgresInsightStore(database)

    def refund_on_failure(resume_id: int, failure: BaseException) -> None:
        """Nobody pays for a resume that never arrived."""
        resume = repository.find(resume_id)

        if resume and resume.owner:
            billing.refund(resume.owner, resume_id, note=f'Falhou: {failure}'[:120])

    def remember_posting(resume: Resume) -> None:
        """The corpus this application accumulates about its own work."""
        retrieval.index_posting(resume.id, resume.job_posting, resume.title, owner=resume.owner)

    def translate_resume(resume: Resume, content: ResumeContent) -> None:
        """The finished resume, said again in the other two languages.

        From the content that was written, never by generating twice: a second
        generation would spend the good model's tokens to say the same thing and
        would not even say the same thing. Each language is rendered as it is
        translated, because a PDF in Spanish is a different document and
        rendering from stored source costs no model call.

        Best effort per language. One that cannot be bought is a language the
        page does not offer yet, and the resume it was asked for is untouched.
        """
        if not translator.is_available:
            return

        for code in LANGUAGE_NAMES:
            if code == resume.language:
                continue

            translated = translator.payload(
                content.as_dict(), into=code, source=resume.language, owner=resume.owner
            )

            # `payload` hands back what it was given when it could not be
            # trusted. Storing that would claim a translation exists.
            if translated is content.as_dict() or translated == content.as_dict():
                continue

            said = ResumeContent.from_dict(translated)
            translations.save(
                resume.id,
                code,
                said,
                renderer.render(said, code, resume.template, resume.owner),
                provider='translation',
            )

    use_case = GenerateResume(
        repository,
        selector,
        renderer,
        compiler,
        on_failure=refund_on_failure,
        on_content=remember_posting,
        on_translate=translate_resume,
    )

    settings.output.mkdir(parents=True, exist_ok=True)

    return Services(
        settings=settings,
        sign_in=sign_in,
        accounts=accounts,
        referrals=referrals,
        photos=photos,
        billing=billing,
        profile=profile,
        profile_editor=profile,
        repository=repository,
        renderer=renderer,
        compiler=compiler,
        selector=selector,
        queue=_build_queue(settings, use_case),
        generator=use_case,
        rate_limiter=build_rate_limiter(settings.rate_limit_url),
        # Built unconditionally and inert until configured: it mints no token
        # and opens no connection until somebody calls it, and it answers
        # ``is_available()`` with the truth in the meantime.
        payments=payments,
        gateway=gateway,
        purchases=Purchases(billing, payments, purchase_store, gateway),
        checkout=CheckoutService(billing, gateway, purchase_store),
        passwords=passwords,
        close_account=CloseAccount(
            repository, ledger, purchase_store, usage, insights, profile, resets, photos,
            grants,
        ),
        # The gate chain, not the selection chain: this is a summary and a score,
        # not the product. See `read_posting.py` for the argument.
        read_posting=ReadPosting(
            build_gate_chain(settings), profile, insights, usage, translator
        ),
        # The gate chain a third time. Comparing a posting against a list of
        # what somebody has written down is not work for the model that writes
        # the résumé — see `ask_about_profile.py`.
        ask_about_profile=AskAboutProfile(build_gate_chain(settings), profile, usage),
        # The gate chain again, for the same reason: deciding what a page is, and
        # copying an advert out of it, is not work for the model that writes the
        # resume. The fetcher is the null one when this instance has no browser
        # or has been told not to open links, so the page can ask up front
        # rather than discover it on somebody's first paste.
        import_posting=ImportPosting(
            PlaywrightPageFetcher(
                enabled=settings.scrape_enabled,
                timeout_ms=settings.scrape_timeout_ms,
                max_characters=settings.scrape_max_characters,
                browser_channel=settings.scrape_browser_channel,
                executable_path=settings.scrape_browser_path,
                concurrency=settings.scrape_concurrency,
            )
            if settings.scrape_enabled
            else NoPageFetcher(),
            build_gate_chain(settings),
            usage,
        ),
        insights=insights,
        models=models,
        translations=translations,
        example=example,
    )
