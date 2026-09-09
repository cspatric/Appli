"""Editing the profile — the file that every generation is checked against."""

from __future__ import annotations

import pytest

from app.application.billing import LOCAL_OWNER


def entries(client, section: str, language: str = 'en') -> list[dict]:
    return client.get(f'/api/profile?language={language}').get_json()[section]


class TestReading:
    def test_the_profile_comes_from_the_database(self, client):
        # Seeded from profile.yaml on the first run, and the database owns it
        # from then on.
        profile = client.get('/api/profile').get_json()

        assert profile['header']['name'] == 'Test Person'
        assert profile['experience'][0]['organization'] == 'Acme'

    def test_every_record_carries_the_id_an_edit_needs(self, client):
        assert all(entry['id'] for entry in entries(client, 'experience'))

    def test_courses_are_their_own_section(self, client):
        assert client.get('/api/profile').get_json()['courses'] == []

    def test_it_answers_in_the_language_asked_for(self, client):
        assert entries(client, 'experience', 'pt')[0]['title'] == 'Engenheiro Back-End'
        assert entries(client, 'experience', 'en')[0]['title'] == 'Back-End Engineer'


class TestWriting:
    def test_a_record_can_be_edited(self, client, post):
        current = entries(client, 'experience')
        current[0]['title'] = 'Staff Engineer'

        answer = post(client, '/api/profile/experience', json={'entries': current}, method='PUT')

        assert answer.status_code == 200
        assert entries(client, 'experience')[0]['title'] == 'Staff Engineer'

    def test_a_record_can_be_added(self, client, post):
        current = entries(client, 'experience')
        current.append({
            'title': 'Founding Engineer', 'organization': 'Initech',
            'period': 'Jan 2020 – Dec 2022', 'description': 'Built the first version.', 'tags': ['Go'],
        })

        post(client, '/api/profile/experience', json={'entries': current}, method='PUT')

        added = entries(client, 'experience')[-1]
        assert added['organization'] == 'Initech'
        assert added['id'], 'a new record gets an id of its own'

    def test_a_record_can_be_removed_by_leaving_it_out(self, client, post):
        current = entries(client, 'experience')
        post(client, '/api/profile/experience', json={'entries': current[:1]}, method='PUT')

        assert len(entries(client, 'experience')) == 1

    def test_order_comes_from_the_list(self, client, post):
        current = entries(client, 'experience')
        current.append({'title': 'Second', 'organization': 'B', 'period': '2020'})
        post(client, '/api/profile/experience', json={'entries': current}, method='PUT')

        reordered = list(reversed(entries(client, 'experience')))
        post(client, '/api/profile/experience', json={'entries': reordered}, method='PUT')

        assert entries(client, 'experience')[0]['title'] == 'Second'

    def test_ids_survive_an_edit(self, client, post):
        before = entries(client, 'experience')[0]['id']
        current = entries(client, 'experience')
        current[0]['description'] = 'Rewritten.'

        post(client, '/api/profile/experience', json={'entries': current}, method='PUT')

        assert entries(client, 'experience')[0]['id'] == before

    def test_editing_one_language_leaves_the_others_alone(self, client, post):
        # Otherwise a Portuguese edit silently deletes the English, and the
        # resume comes out in the wrong language a month later.
        current = entries(client, 'experience', 'pt')
        current[0]['title'] = 'Engenheiro de Plataforma'

        post(client, '/api/profile/experience?language=pt', json={'entries': current}, method='PUT')

        assert entries(client, 'experience', 'pt')[0]['title'] == 'Engenheiro de Plataforma'
        assert entries(client, 'experience', 'en')[0]['title'] == 'Back-End Engineer'

    def test_the_header_can_be_edited(self, client, post):
        header = client.get('/api/profile').get_json()['header']
        header['title'] = 'Staff Engineer | Platforms'

        post(client, '/api/profile/header', json={'header': header}, method='PUT')

        assert client.get('/api/profile').get_json()['header']['title'] == 'Staff Engineer | Platforms'

    def test_skills_can_be_edited(self, client, post):
        post(client, '/api/profile/skills', json={'skills': [
            {'label': 'Backend', 'technologies': 'Python (FastAPI), Go'},
            {'label': 'Infra', 'technologies': 'Docker, Terraform'},
        ]}, method='PUT')

        skills = client.get('/api/profile').get_json()['skills']
        assert skills['Infra'] == 'Docker, Terraform'
        assert 'Go' in skills['Backend']

    def test_courses_and_certificates_are_kept_apart(self, client, post):
        post(client, '/api/profile/courses', json={'entries': [
            {'title': 'Rust for Rustaceans', 'organization': 'O’Reilly', 'period': '2026'},
        ]}, method='PUT')

        profile = client.get('/api/profile').get_json()
        assert [entry['title'] for entry in profile['courses']] == ['Rust for Rustaceans']
        assert [entry['title'] for entry in profile['certificates']] == ['Meta Back-End Developer']

    def test_but_a_resume_sees_them_as_one_list(self, client, post, app):
        # The PDF has a single heading for both, and asking the model to keep a
        # distinction the page does not make only gives it a way to get it wrong.
        post(client, '/api/profile/courses', json={'entries': [
            {'title': 'Rust for Rustaceans', 'organization': 'O’Reilly', 'period': '2026'},
        ]}, method='PUT')

        # Bound to the account the client is signed in as. The repository is
        # unbound as the container builds it, and an unbound read answers for
        # nobody — which is the whole point of the owner column.
        profile = app.extensions['resume_services'].profile.for_owner(LOCAL_OWNER)
        material = profile.material('en').as_dict()

        assert len(material['certificates']) == 2

    def test_projects_can_be_edited(self, client, post):
        projects = client.get('/api/profile').get_json()['projects']
        projects[0]['technologies'] = ['Python', 'Postgres']

        post(client, '/api/profile/projects', json={'projects': projects}, method='PUT')

        assert client.get('/api/profile').get_json()['projects'][0]['technologies'] == [
            'Python', 'Postgres',
        ]


