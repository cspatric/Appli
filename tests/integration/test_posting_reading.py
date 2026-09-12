"""The layouts on offer, and the reading that unlocks a generation."""

from __future__ import annotations

import pytest

from app.application.billing import LOCAL_OWNER
from app.domain.models import JobInsight

POSTING = (
    'Backend Engineer (Python) - Remote. FastAPI, PostgreSQL, Docker. '
    'Observability and CI/CD expected. Send your resume.'
)


def services_of(app):
    return app.extensions['resume_services']


class StubReader:
    """Answers like the cheap model did, without the cheap model.

    It writes through the real store, because the interesting half of this
    endpoint is that the reading is kept: the number somebody decided on has to
    still be there when they act on it.
    """

    def __init__(self, store, available=True, failure=None):
        self._store = store
        self.is_available = available
        self._failure = failure
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, posting, *, language='en', link='', owner=None):
        self.calls.append((posting, language, link))

        if self._failure is not None:
            raise self._failure

        return self._store.record(JobInsight(
            id=0, public_id='', owner=owner, link=link, job_posting=posting,
            title='Backend Engineer', company='Acme',
            summary='Python services, remote.', seniority='senior', arrangement='remote',
            pay_low=12000, pay_high=16000, pay_currency='BRL', pay_period='month',
            pay_is_stated=True,
            language=language,
            provider='nova',
            readings={language: {'summary': 'Python services, remote.'}},
        ))


class StubAsker:
    """The questions, without the model that writes them."""

    def __init__(self, questions=None, failure=None):
        self.questions = questions if questions is not None else []
        self.failure = failure
        self.calls: list[tuple[str, str, str | None]] = []

    def __call__(self, posting, *, language='en', owner=None):
        self.calls.append((posting, language, owner))

        if self.failure is not None:
            raise self.failure

        return list(self.questions)


@pytest.fixture
def asker(secured_app):
    """Swap the question writer for the stub, where the route will find it.

    On `secured_app`, not `app`: this endpoint carries a digest of somebody's
    profile, so every test of it signs in, and a signed-in test runs against
    the application built with sign-in required.
    """
    stub = StubAsker()
    object.__setattr__(services_of(secured_app), 'ask_about_profile', stub)

    return stub


@pytest.fixture
def reader(app):
    """Swap the reader for the stub, where the route will find it."""
    pieces = services_of(app)
    stub = StubReader(pieces.insights)
    object.__setattr__(pieces, 'read_posting', stub)

    return stub


class TestTheLayouts:
    def test_they_come_from_the_table_in_the_order_it_says(self, client):
        # Seeded from the built-in list on first boot; served from the table, so
        # an operator can retire one or reword a blurb without a deploy.
        body = client.get('/api/templates').get_json()

        assert [template['code'] for template in body['templates']] == [
            'classic', 'compact', 'modern', 'banner', 'sidebar',
        ]
        assert body['default'] == 'classic'

    def test_one_switched_off_in_the_table_stops_being_offered(self, client, database):
        with database.connect() as connection:
            connection.execute("UPDATE resume_models SET enabled = false WHERE code = 'compact'")

        codes = [t['code'] for t in client.get('/api/templates').get_json()['templates']]

        assert 'compact' not in codes
        assert 'classic' in codes

    def test_and_cannot_be_generated_with_either(self, client, post, database, stub_selector):
        with database.connect() as connection:
            connection.execute("UPDATE resume_models SET enabled = false WHERE code = 'compact'")

        answer = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en', 'template': 'compact',
        })

        assert answer.status_code == 422

    def test_a_name_edited_in_the_table_is_what_the_page_shows(self, client, database):
        with database.connect() as connection:
            connection.execute(
                "UPDATE resume_models SET name = 'Sóbrio' WHERE code = 'classic'"
            )

        names = {t['code']: t['name'] for t in client.get('/api/templates').get_json()['templates']}

        assert names['classic'] == 'Sóbrio'

    def test_each_one_says_what_it_is_for(self, client):
        # The picker shows the blurb under the name, and a layout with no words
        # on it is three identical cards.
        for template in client.get('/api/templates').get_json()['templates']:
            assert template['name'] and template['blurb'] and template['preview']

    def test_the_catalogue_is_public_like_the_plans(self, secured_client):
        # Somebody deciding whether to sign up should see what they would get.
        assert secured_client.get('/api/templates').status_code == 200


