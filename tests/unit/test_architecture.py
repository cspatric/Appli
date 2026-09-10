"""The rules the layers are supposed to follow, checked instead of trusted.

An architecture nobody enforces is a convention, and a convention lasts until
the first hurried afternoon. These read the source with ``ast`` and assert the
things the layout is *for*:

- dependencies point inward, so the domain owes nothing to a database;
- only the composition root knows concrete infrastructure, which is what
  dependency inversion buys and the only place it is allowed to be spent;
- one Alembic head, because two make ``upgrade head`` ambiguous and the
  application refuses to start;
- every query against an owned table mentions the owner.

The last two earn their place from having actually happened. Two revisions were
written off the same parent within hours of migrations arriving and the whole
application stopped booting; the profile tables carried no owner at all until
multi-tenancy went in, and a stranger's CV was handed to every new account.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = ROOT / 'app'

#: Tables whose every row belongs to one account.
OWNED_TABLES = (
    'profile_header', 'profile_skills', 'profile_languages', 'profile_entries',
    'profile_projects', 'profile_roadmap', 'resumes', 'job_insights',
    'credit_entries', 'purchases', 'model_calls', 'referrals',
)

#: Where a concrete implementation may be named. The composition root's whole
#: job is knowing what to build; anywhere else it is a layer reaching past its
#: own interface.
COMPOSITION_ROOT = {'app/application/container.py'}


def modules(package: str) -> list[pathlib.Path]:
    return sorted(p for p in (APP / package).rglob('*.py') if p.name != '__init__.py')


def imports(path: pathlib.Path) -> list[str]:
    """Every module this file imports, as a dotted name relative to ``app``."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    found: list[str] = []
    # `..infrastructure.x` from `app/application/y.py` is `app.infrastructure.x`.
    depth_of = path.relative_to(ROOT).parts

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = list(depth_of[:-node.level])
                found.append('.'.join([*base, node.module or '']).strip('.'))
            elif node.module:
                found.append(node.module)
        elif isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)

    return found


class TestDependenciesPointInward:
    def test_the_domain_imports_nothing_from_the_layers_around_it(self):
        """The innermost layer owes nothing to a database, a browser or a model.

        This is what makes the domain testable without any of them, and what
        lets `ports.py` be the only description of the outside world.
        """
        for path in modules('domain'):
            outward = [
                name for name in imports(path)
                if re.search(r'\b(application|infrastructure|presentation)\b', name)
            ]

            assert not outward, f'{path.relative_to(ROOT)} imports {outward}'

    def test_the_application_never_imports_the_presentation(self):
        # A use case that knew about Flask could not run in the MCP server, the
        # Celery worker or the evaluation suite -- and it runs in all three.
        for path in modules('application'):
            reaching = [name for name in imports(path) if 'presentation' in name]

            assert not reaching, f'{path.relative_to(ROOT)} imports {reaching}'

    #: Adapters are called, never callers -- with one exemption. The queue is
    #: handed the use case it runs and names its type in the constructor, which
    #: is dependency injection rather than a layer reaching upward. Replacing it
    #: with a port would be a protocol written for one implementation.
    INJECTED = {
        'app/infrastructure/queue/celery_queue.py',
        # The same injection, for the laptop's threaded queue.
        'app/infrastructure/queue/thread_queue.py',
        # The Celery task module is where the worker process composes itself,
        # the way `wsgi.py` is for the web process. Building the container is
        # what an entry point does; it happens to live under `infrastructure`
        # because that is where Celery's decorators have to be.
        'app/infrastructure/queue/tasks.py',
    }

    def test_the_infrastructure_never_imports_a_use_case(self):
        for path in modules('infrastructure'):
            if str(path.relative_to(ROOT)) in self.INJECTED:
                continue

            reaching = [name for name in imports(path) if re.search(r'\bapplication\b', name)]

            assert not reaching, f'{path.relative_to(ROOT)} imports {reaching}'


class TestOneAlembicHead:
    def test_the_revisions_are_a_single_line(self):
        """Two heads make ``upgrade head`` ambiguous, and boot runs it.

        This is not hypothetical. Two revisions were written off the same parent
        the morning after migrations arrived, and the application stopped
        starting: ``MultipleHeads`` out of ``Database.start()``. A branch is a
        legitimate thing to have on purpose, and never a thing to have by
        accident, so it is worth one assertion.
        """
        from app.infrastructure.persistence.migrate import _heads

        heads = _heads()

        assert len(heads) == 1, (
            f'{len(heads)} Alembic heads: {sorted(heads)}. Rebase the newer revision '
            "onto the other one's id, or merge them."
        )

    def test_every_revision_declares_where_it_came_from(self):
        versions = sorted((ROOT / 'migrations' / 'versions').glob('*.py'))

        assert versions, 'no revisions at all'

        for path in versions:
            source = path.read_text(encoding='utf-8')

            assert re.search(r'^revision = ', source, re.M), path.name
            assert re.search(r'^down_revision = ', source, re.M), path.name


