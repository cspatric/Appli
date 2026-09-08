"""Serving the built frontend."""

from __future__ import annotations

import pytest


class TestWithoutABuild:
    def test_the_root_explains_how_to_start_the_dev_server(self, client):
        # A 404 here looks like a broken application rather than a missing build
        # step, which is what anyone who cloned the repo and ran the API first
        # would hit.
        page = client.get('/').get_data(as_text=True)

        assert 'npm run dev' in page
        assert '/docs' in page

    def test_the_api_is_up_either_way(self, client):
        assert client.get('/api/profile').status_code == 200


class TestWithABuild:
    @pytest.fixture
    def built(self, settings, tmp_path):
        build = tmp_path / 'dist'
        (build / 'assets').mkdir(parents=True)
        (build / 'index.html').write_text('<div id="root"></div>', encoding='utf-8')
        (build / 'assets' / 'index-abc123.js').write_text('console.log(1)', encoding='utf-8')
        object.__setattr__(settings, 'frontend', build)

        from app import create_app

        return create_app(settings).test_client()

    def test_the_root_serves_the_application(self, built):
        answer = built.get('/')

        assert answer.status_code == 200
        assert b'id="root"' in answer.data

    def test_assets_are_served(self, built):
        assert built.get('/assets/index-abc123.js').status_code == 200

    def test_and_cached_hard_because_their_names_carry_a_hash(self, built):
        # A new build produces new filenames; nothing has to be invalidated.
        headers = built.get('/assets/index-abc123.js').headers

        assert 'immutable' in headers['Cache-Control']

    def test_an_unknown_asset_is_a_404_not_the_index(self, built):
        assert built.get('/assets/nope.js').status_code == 404