class TestTheExample:
    """A picture of a finished page, so choosing a layout is looking rather than guessing."""

    @pytest.mark.latex
    def test_it_draws_the_layout_as_a_vector(self, client):
        # An SVG, not a PDF: a PDF arrives wrapped in the browser's own viewer
        # and on a phone frequently does not render inline at all.
        answer = client.get('/api/templates/modern/example.svg')

        assert answer.status_code == 200
        assert answer.mimetype == 'image/svg+xml'
        assert answer.data.lstrip().startswith(b'<?xml'), 'not an SVG document'
        assert b'<svg' in answer.data

    @pytest.mark.latex
    def test_the_page_it_draws_is_the_fictional_person(self, client):
        # Not the visitor's own profile. Somebody choosing a layout on their
        # first visit has an empty one, so the honest preview of every layout
        # used to be a blank sheet -- shown to exactly the people with the most
        # reason to look.
        answer = client.get('/api/templates/classic/example.svg')

        assert answer.status_code == 200
        # The glyphs are paths, so the name is not searchable in the output; the
        # profile the page was built from is what this asserts instead.
        assert services_of(client.application).example.content('pt').experience[0]['role'] == (
            'Órbita Tecnologia | Desenvolvedora Backend'
        )

    @pytest.mark.latex
    def test_the_second_look_is_served_from_disk(self, client, settings):
        client.get('/api/templates/classic/example.svg?language=pt')

        # No account in the key. The example is one fictional resume shared by
        # everybody, so the first person to open a layout builds it and every
        # other request is a file read.
        assert (settings.output / 'examples' / 'classic-pt.svg').is_file()

    @pytest.mark.latex
    def test_no_model_is_called_to_draw_a_page(self, client, app):
        # The content is taken, not chosen. A preview that spent money to answer
        # a question about typography would be the wrong trade twice.
        answer = client.get('/api/templates/compact/example.svg')

        assert answer.status_code == 200
        assert app.extensions['resume_services'].settings.bedrock_api_key == '', 'no key here'

    def test_a_layout_that_is_not_offered_has_no_example(self, client):
        assert client.get('/api/templates/gothic/example.svg').status_code == 404

    def test_it_needs_a_session_when_one_is_required(self, secured_client):
        assert secured_client.get('/api/templates/classic/example.svg').status_code == 401

    def test_the_example_says_what_it_is(self, app):
        # The summary is the one part a real generation writes from scratch, so
        # the example says so rather than inventing prose, and it says out loud
        # that the person on the page is not real.
        example = services_of(app).example

        assert 'fictícios' in example.content('pt').summary
        assert 'fictional' in example.content('en').summary

    def test_it_is_the_reader_language_all_the_way_down(self, app):
        # Not only the labels: an English-labelled resume with Portuguese
        # bullets under it looks like a bug in the product.
        example = services_of(app).example

        assert example.content('en').experience[0]['role'].endswith('Backend Developer')
        assert example.content('es').experience[0]['role'].endswith('Desarrolladora Backend')

    def test_the_contact_details_cannot_reach_a_real_person(self, app):
        # Made up is not the same as safe to print: this page is served to
        # everybody, so the domain has to be one that cannot be registered and
        # the number one that does not ring.
        header = services_of(app).example.content('pt')
        contact = services_of(app).example._sample.header('pt')  # noqa: SLF001 - the rule is the point

        assert header.title
        assert contact['email'].endswith('@exemplo.com')
        assert '90000-0000' in contact['phone']


def row_id(app, public_id: str, owner: str | None = LOCAL_OWNER) -> int:
    """The internal id behind a public one, for the account that owns it.

    The API speaks uuids and the translation store is keyed by the row's own
    number, which is the right split — the number never leaves the server. A
    test that writes straight to the store has to cross that line explicitly
    rather than posting a uuid into a bigint column.

    The owner is passed because `find_public` requires one: it is the lookup a
    URL can reach, so it cannot be called without saying whose row is wanted.
    The default is the account the suite is signed in as: `client` runs against
    the seeded one, whose id is `local`.
    """
    found = app.extensions['resume_services'].repository.find_public(public_id, owner=owner)

    assert found is not None, f'no resume {public_id}'

    return found.id


