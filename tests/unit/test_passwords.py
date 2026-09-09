"""Setting, changing and recovering a password, with nothing real behind it.

The database side runs against a real Postgres in
``tests/integration/test_password_flow.py``. What is tested here is the
decisions: which operation is allowed against which account, what a bad token
does, and — the one that matters most — that an address with no account here
produces the same silence as one that has an account, because told apart this
endpoint is a way to find out who has signed up.
"""

from __future__ import annotations

import hashlib

import pytest

from app.application.passwords import Passwords
from app.config import Settings
from app.domain.errors import AccessDenied, AuthenticationFailed, MailNotSent
from app.domain.models import User


def user(**overrides) -> User:
    fields = {
        'id': 'someone', 'email': 'someone@example.com', 'name': 'Someone',
        'has_password': True,
    }
    fields.update(overrides)

    return User(**fields)


class FakeUsers:
    """Just enough of ``PostgresUsers``: one account, and what it knows."""

    def __init__(
        self, account: User | None = None, *, password: str = 'the-real-one'  # noqa: S107
    ) -> None:
        self.account = account
        self.password = password
        self.written: list[tuple[str, str]] = []

    def find(self, user_id: str) -> User | None:
        return self.account if self.account and self.account.id == user_id else None

    def find_by_email(self, email: str) -> User | None:
        return self.account if self.account and self.account.email == email else None

    def authenticate(self, *, email: str, password: str) -> User | None:
        if self.account and email == self.account.email and password == self.password:
            return self.account

        return None

    def set_password(self, user_id: str, password: str) -> None:
        self.written.append((user_id, password))


class FakeResets:
    def __init__(self) -> None:
        self.opened: list[tuple[str, str, int]] = []
        self.live: dict[str, str] = {}
        self.forgotten: list[str] = []

    def open(self, *, user_id: str, token_hash: str, ttl_seconds: int) -> None:
        # Newest wins, which is the real store's behaviour: opening a request
        # spends whatever was outstanding.
        self.live = {token_hash: user_id}
        self.opened.append((user_id, token_hash, ttl_seconds))

    def claim(self, token_hash: str) -> str | None:
        return self.live.pop(token_hash, None)

    def forget(self, user_id: str) -> int:
        self.forgotten.append(user_id)

        return 0


class FakeMailer:
    def __init__(self, *, available: bool = True, accepts: bool = True) -> None:
        self.available = available
        # A provider can be configured and still refuse: an unverified sending
        # domain is the usual reason, and it is the failure this feature has in
        # the field.
        self.accepts = accepts
        self.sent: list[dict[str, str]] = []

    def is_available(self) -> bool:
        return self.available

    def send(self, *, to: str, subject: str, html: str, text: str) -> bool:
        self.sent.append({'to': to, 'subject': subject, 'html': html, 'text': text})

        return self.accepts


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        database_url='postgresql://unused/unused',
        output=tmp_path,
        public_url='https://example.test',
        password_reset_ttl=1800,
    )


def build(users: FakeUsers, mailer: FakeMailer, settings: Settings):
    resets = FakeResets()

    return Passwords(users, resets, mailer, settings), resets  # type: ignore[arg-type]


class TestChangingIt:
    def test_the_current_password_has_to_check_out(self, settings):
        # The session says who is asking; it does not say that whoever holds it
        # is the owner. A borrowed laptop must not be a way to take an account.
        users = FakeUsers(user())
        passwords, _ = build(users, FakeMailer(), settings)

        with pytest.raises(AuthenticationFailed):
            passwords.change(users.account, current='guessing', replacement='a-new-long-one')

        assert users.written == []

    def test_and_then_the_new_one_is_written(self, settings):
        users = FakeUsers(user())
        passwords, resets = build(users, FakeMailer(), settings)

        passwords.change(users.account, current='the-real-one', replacement='a-new-long-one')

        assert users.written == [('someone', 'a-new-long-one')]
        # Any link still in a mailbox is spent: the password just changed, and
        # an old reset link is a way around the change.
        assert resets.forgotten == ['someone']

    def test_a_short_password_is_refused_before_the_old_one_is_checked(self, settings):
        users = FakeUsers(user())
        passwords, _ = build(users, FakeMailer(), settings)

        with pytest.raises(AccessDenied):
            passwords.change(users.account, current='the-real-one', replacement='short')


class TestSettingTheFirstOne:
    def test_a_provider_account_needs_no_current_password(self, settings):
        # There is none to prove, and asking Google for one would be asking for
        # a secret this server must never see.
        users = FakeUsers(user(has_password=False))
        passwords, _ = build(users, FakeMailer(), settings)

        passwords.define(users.account, replacement='a-first-long-one')

        assert users.written == [('someone', 'a-first-long-one')]

    def test_but_an_account_that_has_one_cannot_use_this_door(self, settings):
        # Otherwise the current-password check on `change` is decorative: skip
        # it by calling the path that does not ask.
        users = FakeUsers(user(has_password=True))
        passwords, _ = build(users, FakeMailer(), settings)

        with pytest.raises(AccessDenied):
            passwords.define(users.account, replacement='a-first-long-one')

        assert users.written == []


