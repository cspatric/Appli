"""Taking the photograph a provider already has.

A Google account arrives at the callback carrying a `picture` claim. Fetching it
once, here, is what makes a profile have a face on the first screen somebody
sees instead of a grey circle they have to go and fix.

Three rules, and each is a way this could go wrong:

- **It never fails a sign-in.** A slow avatar host, a 404, a picture that is not
  a picture -- every one of them ends as a log line. Somebody signing in is
  signing in, not uploading an image.
- **It never overwrites a chosen picture.** ``keep_chosen`` is a condition on the
  write, so a person who uploaded their own photograph keeps it through every
  later sign-in.
- **It reads a bounded amount.** The URL comes from a token, but the response
  comes from the internet, and a streamed read with a cap is the difference
  between a 2 MB limit and a promise.
"""

from __future__ import annotations

import logging

import httpx

from ..domain.photos import MAX_BYTES, PhotoRefused, accept
from ..domain.ports import PhotoStore

log = logging.getLogger(__name__)

#: Short. This runs inside the callback that is holding a browser.
TIMEOUT = 6.0

#: Where a provider's avatar may live. An identity token is signed, but the URL
#: inside it is still a URL, and following an arbitrary one from inside the
#: network is how a server ends up fetching something on somebody's behalf.
ALLOWED_HOSTS = (
    'lh3.googleusercontent.com',
    'lh4.googleusercontent.com',
    'lh5.googleusercontent.com',
    'lh6.googleusercontent.com',
)


def allowed(url: str) -> bool:
    """Whether this is an avatar host this application will call."""
    if not url.startswith('https://'):
        return False

    host = url[len('https://'):].split('/')[0].split(':')[0].lower()

    return host in ALLOWED_HOSTS


class Avatars:
    """Fetches a provider's avatar into the photo store."""

    def __init__(self, photos: PhotoStore) -> None:
        self._photos = photos

    def adopt(self, owner: str, url: str) -> bool:
        """Store the picture at ``url`` for ``owner``, unless they chose one.

        Answers whether a photograph was written, which is a fact worth logging
        and nothing else: no caller changes what it does either way.
        """
        if not url or not allowed(url):
            return False

        try:
            data = self._read(url)
            photo = accept(data, source='google')
        except (httpx.HTTPError, PhotoRefused, OSError) as failure:
            log.info('No avatar taken for %s: %s', owner, failure)

            return False

        written = self._photos.put(owner, photo, keep_chosen=True)

        if written:
            log.info('Took the provider avatar for %s (%d bytes)', owner, len(photo.data))

        return written

    @staticmethod
    def _read(url: str) -> bytes:
        """The response body, up to the limit, and not a byte past it."""
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as client, \
                client.stream('GET', url) as answer:
            answer.raise_for_status()
            body = bytearray()

            for chunk in answer.iter_bytes():
                body.extend(chunk)

                if len(body) > MAX_BYTES:
                    raise PhotoRefused('the avatar is larger than the limit')

            return bytes(body)