class TestReadingAPosting:
    def test_it_answers_with_the_role_and_the_pay(self, client, post, reader):
        body = post(client, '/api/postings/reading', json={'job_posting': POSTING}).get_json()

        assert body['title'] == 'Backend Engineer'
        assert (body['pay_low'], body['pay_high'], body['pay_currency']) == (12000, 16000, 'BRL')
        assert body['pay_is_stated'] is True
        assert body['provider'] == 'nova'

    def test_and_says_nothing_about_the_candidate(self, client, post, reader):
        """This call is free and fires on every keystroke of a pasted advert.

        Judging a candidate against a posting needs their profile in the prompt
        and a model good enough to weigh it. Doing that for nothing, repeatedly,
        to answer a question nobody has yet — nothing is decided from a match
        score before the page exists — is the wrong call to make cheap. It moved
        onto the generation, which is what a credit pays for.
        """
        body = post(client, '/api/postings/reading', json={'job_posting': POSTING}).get_json()

        for absent in ('match_score', 'match_summary', 'strengths', 'gaps'):
            assert absent not in body, f'{absent} is the expensive half'

    def test_and_the_profile_never_reaches_the_cheap_model(self, app, client, post):
        """One fewer place somebody's name and jobs go.

        Asserted on the prompt rather than on the answer: the digest used to be
        pasted into it under CANDIDATE PROFILE, and a model cannot leak what it
        was never sent.
        """
        recorded: list[str] = []

        class Recording:
            is_available = True

            def structure(self, prompt: str, schema: dict):
                from app.infrastructure.llm.chain import ChainAnswer

                recorded.append(prompt)

                return ChainAnswer(payload={'title': 'x', 'summary': 'y'}, provider='stub')

        app.extensions['resume_services'].read_posting._chain = Recording()  # noqa: SLF001

        post(client, '/api/postings/reading', json={'job_posting': POSTING})

        assert recorded, 'the reader never called the chain'
        assert 'CANDIDATE PROFILE' not in recorded[0]
        assert 'Test Person' not in recorded[0]

    def test_the_reading_is_kept_and_can_be_fetched_back(self, client, post, reader):
        opened = post(client, '/api/postings/reading', json={'job_posting': POSTING}).get_json()

        again = client.get(f"/api/postings/reading/{opened['id']}")

        assert again.status_code == 200
        assert again.get_json()['title'] == opened['title']

    def test_the_link_travels_with_it_and_is_never_fetched(self, client, post, reader):
        body = post(client, '/api/postings/reading', json={
            'job_posting': POSTING, 'link': 'https://jobs.example.com/123',
        }).get_json()

        assert body['link'] == 'https://jobs.example.com/123'
        assert reader.calls[0][2] == 'https://jobs.example.com/123'

    def test_it_reads_in_the_language_asked_for(self, client, post, reader):
        post(client, '/api/postings/reading', json={'job_posting': POSTING, 'language': 'pt'})

        assert reader.calls[0][1] == 'pt'

    def test_a_fragment_too_short_to_be_a_posting_is_refused(self, client, post, reader):
        answer = post(client, '/api/postings/reading', json={'job_posting': 'hiring'})

        assert answer.status_code == 422
        assert reader.calls == [], 'and no model was paid to look at it'

    def test_a_reading_that_does_not_exist_is_a_404(self, client, reader):
        assert client.get('/api/postings/reading/9999').status_code == 404

    def test_it_says_so_when_no_small_model_is_configured(self, client, post, app):
        # The keys are pinned empty in the test settings, so this is the state a
        # laptop with no credentials is actually in.
        answer = post(client, '/api/postings/reading', json={'job_posting': POSTING})

        assert answer.status_code == 503
        assert 'No small model' in answer.get_json()['error']

    def test_a_provider_outage_is_reported_rather_than_guessed_around(self, client, post, app):
        from app.application.read_posting import PostingUnreadable

        pieces = services_of(app)
        object.__setattr__(pieces, 'read_posting', StubReader(
            pieces.insights, failure=PostingUnreadable('Nenhum modelo respondeu.'),
        ))

        answer = post(client, '/api/postings/reading', json={'job_posting': POSTING})

        assert answer.status_code == 503
        assert answer.get_json()['error'] == 'Nenhum modelo respondeu.'

    def test_reading_needs_a_session_when_one_is_required(self, secured_client):
        assert secured_client.post('/api/postings/reading', json={'job_posting': POSTING}).status_code == 401


