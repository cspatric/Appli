"""Editing the profile — the file that every generation is checked against."""

from __future__ import annotations

import pytest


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

        material = app.extensions['resume_services'].profile.material('en').as_dict()

        assert len(material['certificates']) == 2

    def test_projects_can_be_edited(self, client, post):
        projects = client.get('/api/profile').get_json()['projects']
        projects[0]['technologies'] = ['Python', 'Postgres']

        post(client, '/api/profile/projects', json={'projects': projects}, method='PUT')

        assert client.get('/api/profile').get_json()['projects'][0]['technologies'] == [
            'Python', 'Postgres',
        ]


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
