"""Setting, changing and recovering a password.

Four operations that all end in one write, and the reason they are four is that
the question "may this person set this password" has four different answers.

**Change.** Somebody signed in who already has a password types the old one and
a new one. The old one is required even though the session already proves who
they are, because a session is a cookie: a borrowed laptop should not be a way
to lock the owner out of their own account.

**Set.** Somebody signed in through a provider and has no password yet. There is
no old one to ask for, and requiring the provider's password here would mean
asking Google for a secret this server must never see. The session is the proof,
and the account gains a second door — which is the point: a provider outage
should not be a lockout, and this is the one place the person can arrange that.

**Forget.** Nobody is signed in. An address goes in and a link goes out, and the
answer is the same whether or not the address has an account here: told apart,
this endpoint is a way to find out who has signed up. The work happens anyway
for a real account, so timing says as little as the body does.

The one thing that *is* told apart is a provider that refused the message —
``MailNotSent``, which the route turns into a 502. It weakens the hiding, and it
is worth it: the alternative is telling somebody a link is on its way when the
send was rejected, and letting them watch an inbox. The docstring on that error
is the argument.

**Reset.** A token from that link, and a new password. Spending the token is one
statement in the store, so a link cannot work twice.

**Every successful write invalidates the other sessions.** Not by a revocation
table — sessions here are stateless JWTs — but by the password version in the
claims: `Tokens` stamps it, `resolve` compares it, and a changed password moves
it. That is the answer to "somebody has my cookie", and it is the reason a
password change is worth offering at all on a deployment where a provider holds
the credential.
"""

from __future__ import annotations

import hashlib
import logging
import secrets

from ..config import Settings
from ..domain.errors import AccessDenied, AuthenticationFailed, MailNotSent
from ..domain.models import User
from ..domain.ports import Mailer, PasswordResetStore
from ..infrastructure.persistence.postgres_users import PostgresUsers
from .accounts import MINIMUM_PASSWORD
from .emails import reset_email

log = logging.getLogger(__name__)

#: 32 bytes of urandom, base64url. Long enough that guessing is not a strategy,
#: short enough to survive a mail client that decides to wrap the line.
TOKEN_BYTES = 32


def _digest(token: str) -> str:
    """What goes in the table. See ``PasswordResetStore``."""
    return hashlib.sha256(token.encode()).hexdigest()


class Passwords:
    """The four ways a password gets written."""

    def __init__(
        self,
        users: PostgresUsers,
        resets: PasswordResetStore,
        mailer: Mailer,
        settings: Settings,
    ) -> None:
        self._users = users
        self._resets = resets
        self._mailer = mailer
        self._settings = settings

    @property
    def can_email(self) -> bool:
        """Whether the recovery half of this works at all on this deployment."""
        return self._mailer.is_available()

    # --- Signed in ------------------------------------------------------------

    def change(self, user: User, *, current: str, replacement: str) -> None:
        """Replace a password, having been given the old one."""
        self._check(replacement)

        if self._users.authenticate(email=user.email, password=current) is None:
            raise AuthenticationFailed('The current password is wrong.')

        self._users.set_password(user.id, replacement)
        self._resets.forget(user.id)
        log.info('An account changed its password')

    def define(self, user: User, *, replacement: str) -> None:
        """Give a provider-only account its first password.

        Refused when there already is one: this path asks for no current
        password, so allowing it against an account that has one would make the
        `change` check above decorative.
        """
        if user.has_password:
            raise AccessDenied('This account already has a password. Use the change-password flow.')

        self._check(replacement)
        self._users.set_password(user.id, replacement)
        log.info('An account set its first password')

    # --- Signed out -----------------------------------------------------------

    def forget(self, *, email: str, language: str = 'pt') -> None:
        """Send a reset link, if there is anywhere to send it.

        Raises only when this deployment cannot send email at all — that is a
        misconfiguration the person in front of the form needs to be told about,
        because no amount of waiting will produce a message. An address with no
        account is *not* an error: see the module docstring.
        """
        if not self._mailer.is_available():
            raise AccessDenied(
                'This server is not configured to send email. '
                'Ask whoever administers the installation.'
            )

        user = self._users.find_by_email(email.strip().lower())

        if user is None:
            log.info('A reset was asked for an address with no account')

            return

        token = secrets.token_urlsafe(TOKEN_BYTES)
        self._resets.open(
            user_id=user.id,
            token_hash=_digest(token),
            ttl_seconds=self._settings.password_reset_ttl,
        )
        subject, html, text = reset_email(
            name=user.name,
            # The one address this server writes, so the only place the front
            # end's spelling has to be kept in step. Two things about its shape
            # are deliberate. The path is English, like every other route there,
            # and the older `/#/redefinir` is still answered for the links
            # already sitting in inboxes. And the token is in the *fragment*
            # rather than the query: routing moved out of the fragment, but a
            # fragment is still the one part of a URL a browser never sends, so
            # the token stays out of this server's access log, out of any proxy
            # in front of it, and out of the `Referer` of whatever the page
            # loads next.
            link=f'{self._settings.public_url}/reset-password#token={token}',
            minutes=max(self._settings.password_reset_ttl // 60, 1),
            language=language,
        )

        # The answer is checked, not discarded. A refusal here is the failure
        # this feature actually has in the field — an unverified sending domain,
        # a provider that only delivers to the account's own address — and
        # discarding it produced the worst possible outcome: "the link is on its
        # way" in front of somebody, and no message, ever. See ``MailNotSent``
        # for why saying so beats the silence that hides existence better.
        if not self._mailer.send(to=user.email, subject=subject, html=html, text=text):
            raise MailNotSent(
                'The email provider refused the message, so the link was not sent. '
                'Try again in a few minutes.'
            )

    def reset(self, *, token: str, replacement: str) -> User:
        """Spend a token and write the new password. Answers whose it was."""
        self._check(replacement)
        user_id = self._resets.claim(_digest(token))

        if user_id is None:
            raise AuthenticationFailed(
                'Este link expirou ou já foi usado. Peça outro.'
            )

        user = self._users.find(user_id)

        if user is None:  # pragma: no cover - the row cascades with the account
            raise AuthenticationFailed('This account no longer exists.')

        self._users.set_password(user.id, replacement)
        log.info('An account recovered its password through a reset link')

        # Read back, not returned as it was. `set_password` bumps the password
        # version, and that value goes into the session token: minting one from
        # the row as it looked a line ago produces a cookie stamped with the
        # version the write just retired — a session the next request refuses,
        # which looks exactly like "the reset did not work".
        refreshed = self._users.find(user.id)

        return refreshed if refreshed is not None else user

    # --- Shared ---------------------------------------------------------------

    @staticmethod
    def _check(password: str) -> None:
        if len(password) < MINIMUM_PASSWORD:
            raise AccessDenied(f'A password needs at least {MINIMUM_PASSWORD} characters.')
