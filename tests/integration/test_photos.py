"""The profile photograph: what may be stored, and who may see it.

The interesting half is refusal. This is an endpoint that takes bytes from a
browser and serves them back from this origin, which is the shape of a stored
XSS if the type is ever taken on trust -- so most of what follows is a file
pretending to be a picture.
"""

from __future__ import annotations

import io

import pytest

from app.domain.photos import MAX_BYTES, Photo, PhotoRefused, accept, sniff
from app.infrastructure.persistence.postgres_photo import PostgresPhotos

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 200
JPEG = b'\xff\xd8\xff\xe0' + b'0' * 200
WEBP = b'RIFF' + b'\x00\x00\x00\x00' + b'WEBP' + b'0' * 200


class TestWhatCounts:
    @pytest.mark.parametrize(('data', 'mime'), [
        (PNG, 'image/png'), (JPEG, 'image/jpeg'), (WEBP, 'image/webp'),
    ])
    def test_the_three_formats_a_camera_roll_produces(self, data, mime):
        assert accept(data).mime == mime

    def test_an_svg_is_not_a_picture(self):
        # It is a document that can carry script, and this is served from the
        # application's own origin.
        with pytest.raises(PhotoRefused):
            accept(b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>' + b' ' * 200)

    def test_a_png_name_on_a_script_does_not_help(self):
        # The type is read from the bytes. Nothing about the request is trusted.
        assert sniff(b'#!/bin/sh\nrm -rf /' + b'0' * 200) == ''

    def test_something_larger_than_the_limit(self):
        # A reason, not a sentence: the wording is the interface's, and this
        # module is also reached from a sign-in, where there is no reader.
        with pytest.raises(PhotoRefused, match='too_large'):
            accept(b'\x89PNG\r\n\x1a\n' + b'0' * MAX_BYTES)

    def test_and_something_that_is_barely_anything(self):
        with pytest.raises(PhotoRefused):
            accept(b'\x89PNG\r\n\x1a\n')


@pytest.fixture
def photos(database):
    return PostgresPhotos(database)


class TestTheStore:
    def test_an_account_with_no_photograph_has_none(self, photos):
        assert photos.get('nobody') is None

    def test_what_goes_in_comes_back(self, photos):
        photos.put('alice', Photo(mime='image/png', data=PNG))

        kept = photos.get('alice')

        assert (kept.mime, kept.data) == ('image/png', PNG)

    def test_a_second_photograph_replaces_the_first(self, photos):
        # One row per account: nobody wants the history of their own avatar.
        photos.put('alice', Photo(mime='image/png', data=PNG))
        photos.put('alice', Photo(mime='image/jpeg', data=JPEG))

        assert photos.get('alice').mime == 'image/jpeg'

    def test_a_provider_may_fill_an_empty_slot(self, photos):
        assert photos.put('alice', Photo(mime='image/png', data=PNG, source='google'),
                          keep_chosen=True)
        assert photos.get('alice').source == 'google'

    def test_and_may_replace_its_own_earlier_one(self, photos):
        photos.put('alice', Photo(mime='image/png', data=PNG, source='google'), keep_chosen=True)

        photos.put('alice', Photo(mime='image/jpeg', data=JPEG, source='google'), keep_chosen=True)

        assert photos.get('alice').mime == 'image/jpeg'

    def test_but_never_one_somebody_chose(self, photos):
        # The rule that makes signing in again safe for anybody who uploaded a
        # picture on purpose.
        photos.put('alice', Photo(mime='image/png', data=PNG, source='upload'))

        written = photos.put(
            'alice', Photo(mime='image/jpeg', data=JPEG, source='google'), keep_chosen=True
        )

        assert not written
        assert photos.get('alice').mime == 'image/png'

    def test_two_accounts_do_not_share_a_face(self, photos):
        photos.put('alice', Photo(mime='image/png', data=PNG))
        photos.put('bob', Photo(mime='image/jpeg', data=JPEG))

        assert photos.get('alice').mime == 'image/png'
        assert photos.get('bob').mime == 'image/jpeg'

    def test_the_account_with_no_owner_is_an_account_too(self, photos):
        # A deployment with no sign-in is one person, not everybody, and `NULL`
        # is that person's key.
        photos.put(None, Photo(mime='image/png', data=PNG))

        assert photos.get(None).mime == 'image/png'

    def test_forgetting_leaves_nothing(self, photos):
        photos.put('alice', Photo(mime='image/png', data=PNG))

        assert photos.forget('alice') == 1
        assert photos.get('alice') is None


def upload(post, client, data: bytes, name: str = 'face.png'):
    """A file picked in a browser, CSRF header and all."""
    return post(
        client,
        '/api/profile/photo',
        data={'file': (io.BytesIO(data), name)},
        content_type='multipart/form-data',
    )


class TestTheEndpoint:
    def test_there_is_no_photograph_until_there_is_one(self, post, client):
        assert client.get('/api/profile/photo').status_code == 404

    def test_one_uploaded_is_served_back_as_itself(self, post, client):
        assert upload(post, client, PNG).status_code == 204

        answer = client.get('/api/profile/photo')

        assert answer.status_code == 200
        assert answer.mimetype == 'image/png'
        assert answer.data == PNG

    def test_it_is_never_served_to_a_shared_cache(self, post, client):
        # It is one person's face. A proxy holding it would hand it to whoever
        # asks next through the same proxy.
        upload(post, client, PNG)

        assert 'private' in client.get('/api/profile/photo').headers['Cache-Control']

    def test_a_browser_that_already_has_it_is_told_so(self, post, client):
        upload(post, client, PNG)
        tag = client.get('/api/profile/photo').headers['ETag']

        assert client.get('/api/profile/photo', headers={'If-None-Match': tag}).status_code == 304

    def test_an_svg_is_refused_whatever_it_is_called(self, post, client):
        answer = upload(post, client, b'<svg xmlns="http://www.w3.org/2000/svg"/>' + b' ' * 200,
                        name='face.png')

        assert answer.status_code == 415
        assert client.get('/api/profile/photo').status_code == 404

    def test_a_request_with_no_file_says_so(self, post, client):
        assert post(client, '/api/profile/photo', data={}).status_code == 422

    def test_removing_it_goes_back_to_no_photograph(self, post, client):
        upload(post, client, PNG)

        assert post(client, '/api/profile/photo', method='DELETE').status_code == 204
        assert client.get('/api/profile/photo').status_code == 404

    def test_all_three_are_behind_the_sign_in(self, post, secured_client):
        # The face is the one piece of a profile that is a picture of a person.
        assert secured_client.get('/api/profile/photo').status_code == 401
        assert upload(post, secured_client, PNG).status_code == 401
        assert post(secured_client, '/api/profile/photo', method='DELETE').status_code == 401
