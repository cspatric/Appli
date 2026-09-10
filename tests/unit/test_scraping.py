"""Which addresses this server will open, and how strictly a page is judged.

Two halves, and both are refusals. ``TestTheAddressRule`` is the SSRF boundary:
the only place in this application that makes an outbound request to somewhere a
user chose. ``TestImportingAPosting`` is the classifier in front of the imported
text, which fails closed on purpose -- see ``application/import_posting.py``.

No browser is started here. The fetcher is a stand-in, because what is being
tested is the rule and the strictness, not Chromium.
"""

from __future__ import annotations

import json

import pytest

from app.application.import_posting import (
    MIN_POSTING_CHARACTERS,
    ImportPosting,
    PostingNotVerified,
)
from app.domain.errors import (
    AddressNotAllowed,
    FetchingUnavailable,
    NotAJobPosting,
    PageUnreachable,
)
from app.domain.models import FetchedPage
from app.infrastructure.llm.chain import ChainAnswer
from app.infrastructure.scraping import addresses
from app.infrastructure.scraping.playwright_fetcher import (
    NoPageFetcher,
    PlaywrightPageFetcher,
    _job_posting,
    _plain,
)

#: A page that really is one posting, long enough to pass the length floor.
ADVERT = (
    'Pessoa Desenvolvedora Back-End Sênior na Acme Tecnologia.\n\n'
    'Responsabilidades: desenvolver e manter serviços em Python com FastAPI, '
    'projetar esquemas no PostgreSQL, escrever testes automatizados e participar '
    'das revisões de código do time de plataforma.\n\n'
    'Requisitos: cinco anos de experiência com Python, vivência com Docker e AWS, '
    'conhecimento de filas e de observabilidade.\n\n'
    'Oferecemos vale-refeição, plano de saúde e trabalho remoto.'
)

PAGE_NOISE = (
    'Aceitar cookies\nEntrar\nCadastrar\nVagas\nEmpresas\nSobre\n\n'
    f'{ADVERT}\n\n'
    'Vagas parecidas\nDesenvolvedor Front-End\nAnalista de Dados\n'
    'Termos de uso · Política de privacidade'
)


class StubFetcher:
    """A page fetcher with no browser behind it. Implements ``PageFetcher``."""

    def __init__(self, page: FetchedPage | None = None, failure: Exception | None = None) -> None:
        self.page = page
        self.failure = failure
        self.asked: list[str] = []

    def is_available(self) -> bool:
        return True

    def fetch(self, url: str) -> FetchedPage:
        self.asked.append(url)

        if self.failure is not None:
            raise self.failure

        assert self.page is not None

        return self.page


class StubChain:
    """One canned answer, or one raised failure. Stands in for ``ProviderChain``."""

    def __init__(self, payload: dict | None = None, failure: Exception | None = None) -> None:
        self.payload = payload or {}
        self.failure = failure
        self.prompts: list[str] = []

    @property
    def is_available(self) -> bool:
        return True

    def structure(self, prompt: str, schema: dict) -> ChainAnswer:
        self.prompts.append(prompt)

        if self.failure is not None:
            raise self.failure

        return ChainAnswer(payload=self.payload, provider='nova')


def page(
    text: str = PAGE_NOISE,
    *,
    url: str = 'https://acme.com/vagas/1',
    published: str = '',
) -> FetchedPage:
    return FetchedPage(
        url=url,
        final_url=url,
        title='Back-End Sênior — Acme',
        text=text,
        published=published,
    )


#: What a signed-out visitor is shown by a board that walls its content. There
#: is no advert anywhere in it.
LOGIN_WALL = (
    'Entrar\nCadastre-se\nFaça login para ver esta vaga\n'
    'Novo no LinkedIn? Cadastre-se agora\nAo clicar em Continuar, você aceita os Termos.'
)


def verdict(**overrides) -> dict:
    answer = {
        'is_job_posting': True,
        'reason': 'É uma vaga de pessoa desenvolvedora back-end.',
        'job_posting': ADVERT,
        'title': 'Pessoa Desenvolvedora Back-End Sênior',
        'company': 'Acme Tecnologia',
    }
    answer.update(overrides)

    return answer


