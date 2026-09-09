"""Generating with nothing to generate from.

The interesting part is the order: the refusal has to land before the record is
created and before the credit moves, because the whole point of it is that a
person with an empty profile should not pay for a page with their name on it.
"""

from __future__ import annotations

import pytest

from app.domain.models import ProfileMaterial
from app.domain.readiness import has_material


class TestTheRule:
    def test_nothing_at_all_is_nothing_to_build_from(self):
        assert not has_material(ProfileMaterial(), {})

    @pytest.mark.parametrize('section', ['experience', 'education', 'courses', 'certificates',
                                         'projects'])
    def test_one_record_anywhere_is_enough(self, section):
        # Empty means empty, not thin: a first job with only a degree behind it
        # is a resume, and so is a list of courses.
        assert has_material(ProfileMaterial(**{section: [{'title': 'Something'}]}), {})

    def test_and_so_are_skills_on_their_own(self):
        # Somebody who has listed what they work with has said something true.
        assert has_material(ProfileMaterial(), {'Backend': 'Python, Postgres'})

    def test_an_empty_skills_table_does_not_count(self):
        assert not has_material(ProfileMaterial(), {})


@pytest.fixture
def empty_profile(database):
    """Strips the seeded profile, leaving the account with nothing to say."""
    with database.connect() as connection:
        # `profile_entries` holds experience, education, courses and
        # certificates in one table, keyed by section.
        for table in ('profile_entries', 'profile_projects', 'profile_skills'):
            connection.execute(f'DELETE FROM {table}')  # noqa: S608 - a fixed list of names


class TestTheEndpoint:
    def test_it_refuses_before_anything_is_charged(self, post, client, empty_profile, database):
        answer = post(client, '/api/resumes', json={
            'job_posting': 'Vaga de pessoa desenvolvedora backend. ' * 12,
            'language': 'pt',
            'template': 'classic',
        })

        assert answer.status_code == 422
        assert 'nothing to build from' in answer.get_json()['error']

        # Nothing left behind: no record to clean up, and no ledger movement.
        with database.connect() as connection:
            resumes = connection.execute('SELECT count(*) AS n FROM resumes').fetchone()
            charges = connection.execute(
                "SELECT count(*) AS n FROM credit_entries WHERE reason = 'generation'"
            ).fetchone()

        assert (resumes['n'], charges['n']) == (0, 0)

    def test_a_profile_with_one_record_is_allowed_through(self, post, client, empty_profile):
        # Through the API rather than into the table: whose rows these are is
        # decided by the request, and a test that guesses the owner column is a
        # test that passes for the wrong reason.
        assert post(client, '/api/profile/skills', method='PUT', json={
            'skills': [{'label': 'Backend', 'technologies': 'Python, Postgres'}],
        }).status_code == 200

        answer = post(client, '/api/resumes', json={
            'job_posting': 'Vaga de pessoa desenvolvedora backend. ' * 12,
            'language': 'pt',
            'template': 'classic',
        })

        assert answer.status_code != 422