class TestGeneratingFromIt:
    def test_the_chosen_layout_is_recorded_on_the_resume(self, client, post, stub_selector, reader):
        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en', 'template': 'modern',
        }).get_json()

        detail = client.get(f"/api/resumes/{opened['id']}").get_json()

        assert detail['template'] == 'modern'
        assert '\\definecolor{accent}' in detail['latex'], 'and it is the one that was rendered'

    def test_the_default_layout_is_used_when_none_is_named(self, client, post, stub_selector):
        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en',
        }).get_json()

        assert client.get(f"/api/resumes/{opened['id']}").get_json()['template'] == 'classic'

    def test_a_layout_this_deployment_does_not_have_is_refused(self, client, post, stub_selector):
        # Refused rather than silently swapped: somebody chose a layout, and
        # printing a different one is a worse answer than saying so.
        answer = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en', 'template': 'gothic',
        })

        assert answer.status_code == 422
        assert 'not a template' in answer.get_json()['error']

    def test_the_reading_it_was_decided_from_is_recorded(self, client, post, stub_selector, reader):
        reading = post(client, '/api/postings/reading', json={'job_posting': POSTING}).get_json()

        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en', 'insight_id': reading['id'],
        }).get_json()

        assert client.get(f"/api/resumes/{opened['id']}").get_json()['insight_id'] == reading['id']

    def test_a_reading_answers_once(self, client, post, stub_selector, reader):
        """The second press is refused rather than charged.

        A double-click, a refreshed tab and a retried request all look the same
        from here, and each of them would spend a credit on a decision somebody
        made once. The screen disables its button for the same reason; this is
        the half that holds when the button is not what is making the request.
        """
        reading = post(client, '/api/postings/reading', json={'job_posting': POSTING}).get_json()
        body = {'job_posting': POSTING, 'language': 'en', 'insight_id': reading['id']}

        first = post(client, '/api/resumes', json=body)
        again = post(client, '/api/resumes', json=body)

        assert first.status_code == 200, first.get_json()
        assert again.status_code == 409
        # And it says which resume, so the page can open it instead of paying.
        assert str(first.get_json()['id']) in again.get_json()['error']

    def test_and_the_second_one_costs_nothing(self, client, post, stub_selector, reader):
        reading = post(client, '/api/postings/reading', json={'job_posting': POSTING}).get_json()
        body = {'job_posting': POSTING, 'language': 'en', 'insight_id': reading['id']}
        post(client, '/api/resumes', json=body)
        spent = len(client.get('/api/credits').get_json()['history'])

        post(client, '/api/resumes', json=body)

        assert len(client.get('/api/credits').get_json()['history']) == spent

    def test_but_a_generation_with_no_reading_is_not_blocked(self, client, post, stub_selector):
        # There is nothing to be a second attempt *at*: two resumes with no
        # reading between them are two separate decisions.
        body = {'job_posting': POSTING, 'language': 'en'}

        assert post(client, '/api/resumes', json=body).status_code == 200
        assert post(client, '/api/resumes', json=body).status_code == 200

    def test_somebody_elses_reading_cannot_even_be_read(self, secured_app, secured_client, sign_in):
        # An id in a URL is a number somebody can change, so the lookup is
        # scoped by owner: not "you may not have it", but "it is not there". The
        # same scoped lookup is what decides whether a generation may record an
        # `insight_id`, so this covers both doors.
        pieces = services_of(secured_app)
        theirs = pieces.insights.record(JobInsight(
            id=0, public_id='', owner='someone-else', link='', job_posting=POSTING, title='T', company='',
            summary='', seniority='', arrangement='', pay_low=0, pay_high=0, pay_currency='',
            pay_period='', pay_is_stated=False,
        ))
        sign_in(secured_client)

        assert secured_client.get(f'/api/postings/reading/{theirs.id}').status_code == 404