class TestTheRoadmap:
    """The learning path: shown to a reader, never handed to a model."""

    def test_it_starts_from_what_the_profile_already_claims(self, client):
        # A file written before the roadmap existed still describes somebody who
        # has learned things, so every technology in the profile arrives as a
        # step that is already done.
        profile = client.get('/api/profile').get_json()
        expected = [
            technology.strip()
            for technologies in profile['skills'].values()
            for technology in technologies.split(',')
            if technology.strip()
        ]

        assert [step['skill'] for step in profile['roadmap']] == expected
        assert all(step['learned'] for step in profile['roadmap'])
        assert profile['roadmap'][0]['note'] in profile['skills'], 'the family it came from'

    def test_a_step_can_be_added_as_not_yet_learned(self, client, post):
        current = client.get('/api/profile').get_json()['roadmap']
        current.append({'skill': 'Kubernetes', 'learned': False, 'note': 'next'})

        answer = post(client, '/api/profile/roadmap', json={'roadmap': current}, method='PUT')

        assert answer.status_code == 200
        added = client.get('/api/profile').get_json()['roadmap'][-1]
        assert added == {'skill': 'Kubernetes', 'learned': False, 'note': 'next'}

    def test_the_order_sent_is_the_order_kept(self, client, post):
        # It is a path, walked top to bottom, so the order is the content.
        post(client, '/api/profile/roadmap', method='PUT', json={'roadmap': [
            {'skill': 'Rust', 'learned': False},
            {'skill': 'Go', 'learned': True},
        ]})

        assert [step['skill'] for step in client.get('/api/profile').get_json()['roadmap']] == [
            'Rust', 'Go',
        ]

    def test_a_step_can_be_marked_learned(self, client, post):
        post(client, '/api/profile/roadmap', method='PUT',
             json={'roadmap': [{'skill': 'Rust', 'learned': False}]})
        post(client, '/api/profile/roadmap', method='PUT',
             json={'roadmap': [{'skill': 'Rust', 'learned': True}]})

        assert client.get('/api/profile').get_json()['roadmap'][0]['learned'] is True

    def test_a_step_with_no_skill_on_it_is_dropped(self, client, post):
        post(client, '/api/profile/roadmap', method='PUT', json={'roadmap': [
            {'skill': '  ', 'learned': False},
            {'skill': 'Elixir', 'learned': False},
        ]})

        assert [step['skill'] for step in client.get('/api/profile').get_json()['roadmap']] == [
            'Elixir',
        ]

    def test_it_is_not_material_a_resume_can_be_built_from(self, app, client, post):
        # The whole promise of the generator is that it can only claim what the
        # profile backs. A plan is not an achievement, so nothing the roadmap
        # names reaches either the prompt or the check that guards it.
        post(client, '/api/profile/roadmap', method='PUT',
             json={'roadmap': [{'skill': 'Kubernetes', 'learned': False}]})
        profile = app.extensions['resume_services'].profile

        assert 'roadmap' not in profile.raw()
        assert 'Kubernetes' not in repr(profile.material('en'))
        assert 'Kubernetes' not in repr(profile.raw())


