"""Accounts, and the external identities pointing at them.

Two tables behind one class, because they are never useful apart: every question
this application asks about a user ("who is signing in with this address", "who
does this Google subject belong to") is answered by one or the other, and the
answer is always a ``User``.

Three things here are deliberate and easy to get wrong:

**Addresses are compared folded.** Postgres compares text case-sensitively, so
without ``lower()`` on both sides ``Patrick@x.com`` and ``patrick@x.com`` are two
accounts -- and the second one starts with an empty profile, which is a support
ticket that reads like data loss.

**Linking is an upsert on (provider, subject), not on the email.** The subject is
what a provider promises will not move; the address is precisely the field that
does.

**No hash ever leaves this module.** ``User`` carries ``has_password``, and
verification happens here, where the stored form is already in hand.
"""

from __future__ import annotations

import logging
import uuid

from psycopg import Connection
from psycopg.rows import DictRow

from ...domain.errors import AccessDenied
from ...domain.models import Identity, User
from ..auth import passwords
from .postgres import Database, stamp

log = logging.getLogger(__name__)


class PostgresUsers:
    """The accounts table, and the identities that resolve to it."""

    def __init__(self, database: Database) -> None:
        self._db = database

    # --- Reading --------------------------------------------------------------

    def find(self, user_id: str) -> User | None:
        with self._db.connect() as connection:
            return self._row(self._by_id(connection, user_id))

    def find_by_email(self, email: str) -> User | None:
        with self._db.connect() as connection:
            return self._row(self._by_email(connection, email))

    def count(self) -> int:
        with self._db.connect() as connection:
            row = connection.execute('SELECT COUNT(*) AS total FROM users').fetchone()

            return int(row['total']) if row else 0

    # --- Registering and signing in ------------------------------------------

    def register(self, *, email: str, name: str, password: str) -> User:
        """Create an account with a password, or refuse a taken address.

        ``AccessDenied`` rather than a bespoke error: the route turns it into a
        403 with this message, and "already registered" is the one thing a
        sign-up form has to be able to say clearly.
        """
        address = email.strip()

        if not address:
            raise AccessDenied('An account needs an email address.')

        stored = passwords.hash_password(password)

        with self._db.connect() as connection:
            existing = self._by_email(connection, address)

            if existing is not None:
                raise AccessDenied(f'{address} already has an account here.')

            user_id = str(uuid.uuid4())
            connection.execute(
                'INSERT INTO users (id, email, name, password_hash) VALUES (%s, %s, %s, %s)',
                (user_id, address, name.strip(), stored),
            )

            log.info('Registered %s', address)

            return self._row(self._by_id(connection, user_id))  # type: ignore[return-value]

    def ensure_default(self, *, user_id: str, email: str, name: str, password: str) -> User | None:
        """Create the account this instance was seeded with, once.

        Its id is fixed rather than generated, and the value is the owner key the
        application used before accounts existed. That is the whole migration:
        every resume, credit entry and purchase already written under ``local``
        belongs to this account the moment it exists, with nothing re-keyed.

        Marked as onboarded on creation. The data it inherits is the answer to
        every question the onboarding asks, and walking somebody through a form
        that is already filled in is not an introduction, it is a chore.

        Returns ``None`` when there is already an account here -- this runs on
        every boot and must never overwrite a password somebody changed.
        """
        with self._db.connect() as connection:
            taken = connection.execute('SELECT 1 FROM users LIMIT 1').fetchone()

            if taken is not None:
                return None

            connection.execute(
                'INSERT INTO users (id, email, name, password_hash, onboarded_at) '
                'VALUES (%s, %s, %s, %s, now())',
                (user_id, email.strip(), name.strip(), passwords.hash_password(password)),
            )
            log.warning(
                'Seeded the default account %s. Change its password before this instance '
                'is reachable from anywhere but this machine.',
                email,
            )

            return self._row(self._by_id(connection, user_id))

    def authenticate(self, *, email: str, password: str) -> User | None:
        """The account behind this address and password, or ``None``.

        One ``None`` for a wrong password and a missing account both. Telling
        them apart is how a form becomes an oracle for which addresses are
        registered here.

        A successful sign-in is also the only moment the plaintext exists, so it
        is where a hash made under weaker parameters gets upgraded.
        """
        with self._db.connect() as connection:
            row = self._by_email(connection, email)

            if row is None or not passwords.verify(password, str(row['password_hash'] or '')):
                return None

            if passwords.needs_rehash(str(row['password_hash'])):
                connection.execute(
                    'UPDATE users SET password_hash = %s WHERE id = %s',
                    (passwords.hash_password(password), row['id']),
                )

            self._touch(connection, str(row['id']))

            return self._row(row)

    def set_password(self, user_id: str, password: str) -> None:
        """Replace the password and invalidate every token already out there.

        The version bump is the revocation: outstanding JWTs carry the old value
        and stop verifying against the row. It is why a password change is worth
        anything at all in a token session.
        """
        with self._db.connect() as connection:
            connection.execute(
                'UPDATE users SET password_hash = %s, password_version = password_version + 1 '
                'WHERE id = %s',
                (passwords.hash_password(password), user_id),
            )

    # --- External identities --------------------------------------------------

    def from_identity(self, identity: Identity) -> tuple[User, bool]:
        """The account this provider identity belongs to, created or linked.

        Three cases, in the order they are checked:

        1. the (provider, subject) pair is already linked -- that is the account,
           whatever address the provider is reporting today;
        2. no link, but the verified address matches an existing account -- link
           them, so somebody who signed up with a password and then clicked
           "continue with Google" lands in their own account rather than a second
           empty one;
        3. neither -- a new account, with no password.

        Case 2 is only safe because ``SignIn`` has already refused any identity
        the provider did not mark verified.

        Returns the account and **whether this call created it**. The caller
        needs that: a first sign-in through a provider is a sign-up, and it is
        the only moment somebody should be walked through the opening
        questions. Inferring it afterwards from ``needs_onboarding`` cannot
        tell a new account from one that abandoned the form a month ago.
        """
        with self._db.connect() as connection:
            linked = connection.execute(
                'SELECT user_id FROM user_identities WHERE provider = %s AND subject = %s',
                (identity.issuer, identity.subject),
            ).fetchone()

            if linked is not None:
                user_id = str(linked['user_id'])
                # The provider is the authority on the name and address, so a
                # rename there follows through to here.
                connection.execute(
                    'UPDATE users SET email = %s, name = COALESCE(NULLIF(%s, %s), name) '
                    'WHERE id = %s',
                    (identity.email, identity.name, '', user_id),
                )
                self._touch(connection, user_id)

                return self._row(self._by_id(connection, user_id)), False  # type: ignore[return-value]

            existing = self._by_email(connection, identity.email)
            user_id = str(existing['id']) if existing else str(uuid.uuid4())

            if existing is None:
                connection.execute(
                    'INSERT INTO users (id, email, name) VALUES (%s, %s, %s)',
                    (user_id, identity.email, identity.name),
                )
                log.info('Created %s from a %s sign-in', identity.email, identity.issuer)
            else:
                log.info('Linked %s to the existing account for %s', identity.issuer, identity.email)

            connection.execute(
                'INSERT INTO user_identities (provider, subject, user_id, email) '
                'VALUES (%s, %s, %s, %s) '
                'ON CONFLICT (provider, subject) DO UPDATE SET email = EXCLUDED.email',
                (identity.issuer, identity.subject, user_id, identity.email),
            )
            self._touch(connection, user_id)

            return self._row(self._by_id(connection, user_id)), existing is None  # type: ignore[return-value]

    # --- Onboarding -----------------------------------------------------------

    def mark_onboarded(self, user_id: str) -> None:
        """Answered. Recorded even when every question was left blank -- the
        person came through the flow, and asking again would be nagging."""
        with self._db.connect() as connection:
            connection.execute(
                'UPDATE users SET onboarded_at = now(), skipped_at = NULL WHERE id = %s', (user_id,)
            )

    def mark_skipped(self, user_id: str) -> None:
        """Declined for now. Kept apart from ``onboarded_at`` so the product can
        offer to pick it up later without pretending the questions were answered."""
        with self._db.connect() as connection:
            connection.execute(
                'UPDATE users SET skipped_at = now() WHERE id = %s AND onboarded_at IS NULL',
                (user_id,),
            )

    # --- Plumbing -------------------------------------------------------------

    @staticmethod
    def _by_id(connection: Connection[DictRow], user_id: str) -> DictRow | None:
        return connection.execute('SELECT * FROM users WHERE id = %s', (user_id,)).fetchone()

    @staticmethod
    def _by_email(connection: Connection[DictRow], email: str) -> DictRow | None:
        """Folded on both sides. Postgres compares text case-sensitively, and
        without this ``Patrick@x`` and ``patrick@x`` are two accounts."""
        return connection.execute(
            'SELECT * FROM users WHERE lower(email) = lower(%s)', (email,)
        ).fetchone()

    @staticmethod
    def _touch(connection: Connection[DictRow], user_id: str) -> None:
        connection.execute('UPDATE users SET last_seen_at = now() WHERE id = %s', (user_id,))

    @staticmethod
    def _row(row: DictRow | None) -> User | None:
        if row is None:
            return None

        return User(
            id=str(row['id']),
            email=str(row['email']),
            name=str(row['name'] or ''),
            has_password=bool(row['password_hash']),
            password_version=int(row['password_version'] or 1),
            created_at=stamp(row['created_at']),
            onboarded_at=stamp(row['onboarded_at']) if row['onboarded_at'] else '',
            skipped_at=stamp(row['skipped_at']) if row['skipped_at'] else '',
        )