class TestTheOtherLanguages:
    """The resume and the reading, said again by a cheaper model."""

    def test_a_reading_is_stored_in_the_language_it_was_written_in(self, client, post, reader):
        body = post(client, '/api/postings/reading', json={
            'job_posting': POSTING, 'language': 'pt',
        }).get_json()

        assert body['language'] == 'pt'
        # The stub reader writes no translations, which is exactly the state a
        # deployment with no cheap model configured is in.
        assert list(body['readings']) == ['pt']

    def test_a_resume_says_which_languages_it_can_be_read_in(self, client, post, stub_selector):
        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en',
        }).get_json()

        detail = client.get(f"/api/resumes/{opened['id']}").get_json()

        # One, here: the test settings configure no model to translate with, so
        # there is nothing beside the original.
        assert detail['languages'] == ['en']

    def test_a_language_with_no_translation_answers_with_the_original(self, client, post, stub_selector):
        # The document exists. Refusing to show it because it is not in Spanish
        # yet would be absurd.
        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en',
        }).get_json()

        detail = client.get(f"/api/resumes/{opened['id']}?language=es")

        assert detail.status_code == 200
        assert detail.get_json()['language'] == 'en'

    def test_a_stored_translation_is_what_that_language_answers_with(
        self, app, client, post, stub_selector,
    ):
        from app.domain.models import ResumeContent

        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en',
        }).get_json()
        pieces = services_of(app)
        pieces.translations.save(
            row_id(app, opened['id']),
            'es',
            ResumeContent(title='Ingeniero de Backend', summary='Servicios en Python.'),
            latex='% es',
            provider='translation',
        )

        detail = client.get(f"/api/resumes/{opened['id']}?language=es").get_json()

        assert detail['language'] == 'es'
        assert detail['content']['title'] == 'Ingeniero de Backend'
        assert detail['latex'] == '% es'
        assert sorted(detail['languages']) == ['en', 'es']

    @pytest.mark.latex
    def test_and_the_pdf_for_that_language_is_compiled_from_its_own_source(
        self, app, client, post, stub_selector,
    ):
        # A translation is a different document, so it has its own LaTeX and its
        # own PDF — the resume's cached one belongs to the original.
        from app.domain.models import ResumeContent

        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en',
        }).get_json()
        pieces = services_of(app)
        source = pieces.renderer.render(
            ResumeContent(title='Ingeniero', summary='Servicios en Python.'), 'es', 'classic',
        )
        pieces.translations.save(row_id(app, opened['id']), 'es', ResumeContent(title='Ingeniero'), source)

        answer = client.get(f"/api/resumes/{opened['id']}.pdf?language=es")

        assert answer.status_code == 200
        assert answer.mimetype == 'application/pdf'
        assert len(answer.data) > 1000

    def test_a_translation_can_be_written_again_over_a_bad_one(self, app, client, post, stub_selector):
        # A retry exists because the stored one was wrong; `DO NOTHING` would
        # have made the bad one permanent.
        from app.domain.models import ResumeContent

        opened = post(client, '/api/resumes', json={
            'job_posting': POSTING, 'language': 'en',
        }).get_json()
        store = services_of(app).translations
        internal = row_id(app, opened['id'])
        store.save(internal, 'pt', ResumeContent(title='Primeira tentativa'), '% one')
        store.save(internal, 'pt', ResumeContent(title='Segunda tentativa'), '% two')

        found = store.find(internal, 'pt')

        assert found is not None
        assert found[0].title == 'Segunda tentativa'
        assert store.languages(internal) == ['pt']


class TestWhatToAskBeforeGenerating:
    """The endpoint the quiz reads.

    What it is for: a profile is always out of date, the generator may only
    claim what the profile backs, and the two together cost somebody a job they
    were qualified for. The answers go into the profile through
    `PUT /api/profile/skills`; nothing here reaches the generator by itself.
    """

    def test_it_answers_with_the_questions_and_the_posting_it_read(
        self, secured_client, sign_in, asker, post,
    ):
        sign_in(secured_client)
        asker.questions = [
            {'skill': 'BigQuery', 'question': 'Você já usou BigQuery?', 'family': 'Dados'},
        ]

        answer = post(
            secured_client,
            '/api/postings/questions',
            json={'job_posting': POSTING, 'language': 'pt'},
        )

        assert answer.status_code == 200
        assert answer.get_json()['questions'] == [
            {'skill': 'BigQuery', 'question': 'Você já usou BigQuery?', 'family': 'Dados'},
        ]
        assert asker.calls[0][0] == POSTING
        assert asker.calls[0][1] == 'pt'

    def test_nothing_to_ask_is_an_answer_and_not_an_error(
        self, secured_client, sign_in, asker, post,
    ):
        # The usual case: the profile already covers what the posting names.
        sign_in(secured_client)

        answer = post(secured_client, '/api/postings/questions', json={'job_posting': POSTING})

        assert answer.status_code == 200
        assert answer.get_json()['questions'] == []

    def test_a_posting_too_short_to_read_is_refused_before_any_model(
        self, secured_client, sign_in, asker, post,
    ):
        sign_in(secured_client)

        answer = post(secured_client, '/api/postings/questions', json={'job_posting': 'hi'})

        assert answer.status_code == 422
        assert asker.calls == []

    def test_it_is_behind_the_sign_in(self, secured_client):
        # The prompt carries a digest of somebody's profile. Nothing about this
        # is public.
        assert secured_client.post(
            '/api/postings/questions', json={'job_posting': POSTING},
        ).status_code == 401