class TestRefusals:
    def test_a_section_that_does_not_exist_is_a_404(self, client, post):
        answer = post(client, '/api/profile/salary', json={'entries': []}, method='PUT')

        assert answer.status_code == 404

    def test_a_body_with_nothing_for_the_section_is_refused(self, client, post):
        answer = post(client, '/api/profile/experience', json={'header': {}}, method='PUT')

        assert answer.status_code == 422
        assert 'carries nothing' in answer.get_json()['error']

    def test_a_malformed_record_is_refused_before_it_reaches_the_database(self, client, post):
        answer = post(client, '/api/profile/experience',
                      json={'entries': [{'organization': 'No title here'}]}, method='PUT')

        assert answer.status_code == 422

    def test_editing_needs_a_session_when_one_is_required(self, secured_client):
        answer = secured_client.put('/api/profile/experience', json={'entries': []})

        assert answer.status_code == 401

    @pytest.mark.parametrize('section', ['header', 'skills', 'experience', 'projects'])
    def test_and_a_csrf_token(self, secured_client, sign_in, section):
        sign_in(secured_client)

        answer = secured_client.put(f'/api/profile/{section}', json={'entries': []})

        assert answer.status_code == 403


class TestSpokenLanguages:
    """A language and a level, which the profile had nowhere to put.

    They were stored as prose — one row per interface language, each a line
    reading "Inglês: B2" — so the page could show a sentence and no form could
    offer a level to pick. A name and a code is what makes it a form.
    """

    def test_they_come_back_with_the_level_beside_the_name(self, client, post):
        post(client, '/api/profile/languages?language=en', method='PUT', json={'languages': [
            {'name': 'English', 'level': 'C1'},
            {'name': 'Spanish', 'level': 'A2'},
        ]})

        spoken = client.get('/api/profile?language=en').get_json()['languages']

        assert [(row['name'], row['level']) for row in spoken] == [
            ('English', 'C1'), ('Spanish', 'A2'),
        ]

    def test_the_order_is_the_one_that_was_sent(self, client, post):
        post(client, '/api/profile/languages?language=en', method='PUT', json={'languages': [
            {'name': 'Second', 'level': 'B1'},
            {'name': 'First', 'level': 'C2'},
        ]})

        spoken = client.get('/api/profile?language=en').get_json()['languages']

        assert [row['name'] for row in spoken] == ['Second', 'First']

    def test_saving_in_one_language_replaces_the_section_in_all_of_them(self, client, post):
        """A name typed in Portuguese is the name every reader gets.

        Worth stating because the other translated fields do not work this way:
        an entry carries an id, so a save merges the edited language into its
        map and leaves the other two alone. Languages have no ids — the section
        is a short ordered list, replaced whole — so there is no row to merge
        into, and the name that was typed is the one that stands.

        A reader in English then sees "Inglês", which is the fallback doing its
        job: showing what somebody wrote beats showing them nothing.
        """
        post(client, '/api/profile/languages?language=en', method='PUT', json={'languages': [
            {'name': 'English', 'level': 'B2'},
        ]})
        post(client, '/api/profile/languages?language=pt', method='PUT', json={'languages': [
            {'name': 'Inglês', 'level': 'C1'},
        ]})

        assert client.get('/api/profile?language=pt').get_json()['languages'] == [
            {'name': 'Inglês', 'level': 'C1'},
        ]
        assert client.get('/api/profile?language=en').get_json()['languages'] == [
            {'name': 'Inglês', 'level': 'C1'},
        ]

    def test_a_level_that_is_not_cefr_is_kept(self, client, post):
        # The profiles that exist say "Nativo". It is true, it is not CEFR, and
        # refusing it to tidy a dropdown would lose what somebody wrote.
        post(client, '/api/profile/languages?language=pt', method='PUT', json={'languages': [
            {'name': 'Português', 'level': 'Nativo'},
        ]})

        assert client.get('/api/profile?language=pt').get_json()['languages'][0]['level'] == 'Nativo'

    def test_a_language_with_no_name_is_dropped(self, client, post):
        post(client, '/api/profile/languages?language=en', method='PUT', json={'languages': [
            {'name': '  ', 'level': 'B1'},
            {'name': 'English', 'level': 'B1'},
        ]})

        assert len(client.get('/api/profile?language=en').get_json()['languages']) == 1

    def test_and_a_resume_prints_the_name_with_the_level(self, app, client, post):
        post(client, '/api/profile/languages?language=en', method='PUT', json={'languages': [
            {'name': 'English', 'level': 'C1'},
            {'name': 'Klingon', 'level': ''},
        ]})

        profile = app.extensions['resume_services'].profile.for_owner(LOCAL_OWNER)

        # A level when there is one, and just the name when there is not.
        assert profile.spoken_languages('en') == ['English — C1', 'Klingon']