class TestEveryOwnedTableIsQueriedByOwner:
    """A query against an owned table that forgets the owner is a data leak.

    Checked per method rather than per statement: the SQL is built by
    concatenating adjacent string literals, so a statement and its ``WHERE``
    clause are two constants that only sit together inside the function. What
    is asserted is that a method touching an owned table mentions ``owner``
    somewhere -- weaker than reading the SQL, strong enough to catch the whole
    class of mistake, and it cannot be fooled by formatting.

    The behavioural proof lives in ``tests/integration/test_multitenancy.py``.
    This is the cheap net that catches a new method before anybody runs it.
    """

    #: Methods that reach a row without an owner, and why each one is allowed.
    #:
    #: Every entry is a lookup by a key that *is* the authorisation -- an id the
    #: caller had to be given, or one a payment provider generated -- rather
    #: than a query somebody could widen by changing a number in a URL.
    ALLOWED = {
        # "Has anything ever been written here": a question about the
        # deployment, asked once, to decide whether to seed.
        'is_empty',
        # Signing in. There is no owner yet; finding one is the point.
        'find_by_email', 'find', 'create',
        # Appmax's own order id, arriving on a webhook with no session attached.
        # The row carries the owner and the caller checks it before crediting.
        'by_order', 'mark_paid', 'awaiting', 'settle', 'already_settled',
        # A referral code names the account the redeemer is *not*, so scoping it
        # to the redeemer would make it impossible to look up.
        'attribute', 'claim_reward',
        # Writes to one resume the caller already resolved by owner. The route
        # fetches with `owner=` and hands the id down; this is the generator
        # recording its own progress, not a query anybody can widen.
        'update',
        # A purchase by the uuid the payment provider quoted back on a webhook.
        # There is no session on that request to scope it to, and the id is not
        # the caller's to choose: this server generated it and told the
        # provider, so reaching a row means guessing a uuid4. The row carries
        # the owner and the caller credits *that* account, never the caller's.
        'by_public',
        # Recording what the provider called a payment, on a row this same call
        # created a moment earlier. The purchase id comes from the insert, not
        # from anything a request said.
        'reference',
    }

    def methods(self) -> list[tuple[str, str, str]]:
        """``(file, method, source)`` for every method in a Postgres store."""
        out = []

        for path in sorted((APP / 'infrastructure' / 'persistence').glob('postgres*.py')):
            source = path.read_text(encoding='utf-8')
            tree = ast.parse(source)

            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    out.append((
                        str(path.relative_to(ROOT)),
                        node.name,
                        ast.get_source_segment(source, node) or '',
                    ))

        return out

    def test_no_store_method_touches_an_owned_table_without_the_owner(self):
        offenders = []

        for path, name, body in self.methods():
            if name in self.ALLOWED or name.startswith('_'):
                continue

            touched = [table for table in OWNED_TABLES if re.search(rf'\b{table}\b', body)]

            if touched and not re.search(r'\bowner\b|\buser_id\b', body):
                offenders.append(f'{path}::{name} touches {touched}')

        assert not offenders, 'unscoped queries:\n  ' + '\n  '.join(offenders)

    def test_the_allow_list_has_not_gone_stale(self):
        # An exemption for a method that no longer exists is an exemption
        # waiting to cover a new method that happens to share its name.
        existing = {name for _, name, _ in self.methods()}
        gone = sorted(self.ALLOWED - existing)

        assert not gone, f'allowed but no longer defined: {gone}'