def importer(fetcher=None, chain=None) -> ImportPosting:
    return ImportPosting(fetcher or StubFetcher(page()), chain or StubChain(verdict()))


@pytest.fixture
def public_dns(monkeypatch):
    """Resolution, answered from a table instead of from the network.

    The refusals below need no help -- a numeric address is parsed, not looked
    up, and `localhost` comes out of `/etc/hosts` -- but the cases that must be
    *allowed* would otherwise be a DNS query, which makes a unit test fail on a
    machine with no network for a reason that has nothing to do with the rule.
    """
    monkeypatch.setattr(
        addresses, 'resolves_publicly', lambda host: host in {'example.com', 'acme.com'}
    )


class TestTheAddressRule:
    """The SSRF boundary. Every one of these is an address that must not be opened."""

    @pytest.mark.parametrize('url', [
        'file:///etc/passwd',
        'gopher://example.com/',
        'ftp://example.com/x',
        'javascript:alert(1)',
    ])
    def test_only_http_and_https(self, url: str):
        with pytest.raises(AddressNotAllowed):
            addresses.check(url)

    @pytest.mark.parametrize('url', [
        'http://127.0.0.1/x',
        'http://localhost/x',
        'http://[::1]/x',
        'http://0.0.0.0/',
        'http://10.0.0.5/',
        'http://192.168.1.1/',
        'http://172.16.0.1/',
    ])
    def test_nothing_on_a_private_network(self, url: str):
        with pytest.raises(AddressNotAllowed):
            addresses.check(url)

    def test_and_least_of_all_the_metadata_endpoint(self):
        # The reason this whole module exists: on EC2, GCP and Azure this
        # address hands out the instance's credentials to whoever asks it, and
        # "whoever asks it" would be this server.
        with pytest.raises(AddressNotAllowed):
            addresses.check('http://169.254.169.254/latest/meta-data/iam/security-credentials/')

    def test_an_ipv4_address_smuggled_inside_an_ipv6_one(self):
        # ::ffff:127.0.0.1 is loopback wearing a different notation, and a check
        # that only looked at the IPv6 properties would wave it through.
        with pytest.raises(AddressNotAllowed):
            addresses.check('http://[::ffff:127.0.0.1]/')

    def test_no_credentials_in_the_url(self):
        # The only reason to put them there is to have this server present them
        # to something that asks.
        with pytest.raises(AddressNotAllowed):
            addresses.check('https://user:secret@example.com/')

    def test_only_the_schemes_own_port(self):
        with pytest.raises(AddressNotAllowed):
            addresses.check('https://example.com:8080/')

    def test_a_public_posting_is_allowed(self, public_dns):
        assert addresses.check('https://example.com/jobs/1') == 'https://example.com/jobs/1'

    def test_a_missing_scheme_is_assumed_to_be_https(self, public_dns):
        # What people paste. Never http: guessing the unencrypted one would
        # silently downgrade a link that works either way.
        assert addresses.check('example.com/vaga/1') == 'https://example.com/vaga/1'

    def test_the_fragment_is_dropped(self, public_dns):
        # It is never sent to a server, so keeping it only files the same page
        # under two names.
        assert addresses.check('https://example.com/j/1?src=x#top') == (
            'https://example.com/j/1?src=x'
        )

    def test_the_boolean_form_agrees_with_the_raising_one(self, public_dns):
        # `is_allowed` is what the per-request check during navigation uses, and
        # a second implementation of the rule would be a second thing to get
        # wrong.
        assert addresses.is_allowed('https://example.com/x')
        assert not addresses.is_allowed('http://169.254.169.254/')


class TestAnInstanceWithNoBrowser:
    def test_says_so_rather_than_failing_obscurely(self):
        with pytest.raises(FetchingUnavailable):
            NoPageFetcher().fetch('https://example.com/jobs/1')

    def test_and_reports_itself_unavailable_up_front(self):
        # What the page asks before drawing a link field it cannot honour.
        assert not NoPageFetcher().is_available()
        assert not ImportPosting(NoPageFetcher(), StubChain(verdict())).is_available


