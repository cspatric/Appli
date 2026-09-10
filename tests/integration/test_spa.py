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


@pytest.fixture
def built(settings, tmp_path):
    """An app whose frontend directory holds everything a real build puts there."""
    build = tmp_path / 'dist'
    (build / 'assets').mkdir(parents=True)
    (build / 'icons').mkdir(parents=True)
    (build / 'index.html').write_text('<div id="root"></div>', encoding='utf-8')
    (build / 'assets' / 'index-abc123.js').write_text('console.log(1)', encoding='utf-8')
    (build / 'manifest.webmanifest').write_text('{"name": "Currículo"}', encoding='utf-8')
    (build / 'favicon.svg').write_text('<svg/>', encoding='utf-8')
    (build / 'robots.txt').write_text('User-agent: *\nAllow: /$\n', encoding='utf-8')
    (build / 'sitemap.xml').write_text('<urlset/>', encoding='utf-8')
    (build / 'sw.js').write_text('self.addEventListener("fetch", () => {})', encoding='utf-8')
    (build / 'icons' / 'icon-192.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    object.__setattr__(settings, 'frontend', build)

    from app import create_app

    return create_app(settings).test_client()


class TestWithABuild:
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

    def test_a_front_end_route_is_answered_with_the_application(self, built):
        # The routes are real paths -- `/generate/4`, not `/#/generate/4` -- so
        # the browser asks this server for them and this server has to hand back
        # the same document every time. Somebody who reloads on a résumé, or who
        # follows a link straight to one, gets the application; it reads the path
        # itself from there.
        for path in ('/profile', '/generate/4', '/plans/season', '/profile/edit/experience'):
            answer = built.get(path)

            assert answer.status_code == 200, path
            assert b'id="root"' in answer.data, path

    def test_but_a_path_this_server_owns_still_fails_as_itself(self, built):
        # The whole risk of a catch-all. A mistyped endpoint answered with a
        # page of HTML and a 200 leaves the caller unable to tell a wrong URL
        # from a wrong answer.
        for path in ('/api/nope', '/auth/nope', '/appmax/nope', '/metrics/nope'):
            assert built.get(path).status_code == 404, path

    def test_and_the_endpoints_themselves_are_untouched(self, built):
        # Werkzeug prefers a literal rule to one with a converter in it, so
        # every real route still wins its own path. `/api/profile` answers 401
        # here because this client carries no session -- which is the point:
        # the endpoint ran, rather than being handed the index page.
        answer = built.get('/api/profile')

        assert answer.status_code == 401
        assert b'id="root"' not in answer.data
        assert built.get('/openapi.json').status_code == 200

    def test_the_crawler_files_are_served_as_themselves(self, built):
        # Without their own routes these match the catch-all, and a crawler
        # asking what it may index is handed the application's index page --
        # which parses as no rules at all.
        robots = built.get('/robots.txt')

        assert robots.status_code == 200
        assert 'text/plain' in robots.headers['Content-Type']
        assert b'Sitemap' in robots.data or b'User-agent' in robots.data

        sitemap = built.get('/sitemap.xml')

        assert sitemap.status_code == 200
        assert 'xml' in sitemap.headers['Content-Type']

    def test_a_front_end_route_without_a_build_says_so(self, client):
        # The same answer the root gives: whoever cloned the repository and ran
        # the API first should read the missing build step, not a 404.
        assert 'npm run dev' in client.get('/profile').get_data(as_text=True)


class TestInstallable:
    """The files a browser needs before it will offer to install this."""

    def test_the_manifest_is_served_from_the_root(self, built):
        # `start_url` and `scope` in it are resolved against its own URL, so it
        # is only correct here.
        answer = built.get('/manifest.webmanifest')

        assert answer.status_code == 200
        assert b'Curr' in answer.data

    def test_the_worker_is_served_from_the_root(self, built):
        # A worker's scope is the directory it came from. Served from /assets it
        # could control /assets and nothing else, which is no use to anybody.
        assert built.get('/sw.js').status_code == 200

    def test_the_worker_is_not_cached(self, built):
        # It decides what every later request is answered from. A stale copy is
        # a stale application, with no way to correct it from the server.
        assert 'no-cache' in built.get('/sw.js').headers['Cache-Control']

    def test_the_icons_are_served(self, built):
        assert built.get('/icons/icon-192.png').status_code == 200

    def test_the_icons_are_cached_but_not_forever(self, built):
        # Their names carry no content hash -- the manifest names them literally
        # -- so `immutable` would be a promise this cannot keep.
        caching = built.get('/icons/icon-192.png').headers['Cache-Control']

        assert 'max-age=604800' in caching
        assert 'immutable' not in caching

    def test_the_favicon_is_served(self, built):
        assert built.get('/favicon.svg').status_code == 200

    def test_a_missing_icon_is_a_404_not_the_index(self, built):
        assert built.get('/icons/nope.png').status_code == 404

    def test_the_csp_lets_the_page_load_its_own_manifest_and_worker(self, built):
        # Both fall back to `default-src`, which is `'self'`. Named here because
        # a tightened `default-src` with no `manifest-src` beside it is exactly
        # how an installable app quietly stops being installable.
        policy = built.get('/').headers['Content-Security-Policy']

        assert "default-src 'self'" in policy