class TestOnlyTheCompositionRootBuildsConcreteThings:
    """Dependency inversion, where it is actually spent.

    A use case that names ``PostgresUsers`` or ``AppmaxClient`` cannot be given
    anything else -- not a fake in a test, not a second provider, not an
    in-memory store on a laptop. The container exists so exactly one file has to
    know which implementation is which, and everything else can be handed an
    interface.

    This is currently a report rather than a rule: several use cases do name
    concrete adapters, and the exemptions below are that debt written down where
    it can be paid off one line at a time instead of rediscovered.
    """

    #: Use cases that still name a concrete adapter. Each one wants a port in
    #: `domain/ports.py` and a type annotation pointing at it.
    KNOWN_DEBT = {
        # `ProviderChain` -- the model fallback chain. Wants a port; five use
        # cases would stop naming an adapter at once.
        'app/application/import_posting.py',
        'app/application/read_posting.py',
        'app/application/selection_graph.py',
        'app/application/translate.py',
        # `PostgresUsers` -- a repository named outright, which is the plainest
        # case: `ports.py` has a `UserStore` shape waiting to be written.
        'app/application/accounts.py',
        'app/application/passwords.py',
        # `AppmaxClient` and `PostgresPurchases`. The container's own comment
        # already admits the payment gateway has no port yet.
        'app/application/checkout.py',
        'app/application/purchases.py',
        # `make_verifier`, a factory reached directly rather than injected.
        'app/application/sign_in.py',
    }

    def test_the_debt_is_exactly_what_is_recorded(self):
        reaching = set()

        for path in modules('application'):
            relative = str(path.relative_to(ROOT))

            if relative in COMPOSITION_ROOT:
                continue

            # By import path, not by class name: what makes it concrete is
            # coming from `infrastructure`, whatever it happens to be called.
            if any(re.search(r'\binfrastructure\b', name) for name in imports(path)):
                reaching.add(relative)

        new = sorted(reaching - self.KNOWN_DEBT)
        fixed = sorted(self.KNOWN_DEBT - reaching)

        assert not new, (
            'these use cases newly import a concrete adapter; give them a port instead: '
            f'{new}'
        )
        # Fixing one is the good outcome, and the list should shrink with it.
        assert not fixed, f'no longer importing anything concrete — remove from KNOWN_DEBT: {fixed}'


@pytest.mark.parametrize('layer', ['domain', 'application', 'infrastructure', 'presentation'])
class TestTheInnerLayersAreWrittenInEnglish:
    """No user-facing copy in the layers that are not the interface.

    Portuguese in a docstring would be a style question. Portuguese in a
    ``raise`` is an architecture one: it means a layer that should not know who
    is reading has decided what language they read in, and the frontend -- which
    already speaks three -- cannot translate what arrives as a finished
    sentence.

    Held for every layer now, the HTTP surface included: an API answers in one
    language and the interface it is read through translates. What is left is
    not copy at all -- it is localised *content*, listed in ``CONTENT`` with the
    reason each entry is there.
    """

    PORTUGUESE = re.compile(
        r'\b(não|nao|vaga|vagas|currículo|curriculo|nenhum|nenhuma|muitas|senha|'
        r'crédito|créditos|informe|confira|instante|endereço|página|servidor|'
        r'tentativas|escolha|perfil|cobrança|boas-vindas)\b',
        re.I,
    )

    #: Files whose Portuguese is content rather than copy, and the reason.
    #:
    #: The distinction is who the string is for. A refusal is for a client that
    #: will render it, and that client speaks three languages -- so it must be
    #: one language here and translated there. These are different: the words
    #: *are* the product, and translating them would change what is delivered.
    EXEMPT = {
        # Prompts that quote a Portuguese example to show a model what its
        # output should read like. The language is the instruction.
        'app/domain/resume_schema.py',
        'app/application/read_posting.py',
        # The section headings printed on a resume, per language.
        'app/config.py',
        # The example resume shown on the template picker, written in the three
        # languages the generator writes in.
        'app/domain/sample_resume.py',
        # Catalogue copy: plan and template names and blurbs, and the email a
        # person receives. Portuguese because the product is, and the honest fix
        # is not translation here -- it is returning codes and letting the
        # interface hold the words. Recorded so that stays a decision.
        'app/domain/plans.py',
        'app/domain/resume_templates.py',
        'app/application/emails.py',
        'app/application/checkout.py',
        'app/application/purchases.py',
    }

    def test_no_new_file_starts_carrying_portuguese(self, layer: str):
        carrying = set()

        for path in modules(layer):
            if str(path.relative_to(ROOT)) in self.EXEMPT:
                continue

            source = path.read_text(encoding='utf-8')
            tree = ast.parse(source)
            docstrings = {
                id(node.body[0].value)
                for node in ast.walk(tree)
                if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef)
                and node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            }

            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                    continue
                if id(node) in docstrings:
                    continue
                if self.PORTUGUESE.search(node.value):
                    carrying.add(str(path.relative_to(ROOT)))

        recorded: set[str] = set()
        new = sorted(carrying - recorded)
        cleaned = sorted(recorded - carrying)

        assert not new, (
            f'new Portuguese copy in app/{layer}: {new}. A layer that is not the interface '
            'should not decide what language its reader speaks -- raise a coded error and '
            'let the interface word it.'
        )
        assert not cleaned, f'unreachable: nothing is recorded as carrying copy any more ({cleaned})'