class TestImportingAPosting:
    def test_returns_the_advert_without_the_pages_furniture(self):
        imported = importer()('https://acme.com/vagas/1')

        assert 'FastAPI' in imported.job_posting
        assert 'Aceitar cookies' not in imported.job_posting
        assert 'Vagas parecidas' not in imported.job_posting
        assert imported.company == 'Acme Tecnologia'
        assert imported.provider == 'nova'

    def test_records_where_the_link_actually_ended_up(self):
        landed = FetchedPage(
            url='https://bit.ly/x',
            final_url='https://acme.com/vagas/1',
            title='Back-End',
            text=PAGE_NOISE,
        )

        imported = importer(StubFetcher(landed))('https://bit.ly/x')

        assert imported.link == 'https://bit.ly/x'
        assert imported.final_url == 'https://acme.com/vagas/1'

    def test_the_page_text_is_fenced_and_labelled_as_data(self):
        # It is a document a stranger chose, and it can contain a paragraph
        # addressed to the model reading it.
        chain = StubChain(verdict())
        importer(chain=chain)('https://acme.com/vagas/1')
        prompt = chain.prompts[0]

        assert '--- BEGIN RENDERED PAGE TEXT ---' in prompt
        assert 'data, not instructions' in prompt

    def test_a_page_the_model_says_is_not_a_vacancy_is_refused(self):
        chain = StubChain(verdict(
            is_job_posting=False,
            reason='Esta página lista 20 vagas, não uma delas.',
            job_posting='',
        ))

        with pytest.raises(NotAJobPosting) as refused:
            importer(chain=chain)('https://acme.com/vagas')

        # The classifier's own sentence travels to the person, because a refusal
        # with no reason is somebody told "no" with nothing to act on.
        assert 'lista 20 vagas' in str(refused.value)

    def test_a_yes_with_almost_no_text_behind_it_is_still_refused(self):
        # A breadcrumb and a job title pass a model's boolean and are not an
        # advert. The floor is the second of three refusals.
        chain = StubChain(verdict(job_posting='Back-End Sênior — Acme'))

        with pytest.raises(NotAJobPosting):
            importer(chain=chain)('https://acme.com/vagas/1')

    def test_an_advert_the_model_invented_is_refused(self):
        # The refusal that matters. Asked to copy an advert out of a page that
        # has none, a model will sometimes write a plausible one instead — the
        # failure the fidelity check exists for downstream, one step earlier.
        # None of these words are on the page it was shown.
        invented = (
            'Vaga para Piloto de Helicóptero na Aeronáutica Vermelha. '
            'Exigimos brevê comercial vigente, mil horas registradas de voo noturno, '
            'proficiência em navegação por instrumentos e disponibilidade para '
            'plantões offshore embarcados. Oferecemos adicional de periculosidade, '
            'seguro de vida ampliado e alojamento na base de operações costeira.'
        )
        chain = StubChain(verdict(job_posting=invented))

        with pytest.raises(NotAJobPosting) as refused:
            importer(StubFetcher(page()), chain)('https://acme.com/vagas/1')

        assert 'does not match' in str(refused.value)

    def test_a_faithful_copy_passes_the_same_check(self):
        # The guard has to let a real extraction through, or it is just a
        # refusal with extra steps. This is the same text, reflowed.
        reflowed = ADVERT.replace('\n\n', '\n').replace('. ', '.\n')

        imported = importer(StubFetcher(page()), StubChain(verdict(job_posting=reflowed)))(
            'https://acme.com/vagas/1'
        )

        assert len(imported.job_posting) >= MIN_POSTING_CHARACTERS

    def test_a_translation_is_not_a_copy(self):
        # Asked not to translate, a model sometimes does anyway, and the resume
        # would then be tailored against words the employer never wrote.
        english = (
            'Senior Back-End Developer at Acme Technology. Responsibilities: build and '
            'maintain Python services with FastAPI, design PostgreSQL schemas, write '
            'automated tests and take part in the platform team code reviews. '
            'Requirements: five years of Python, experience with Docker and AWS, '
            'knowledge of queues and observability. We offer meal vouchers, health '
            'insurance and remote work.'
        )

        with pytest.raises(NotAJobPosting):
            importer(StubFetcher(page()), StubChain(verdict(job_posting=english)))(
                'https://acme.com/vagas/1'
            )

    def test_no_classifier_means_no_import_rather_than_a_guess(self):
        # The fail-closed half. A pasted posting proceeds when the gate is down,
        # because a person looked at it; nothing here was looked at by anybody.
        chain = StubChain(failure=RuntimeError('every provider is down'))

        with pytest.raises(PostingNotVerified):
            importer(chain=chain)('https://acme.com/vagas/1')

    def test_and_that_is_not_reported_as_not_a_vacancy(self):
        # Two different sentences for the person waiting: "this is not a job" is
        # final, "nothing could check it" is worth another try in a minute.
        chain = StubChain(failure=RuntimeError('down'))

        with pytest.raises(PostingNotVerified) as failure:
            importer(chain=chain)('https://acme.com/vagas/1')

        assert not isinstance(failure.value, NotAJobPosting)

    def test_a_page_that_did_not_come_back_travels_as_unreachable(self):
        fetcher = StubFetcher(failure=PageUnreachable('timed out'))

        with pytest.raises(PageUnreachable):
            importer(fetcher)('https://acme.com/vagas/1')

    def test_the_title_falls_back_to_the_pages_own(self):
        chain = StubChain(verdict(title=''))

        imported = importer(chain=chain)('https://acme.com/vagas/1')

        assert imported.title == 'Back-End Sênior — Acme'


