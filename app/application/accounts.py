"""Accounts: signing up, signing in, and turning either into a session.

This is the policy layer over ``PostgresUsers`` and ``Tokens``. What lives here
is everything the product decides and nothing about SQL or JWT:

- how short a password may be;
- whether an allow list applies (it applies to every door, not just Google --
  an allow list that only guards one entrance is a decoration);
- that a wrong password and an unknown address are the same answer;
- that a new account gets the welcome credits, once, whichever door it came in
  through.

The one asymmetry worth naming: a password sign-in is refused with
``AuthenticationFailed`` and a taken address or a blocked one with
``AccessDenied``. That maps to 401 versus 403 at the boundary, which is the
difference between "these details are wrong" and "these details are fine and you
still may not".
"""

from __future__ import annotations

import logging

from ..domain.errors import AccessDenied, AuthenticationFailed
from ..domain.models import Identity, User
from ..domain.ports import ReferralStore
from ..infrastructure.auth.tokens import TokenClaims, Tokens
from ..infrastructure.persistence.postgres_users import PostgresUsers
from .avatars import Avatars
from .billing import Billing

log = logging.getLogger(__name__)

#: Eight characters. Long enough to keep the obvious out, short enough not to
#: push people towards writing it on a sticky note. The real protection is the
#: cost of the hash, not the length of the input.
MINIMUM_PASSWORD = 8


class Accounts:
    """Everything about who has an account here."""

    def __init__(
        self,
        users: PostgresUsers,
        tokens: Tokens,
        billing: Billing,
        referrals: ReferralStore | None = None,
        avatars: Avatars | None = None,
        *,
        allowed_emails: tuple[str, ...] = (),
    ) -> None:
        self._users = users
        self._tokens = tokens
        self._billing = billing
        self._referrals = referrals
        self._avatars = avatars
        self._allowed_emails = allowed_emails

    @property
    def token_ttl(self) -> int:
        return self._tokens.ttl_seconds

    # --- The three ways in ----------------------------------------------------

    def register(
        self, *, email: str, name: str, password: str, ref: str = ''
    ) -> tuple[User, str]:
        """Create a password account and open a session for it.

        ``ref`` is the code from the link that brought them here, and this is
        the only moment it is ever read. Attribution at any later point would
        mean the last link somebody clicked before buying wins, which is a thing
        a referrer can arrange.
        """
        address = email.strip().lower()
        self._admit(address)

        if len(password) < MINIMUM_PASSWORD:
            raise AccessDenied(f'A password needs at least {MINIMUM_PASSWORD} characters.')

        user = self._users.register(email=address, name=name, password=password)

        # Whichever door somebody came in through, the first arrival is what the
        # welcome credits are for. The ledger refuses a second grant, so this is
        # safe even if the same account somehow reaches it twice.
        self._billing.welcome(user.id)
        self._attribute(user.id, ref)

        return user, self._session(user)

    def sign_in(self, *, email: str, password: str) -> tuple[User, str]:
        """Check a password and open a session."""
        user = self._users.authenticate(email=email.strip(), password=password)

        if user is None:
            # Deliberately the same message for a wrong password and an address
            # with no account. Told apart, this endpoint becomes a way to
            # enumerate who has signed up here.
            raise AuthenticationFailed('Wrong email or password.')

        self._admit(user.email)

        return user, self._session(user)

    def adopt(self, identity: Identity, ref: str = '') -> tuple[User, str, bool]:
        """Turn a verified provider identity into a local account and a session.

        ``SignIn`` has already refused anything the provider did not mark
        verified, which is what makes linking by address safe -- see
        ``PostgresUsers.from_identity``.

        The third value says whether this was a sign-up. A first sign-in through
        a provider creates the account, and that is the one moment the opening
        questions belong in front of somebody.

        ``ref`` is the code the browser arrived with, and it is read here for the
        same reason it is read in ``register``: this is the moment the account
        comes into existence. Without it, everybody who accepted an invitation
        and then signed up with Google was attributed to nobody -- which is the
        majority of sign-ups on a page that offers the button, and a referrer
        who is never paid for work they did.

        Only on ``created``. A code sitting in the cookie of somebody who
        already has an account is somebody who clicked a friend's link while
        signed up: attribution happens at account creation and never moves, and
        this is the door that would move it.
        """
        user, created = self._users.from_identity(identity)
        self._billing.welcome(user.id)

        if created:
            self._attribute(user.id, ref)

        # The provider's own photograph, on every sign-in rather than only the
        # first: an account that has none yet gets one the next time somebody
        # comes back, and `keep_chosen` means one they uploaded is never
        # touched. It cannot fail a sign-in -- see `Avatars.adopt`.
        if self._avatars is not None and identity.picture:
            self._avatars.adopt(user.id, identity.picture)

        return user, self._session(user), created

    # --- Reading a session back ----------------------------------------------

    def resolve(self, token: str) -> User | None:
        """The account a token belongs to, or ``None``.

        The claims are verified cryptographically and then checked against the
        row, which is the part that matters: a token whose ``pv`` no longer
        matches the account was minted before a password change, and a token for
        an account that has since been deleted resolves to nobody. Without this
        second step a JWT session could not be ended at all.
        """
        claims: TokenClaims | None = self._tokens.read(token)

        if claims is None:
            return None

        user = self._users.find(claims.user_id)

        if user is None or user.password_version != claims.password_version:
            return None

        return user

    def resolve_user(self, user_id: str) -> User | None:
        """Re-read an account. For a route that just changed one and has to
        answer with what the row says now rather than with what it had."""
        return self._users.find(user_id)

    def refresh(self, user: User) -> str:
        """A new token for an account that is already signed in.

        Used after something in the claims changes -- finishing the onboarding,
        say -- so the client does not carry a stale name around for a week.
        """
        return self._session(user)

    # --- Onboarding -----------------------------------------------------------

    def finish_onboarding(self, user: User) -> None:
        self._users.mark_onboarded(user.id)

    def skip_onboarding(self, user: User) -> None:
        self._users.mark_skipped(user.id)

    # --- Plumbing -------------------------------------------------------------

    def _session(self, user: User) -> str:
        return self._tokens.issue(
            user_id=user.id,
            email=user.email,
            name=user.name,
            password_version=user.password_version,
        )

    def _admit(self, address: str) -> None:
        """The allow list, when there is one.

        Empty means anybody -- right for a product sold to strangers, wrong for
        a deployment that is still being wired up, which is why it is
        configuration and not a constant.
        """
        if self._allowed_emails and address.lower() not in self._allowed_emails:
            raise AccessDenied(f'{address} is not on this installation\'s allow list.')

    def _attribute(self, user_id: str, ref: str) -> None:
        """Record who invited this account, if anybody did.

        Never raises into a registration. An unknown code, somebody's own code
        and a store having a bad minute all mean the same thing to the person
        signing up -- nothing -- and none of them is a reason to refuse an
        account that is otherwise fine.
        """
        if self._referrals is None or not ref:
            return

        try:
            self._referrals.attribute(referred_id=user_id, code=ref)
        except Exception:  # noqa: BLE001 - see the docstring
            log.exception('Could not attribute %s to the code they arrived with', user_id)
