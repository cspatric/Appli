"""`POST /api/postings/import`: a link in, one posting or one refusal out.

The status codes are the subject here, not the classifier -- that is tested in
``tests/unit/test_scraping.py``. What matters at this boundary is that the four
ways this can fail arrive as four different codes, because the page does
something different with each: 422 is final and offers the paste box, 502 and
503 are worth a retry, and 429 is "wait".
"""

from __future__ import annotations

from typing import Any

import pytest

from app.application.import_posting import PostingNotVerified
from app.domain.errors import (
    AddressNotAllowed,
    FetchingUnavailable,
    NotAJobPosting,
    PageUnreachable,
)
from app.domain.models import ImportedPosting

LINK = 'https://acme.com/vagas/1'

ADVERT = (
    'Pessoa Desenvolvedora Back-End Sênior na Acme. Requisitos: Python, FastAPI, '
    'PostgreSQL, Docker e AWS. Responsabilidades: manter os serviços da plataforma '
    'e participar das revisões de código.'
)


class StubImporter:
    """Stands in for ``ImportPosting``, which owns a browser and a model."""

    def __init__(self, result: Any = None, failure: Exception | None = None,
                 available: bool = True) -> None:
        self.result = result
        self.failure = failure
        self.available = available
        self.calls: list[tuple[str, str]] = []

    @property
    def is_available(self) -> bool:
        return self.available

    def __call__(self, link: str, *, language: str = 'en', owner: str | None = None) -> Any:
        self.calls.append((link, language))

        if self.failure is not None:
            raise self.failure

        return self.result


@pytest.fixture
def importing(app):
    """Install a stub importer and hand the test a way to set its outcome."""
    def install(**kwargs) -> StubImporter:
        stub = StubImporter(**kwargs)
        object.__setattr__(app.extensions['resume_services'], 'import_posting', stub)

        return stub

    return install


def imported(**overrides) -> ImportedPosting:
    fields: dict[str, Any] = {
        'link': LINK,
        'final_url': LINK,
        'title': 'Pessoa Desenvolvedora Back-End Sênior',
        'company': 'Acme',
        'job_posting': ADVERT,
        'provider': 'nova',
    }
    fields.update(overrides)

    return ImportedPosting(**fields)


class TestAPostingBehindALink:
    def test_comes_back_as_text_ready_to_generate_from(self, client, post, importing):
        importing(result=imported())

        answer = post(client, '/api/postings/import', json={'link': LINK})

        assert answer.status_code == 200
        body = answer.get_json()
        assert body['job_posting'] == ADVERT
        assert body['company'] == 'Acme'
        assert body['title'] == 'Pessoa Desenvolvedora Back-End Sênior'

    def test_and_says_where_the_link_actually_landed(self, client, post, importing):
        importing(result=imported(link='https://bit.ly/x', final_url=LINK))

        body = post(client, '/api/postings/import', json={'link': 'https://bit.ly/x'}).get_json()

        assert body['link'] == 'https://bit.ly/x'
        assert body['final_url'] == LINK

    def test_the_language_is_passed_through_for_the_refusal_wording(self, client, post, importing):
        stub = importing(result=imported())

        post(client, '/api/postings/import', json={'link': LINK, 'language': 'pt'})

        assert stub.calls == [(LINK, 'pt')]


class TestWhenItWillNotImport:
    def test_a_page_that_is_not_a_vacancy_is_a_422_with_the_reason_in_it(self, client, post, importing):
        importing(failure=NotAJobPosting('Esta página lista 20 vagas, não uma delas.'))

        answer = post(client, '/api/postings/import', json={'link': LINK})

        # 422 and not 400: the request was well formed, the page was not what it
        # needed to be. And the reason travels, because that sentence is the
        # only thing the person can act on.
        assert answer.status_code == 422
        assert 'lista 20 vagas' in answer.get_json()['error']

    def test_an_address_this_server_will_not_open_is_a_422(self, client, post, importing):
        # The rule itself is unit-tested against the metadata endpoint and the
        # private ranges; what this pins is that its refusal is a 422 and not a
        # 500, so the page shows the sentence instead of "something went wrong".
        importing(failure=AddressNotAllowed('Não abro endereços que carregam usuário e senha.'))

        answer = post(client, '/api/postings/import', json={'link': 'https://u:p@acme.com/'})

        assert answer.status_code == 422
        assert 'usuário e senha' in answer.get_json()['error']

    def test_availability_is_checked_before_the_address(self, client, post, importing):
        # Deliberate order: an instance with no browser should say that, rather
        # than answer a question about the address it was never going to open.
        stub = importing(available=False)

        answer = post(client, '/api/postings/import', json={'link': 'http://127.0.0.1/'})

        assert answer.status_code == 503
        assert stub.calls == []

    def test_a_page_that_did_not_load_is_a_502_because_it_is_worth_retrying(
        self, client, post, importing
    ):
        importing(failure=PageUnreachable('Essa página demorou demais para carregar.'))

        assert post(client, '/api/postings/import', json={'link': LINK}).status_code == 502

    def test_a_classifier_that_could_not_run_is_a_503_and_not_a_refusal(self, client, post, importing):
        # The distinction the fail-closed design turns on. Telling somebody
        # their link is not a vacancy when the truth is that nothing could look
        # at it is an argument they cannot win.
        importing(failure=PostingNotVerified('Não consegui conferir agora.'))

        assert post(client, '/api/postings/import', json={'link': LINK}).status_code == 503

    def test_no_browser_at_all_is_a_503_before_anything_is_attempted(self, client, post, importing):
        stub = importing(available=False)

        answer = post(client, '/api/postings/import', json={'link': LINK})

        assert answer.status_code == 503
        # Not called: an instance that cannot open links should say so rather
        # than start a browser to find out.
        assert stub.calls == []

    def test_and_the_same_when_the_fetcher_says_so_mid_flight(self, client, post, importing):
        importing(failure=FetchingUnavailable('Sem navegador.'))

        assert post(client, '/api/postings/import', json={'link': LINK}).status_code == 503

    def test_a_missing_link_is_a_422_naming_the_field(self, client, post, importing):
        importing(result=imported())

        answer = post(client, '/api/postings/import', json={})

        assert answer.status_code == 422
        assert 'link' in answer.get_json()['error']


class TestTheLimit:
    def test_a_burst_of_links_is_refused_rather_than_launching_browsers(
        self, client, post, importing, app
    ):
        # Every call is a browser launch and a model call, both triggered by
        # typing an address into a box.
        importing(result=imported())
        limit = app.extensions['resume_services'].settings.hourly_limit

        codes = [
            post(client, '/api/postings/import', json={'link': LINK}).status_code
            for _ in range(limit + 1)
        ]

        assert codes[-1] == 429
        assert codes[0] == 200


class TestWhatThePageIsToldUpFront:
    def test_the_profile_reports_whether_a_link_can_be_opened_here(self, client, post):
        # So the form can ask for the text instead of offering a link field that
        # cannot work. Without a model configured, the suite's instance cannot.
        body = client.get('/api/profile').get_json()

        assert body['link_import_available'] is False
