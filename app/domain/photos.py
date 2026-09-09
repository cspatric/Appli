"""What may be a profile photograph.

The rules live here rather than in the route because they are the same three
questions wherever a picture arrives from -- an upload, or a provider's own
avatar fetched at sign-in -- and a check that exists on one path only is a check
that the other path is missing.

**A closed list of types.** Not "any image": SVG is a document that can carry
script, and serving one from this origin would be serving script from this
origin. The three raster formats every browser and every camera roll produce are
enough for a face.

**A size limit that is about the page, not about the disk.** 2 MB is far more
than a 96-pixel avatar needs; it is small enough that a row of them is not a
slow page and that a request body cannot be used to fill a table.

**The type is read from the bytes, not from the request.** A browser sends what
it likes in `Content-Type`, and the file picker's own guess comes from the file
name. The first bytes of a PNG are a PNG.
"""

from __future__ import annotations

from dataclasses import dataclass

#: What may be stored, by magic number. Ordered longest-first is unnecessary --
#: no prefix here is a prefix of another -- but the check is explicit either way.
SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'\xff\xd8\xff', 'image/jpeg'),
)

#: WEBP needs two checks: "RIFF", four bytes of length, then "WEBP".
WEBP_HEAD = b'RIFF'
WEBP_TAG = b'WEBP'

#: Two megabytes. See the module docstring.
MAX_BYTES = 2 * 1024 * 1024

#: Below this there is no picture, only a truncated download.
MIN_BYTES = 64


class PhotoRefused(Exception):
    """The bytes are not a picture this application will store.

    It carries a ``reason`` and not a sentence. Which of the three rules was
    broken is a fact about the file; how that is worded, and in which of the
    three languages the interface speaks, is the interface's business. A domain
    module that raises a Portuguese string has decided what language its reader
    speaks -- and this one is raised on two paths, one of which is a sign-in
    with no reader at all.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


#: The three ways a file is refused. The route turns these into sentences.
TOO_LARGE = 'too_large'
TOO_SMALL = 'too_small'
UNSUPPORTED = 'unsupported'


@dataclass(frozen=True)
class Photo:
    """A stored photograph."""

    mime: str
    data: bytes
    source: str = 'upload'
    updated_at: str = ''


def sniff(data: bytes) -> str:
    """The type these bytes actually are, or ``''``."""
    for signature, mime in SIGNATURES:
        if data.startswith(signature):
            return mime

    if data[:4] == WEBP_HEAD and data[8:12] == WEBP_TAG:
        return 'image/webp'

    return ''


def accept(data: bytes, *, source: str = 'upload') -> Photo:
    """The bytes as a photograph, or raise ``PhotoRefused``.

    The refusal names which rule was broken, because all three are things a
    person can act on: pick a smaller file, pick a different format, or pick a
    file that is not empty. Naming, not wording -- see ``PhotoRefused``.
    """
    if len(data) > MAX_BYTES:
        raise PhotoRefused(TOO_LARGE)

    if len(data) < MIN_BYTES:
        raise PhotoRefused(TOO_SMALL)

    mime = sniff(data)

    if not mime:
        raise PhotoRefused(UNSUPPORTED)

    return Photo(mime=mime, data=data, source=source)