class TestForgetting:
    def test_an_address_with_an_account_gets_a_link(self, settings):
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, resets = build(users, mailer, settings)

        passwords.forget(email='someone@example.com')

        assert len(mailer.sent) == 1
        assert resets.opened[0][2] == 1800

    def test_the_link_carries_the_token_and_the_table_only_its_hash(self, settings):
        # The row is a live way into an account until it is spent, so a database
        # copy must not be a list of open doors.
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, resets = build(users, mailer, settings)

        passwords.forget(email='someone@example.com')

        _, stored_hash, _ = resets.opened[0]
        token = mailer.sent[0]['text'].split('token=')[1].split()[0]

        assert stored_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in stored_hash
        assert 'https://example.test/reset-password#token=' in mailer.sent[0]['html']

    def test_an_address_with_no_account_is_the_same_silence(self, settings):
        # Told apart, this is an endpoint that answers "who has signed up here".
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, resets = build(users, mailer, settings)

        passwords.forget(email='nobody@example.com')

        assert mailer.sent == []
        assert resets.opened == []

    def test_a_provider_that_refuses_the_message_is_reported(self, settings):
        # The alternative was the worst outcome available: "the link is on its
        # way" in front of somebody, and no message, ever. It weakens the
        # hiding of who has an account, and the trade is argued in
        # ``MailNotSent``.
        users = FakeUsers(user())
        passwords, resets = build(users, FakeMailer(accepts=False), settings)

        with pytest.raises(MailNotSent):
            passwords.forget(email='someone@example.com')

        # The token was still minted, and that is fine: it expires on its own,
        # the next request spends it, and a link nobody received is not a door.
        assert len(resets.opened) == 1

    def test_but_an_unknown_address_still_says_nothing_when_the_provider_is_broken(self, settings):
        # Otherwise the 502 becomes the enumeration oracle the 202 avoids: an
        # unknown address would answer 202 while a known one answered 502.
        passwords, _ = build(FakeUsers(user()), FakeMailer(accepts=False), settings)

        passwords.forget(email='nobody@example.com')

    def test_a_server_that_cannot_send_says_so_instead(self, settings):
        # The one real failure. Silence here would be an inbox somebody checks
        # for an hour before finding out no message was ever possible.
        passwords, _ = build(FakeUsers(user()), FakeMailer(available=False), settings)

        with pytest.raises(AccessDenied):
            passwords.forget(email='someone@example.com')

    def test_the_address_is_folded_before_it_is_looked_up(self, settings):
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, _ = build(users, mailer, settings)

        passwords.forget(email='  SomeOne@Example.com ')

        assert len(mailer.sent) == 1

    def test_the_message_is_written_in_the_language_that_was_asked_for(self, settings):
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, _ = build(users, mailer, settings)

        passwords.forget(email='someone@example.com', language='es')

        assert 'contraseña' in mailer.sent[0]['subject']


class TestResetting:
    def test_a_token_from_the_link_writes_the_password(self, settings):
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, _ = build(users, mailer, settings)
        passwords.forget(email='someone@example.com')
        token = mailer.sent[0]['text'].split('token=')[1].split()[0]

        found = passwords.reset(token=token, replacement='recovered-long-one')

        assert found.id == 'someone'
        assert users.written == [('someone', 'recovered-long-one')]

    def test_the_same_token_twice_is_refused(self, settings):
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, _ = build(users, mailer, settings)
        passwords.forget(email='someone@example.com')
        token = mailer.sent[0]['text'].split('token=')[1].split()[0]
        passwords.reset(token=token, replacement='recovered-long-one')

        with pytest.raises(AuthenticationFailed):
            passwords.reset(token=token, replacement='again-a-long-one')

    def test_a_token_nobody_minted_is_refused(self, settings):
        passwords, _ = build(FakeUsers(user()), FakeMailer(), settings)

        with pytest.raises(AuthenticationFailed):
            passwords.reset(token='not-a-real-token-at-all', replacement='a-long-one-here')

    def test_and_a_short_password_never_spends_the_token(self, settings):
        # Otherwise a fat-fingered new password burns the only link somebody has
        # and sends them back to the mailbox for another.
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, resets = build(users, mailer, settings)
        passwords.forget(email='someone@example.com')
        token = mailer.sent[0]['text'].split('token=')[1].split()[0]

        with pytest.raises(AccessDenied):
            passwords.reset(token=token, replacement='short')

        assert passwords.reset(token=token, replacement='a-proper-long-one').id == 'someone'


class TestWhatTheMessageSays:
    def test_both_halves_are_there_and_say_the_same_thing(self, settings):
        # A client showing only the plain half would otherwise show an empty
        # message, and a missing text part is a spam signal.
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, _ = build(users, mailer, settings)

        passwords.forget(email='someone@example.com')
        message = mailer.sent[0]

        assert message['html'].strip().startswith('<table')
        assert '<table' not in message['text']
        assert 'reset-password#token=' in message['text']

    def test_the_link_is_written_out_as_text_beside_the_button(self, settings):
        # A button is what somebody clicks; the URL underneath is what they can
        # copy when the button does not survive their mail client.
        users = FakeUsers(user())
        mailer = FakeMailer()
        passwords, _ = build(users, mailer, settings)

        passwords.forget(email='someone@example.com')
        html = mailer.sent[0]['html']

        assert html.count('reset-password#token=') == 2, 'once as href, once as readable text'