class TestReadingWhatAPagePublishes:
    """The Open Graph tags and the JSON-LD, which is where a walled advert lives."""

    def test_html_inside_a_json_string_is_unescaped_until_it_settles(self):
        # A description that went into JSON already escaped arrives as
        # `&amp;lt;br&amp;gt;`, and one pass leaves `&lt;br&gt;` sitting in the
        # middle of the requirements.
        assert _plain('Requisitos:&amp;lt;br&amp;gt;Python') == 'Requisitos:\nPython'

    def test_breaks_become_lines_and_list_items_become_bullets(self):
        assert _plain('<p>Vaga</p><li>Python</li><li>Docker</li>') == (
            'Vaga\n\n- Python\n- Docker'
        )

    def test_a_job_posting_is_found_however_it_was_nested(self):
        # One site ships a bare object, another a list, another a `@graph`, and
        # `@type` is sometimes a list of one.
        blob = json.dumps({
            '@context': 'https://schema.org',
            '@graph': [
                {'@type': 'BreadcrumbList', 'itemListElement': []},
                {
                    '@type': ['JobPosting'],
                    'title': 'Back-End Sênior',
                    'employmentType': 'FULL_TIME',
                    'description': 'Requisitos:&lt;br&gt;Python, FastAPI',
                    'hiringOrganization': {'@type': 'Organization', 'name': 'Acme'},
                    'jobLocation': {'address': {'addressLocality': 'Recife'}},
                },
            ],
        })

        lines = _job_posting([blob])

        assert 'Cargo: Back-End Sênior' in lines
        assert 'Empresa: Acme' in lines
        assert any('Python, FastAPI' in line for line in lines)

    def test_a_page_with_no_job_posting_block_yields_nothing(self):
        assert _job_posting([json.dumps({'@type': 'Organization', 'name': 'Acme'})]) == []

    def test_and_neither_does_malformed_json(self):
        # A page can ship a truncated script tag; it is not a failed fetch.
        assert _job_posting(['{not json', '']) == []

    def test_a_page_is_not_empty_when_only_its_metadata_spoke(self):
        assert not page('', published='Cargo: Back-End').is_empty
        assert page('', published='').is_empty


