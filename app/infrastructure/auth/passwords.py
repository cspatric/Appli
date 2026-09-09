"""Hashing a password, and checking one.

``hashlib.scrypt`` from the standard library rather than argon2 or bcrypt from
PyPI. Not because it is better -- argon2id would be the first choice on a
greenfield service -- but because it is memory-hard, it is in the interpreter
already, and a dependency that has to be installed to *log in* is a dependency
that takes the whole application down when a wheel fails to build. The
parameters below are what make it slow; they are the part worth arguing about,
and they are stored inside every hash so raising them later does not invalidate
the passwords already set.

The stored form is ``scrypt$n$r$p$salt$key``, all base64. Self-describing on
purpose: verification reads the cost out of the hash it is checking rather than
out of this module, so an account created under today's parameters keeps working
after they change, and ``needs_rehash`` says which ones are worth upgrading the
next time their owner types the password.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

#: CPU/memory cost. 2**15 blocks of 8 * 128 bytes is about 32 MiB per hash and
#: roughly 60-100 ms on a laptop -- slow enough to make a stolen table
#: expensive, fast enough that a login does not feel broken. Raising N is the
#: knob; r and p are left at the values the RFC uses as its baseline.
N = 2 ** 15
R = 8
P = 1

#: OpenSSL refuses a scrypt that asks for more than 32 MiB unless it is told
#: otherwise, and ``128 * N * r`` is exactly 32 MiB at the parameters above --
#: over the line once its own overhead is counted. Without this the hash raises
#: "memory limit exceeded" and nobody can register at all. Double the
#: requirement, so raising N once more does not hit the same wall.
MAX_MEMORY = 64 * 1024 * 1024

#: 16 bytes, per password. The salt is what stops one rainbow table from
#: covering every account, so it is never shared and never derived from the
#: email.
SALT_BYTES = 16
KEY_BYTES = 32

PREFIX = 'scrypt'


def hash_password(password: str) -> str:
    """Turn a password into the string that goes in ``users.password_hash``."""
    if not password:
        raise ValueError('Refusing to hash an empty password.')

    salt = secrets.token_bytes(SALT_BYTES)
    key = hashlib.scrypt(
        password.encode(), salt=salt, n=N, r=R, p=P, dklen=KEY_BYTES, maxmem=MAX_MEMORY
    )

    return '$'.join((PREFIX, str(N), str(R), str(P), _encode(salt), _encode(key)))


def verify(password: str, stored: str) -> bool:
    """Does this password produce the stored hash?

    ``False`` for anything unparseable, and ``False`` for an empty stored hash
    even against an empty password. That second case is the one that matters:
    an account that only ever signed in with Google has no password, and a
    comparison that treated '' as a match would let anybody in with a blank
    field.
    """
    if not password or not stored:
        return False

    try:
        prefix, raw_n, raw_r, raw_p, raw_salt, raw_key = stored.split('$')
        n, r, p = int(raw_n), int(raw_r), int(raw_p)
        salt, expected = _decode(raw_salt), _decode(raw_key)
    except (ValueError, TypeError):
        return False

    if prefix != PREFIX or not salt or not expected:
        return False

    try:
        candidate = hashlib.scrypt(
            password.encode(), salt=salt, n=n, r=r, p=p, dklen=len(expected), maxmem=MAX_MEMORY
        )
    except ValueError:
        # Parameters the interpreter refuses (a corrupt row, or one written by a
        # build with a smaller memory limit). Not a match, and not a crash on a
        # login route.
        return False

    # Constant time: a comparison that returns early tells an attacker how much
    # of the key they got right.
    return hmac.compare_digest(candidate, expected)


def needs_rehash(stored: str) -> bool:
    """Was this hash made with weaker parameters than the ones above?

    Called after a successful sign-in, which is the only moment the plaintext
    exists and an upgrade is possible.
    """
    try:
        prefix, raw_n, raw_r, raw_p, _, _ = stored.split('$')
    except ValueError:
        return True

    return prefix != PREFIX or (int(raw_n), int(raw_r), int(raw_p)) != (N, R, P)


def _encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _decode(value: str) -> bytes:
    return base64.b64decode(value.encode())