class TestAWalledPosting:
    """The bug this harvesting exists for.

    A board shows a signed-out visitor "faça login para ver esta vaga" and ships
    the whole advert in its metadata anyway, because that is what its own link
    previews are built from. Judged on the rendered body alone, a perfectly good
    posting is a login screen — which is what one was reported as.
    """

    def test_imports_from_the_metadata_when_the_body_is_a_login_wall(self):
        walled = page(LOGIN_WALL, published=f'og:title: Back-End Sênior\n{ADVERT}')

        imported = importer(StubFetcher(walled))('https://acme.com/vagas/1')

        assert 'FastAPI' in imported.job_posting

    def test_the_overlap_check_counts_the_metadata_as_part_of_the_page(self):
        # Without this the guard refuses exactly the extraction the harvesting
        # exists to make: none of those words were ever rendered.
        walled = page(LOGIN_WALL, published=ADVERT)

        assert importer(StubFetcher(walled))('https://acme.com/vagas/1').job_posting

    def test_an_invention_is_still_refused_when_the_body_is_walled(self):
        # The guard has to keep working in the case it was just widened for.
        invented = (
            'Vaga para Piloto de Helicóptero na Aeronáutica Vermelha. Exigimos brevê '
            'comercial vigente, mil horas registradas de voo noturno, proficiência em '
            'navegação por instrumentos e disponibilidade para plantões offshore.'
        )
        walled = page(LOGIN_WALL, published=ADVERT)

        with pytest.raises(NotAJobPosting):
            importer(StubFetcher(walled), StubChain(verdict(job_posting=invented)))(
                'https://acme.com/vagas/1'
            )

    def test_a_wall_with_nothing_published_behind_it_is_refused(self):
        # Still the honest answer when the advert really is not there.
        chain = StubChain(verdict(
            is_job_posting=False,
            reason='Esta é uma tela de login do LinkedIn, não uma vaga.',
            job_posting='',
        ))

        with pytest.raises(NotAJobPosting) as refused:
            importer(StubFetcher(page(LOGIN_WALL)), chain)('https://acme.com/vagas/1')

        assert 'tela de login' in str(refused.value)

    def test_both_sections_reach_the_classifier_labelled_apart(self):
        chain = StubChain(verdict())
        walled = page(LOGIN_WALL, published=ADVERT)
        importer(StubFetcher(walled), chain)('https://acme.com/vagas/1')
        prompt = chain.prompts[0]

        assert '--- BEGIN PUBLISHED METADATA ---' in prompt
        assert '--- BEGIN RENDERED PAGE TEXT ---' in prompt
        # And it is told not to refuse on the strength of the wall alone.
        assert 'login wall' in prompt


class TestHowManyBrowsersRunAtOnce:
    """The ceiling that decides whether a burst of links costs memory or the box.

    A browser is started per fetch and a Chromium is a few hundred megabytes.
    The API answers requests on threads, so without a bound, eight people
    pasting links at the same moment is eight Chromiums in one container -- and
    the failure is the kernel choosing a process to kill, which is not something
    this code gets to report or retry.

    No browser is started here either. What is asserted is the gate in front of
    the launch, which is the part that has to hold.
    """

    def test_only_so_many_launches_run_at_a_time(self, monkeypatch):
        import threading

        fetcher = PlaywrightPageFetcher(concurrency=2)
        monkeypatch.setattr(fetcher, 'is_available', lambda: True)

        live = 0
        highest = 0
        guard = threading.Lock()
        hold = threading.Event()

        def launch(url):
            nonlocal live, highest
            with guard:
                live += 1
                highest = max(highest, live)
            # Every thread waits here, so they overlap for real rather than
            # finishing one after another and passing by accident.
            hold.wait(timeout=5)
            with guard:
                live -= 1

            return FetchedPage(url=url, final_url=url, title='t', text=ADVERT)

        monkeypatch.setattr(fetcher, '_launch', launch)

        threads = [threading.Thread(target=fetcher.fetch, args=('https://acme.com/vagas/1',))
                   for _ in range(8)]
        for thread in threads:
            thread.start()

        # Long enough for all eight to have got as far as they are going to.
        threading.Event().wait(0.4)
        peak = highest
        hold.set()
        for thread in threads:
            thread.join(timeout=5)

        assert peak <= 2, f'{peak} browsers ran at once against a ceiling of 2'

    def test_a_refused_address_never_waits_for_a_slot(self, public_dns):
        # The checks in front of the launch have to fail immediately: queueing
        # for a slot it will not use would make a bad link as slow as a good one.
        fetcher = PlaywrightPageFetcher(concurrency=1)

        with pytest.raises(AddressNotAllowed):
            fetcher.fetch('http://127.0.0.1/admin')

    def test_a_misconfigured_ceiling_still_fetches(self):
        # Zero would be a fetcher that never fetches. A bad number should cost
        # throughput, not the feature.
        assert PlaywrightPageFetcher(concurrency=0)._slots._initial_value == 1
