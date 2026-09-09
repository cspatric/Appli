"""The installer's two decisions, which are the two that can lose credentials.

The rest of the command is ``AppmaxClient`` calls in a fixed order, tested where
they live. What is tested here is what happens around them: refusing to start
without the App UUID, and never overwriting a merchant pair that is already
there. Appmax returns those credentials exactly once, so a write that clobbers
them is not recoverable by running the command again.
"""

from __future__ import annotations

from pathlib import Path

from app.config import Settings
from entrypoints.appmax_install import missing, store

FILLED = 'APPMAX_CLIENT_ID=live-id\nAPPMAX_CLIENT_SECRET=live-secret\n'
EMPTY = 'OTHER=1\nAPPMAX_CLIENT_ID=\nAPPMAX_CLIENT_SECRET=\nLAST=2\n'


def settings(**overrides: str) -> Settings:
    base = {
        'appmax_app_id': 'f9e8d7c6-b5a4-3210-fedc-ba0987654321',
        'appmax_app_client_id': 'app-id',
        'appmax_app_client_secret': 'app-secret',
        'appmax_external_key': 'appli',
    }
    base.update(overrides)

    return Settings(**base)  # type: ignore[arg-type]


class TestWhatItRefusesToStartWithout:
    def test_a_complete_app_pair_is_enough(self) -> None:
        assert missing(settings()) == []

    def test_the_app_uuid_is_named_when_it_is_absent(self) -> None:
        """The commonest way to arrive here: credentials pasted, UUID not."""
        assert missing(settings(appmax_app_id='')) == ['APPMAX_APP_ID']

    def test_every_gap_is_listed_at_once(self) -> None:
        """One run, one list. Reporting them one at a time is four runs."""
        absent = missing(settings(appmax_app_id='', appmax_app_client_secret=''))

        assert absent == ['APPMAX_APP_ID', 'APPMAX_APP_CLIENT_SECRET']


class TestWritingTheCredentials:
    def test_it_fills_the_empty_keys_and_leaves_the_rest(self, tmp_path: Path) -> None:
        env = tmp_path / '.env'
        env.write_text(EMPTY, encoding='utf-8')

        assert store(('new-id', 'new-secret'), env) is True

        written = env.read_text(encoding='utf-8')

        assert 'APPMAX_CLIENT_ID=new-id' in written
        assert 'APPMAX_CLIENT_SECRET=new-secret' in written
        assert written.startswith('OTHER=1')
        assert 'LAST=2' in written

    def test_it_refuses_to_overwrite_a_pair_that_is_already_there(self, tmp_path: Path) -> None:
        """Appmax issues these once. Replacing a working installation with a new
        one, silently, loses the old credentials for good."""
        env = tmp_path / '.env'
        env.write_text(FILLED, encoding='utf-8')

        assert store(('new-id', 'new-secret'), env) is False
        assert env.read_text(encoding='utf-8') == FILLED

    def test_a_file_with_only_one_of_the_two_keys_is_left_alone(self, tmp_path: Path) -> None:
        """Half-written is worse than not written: the application would start
        with an id and no secret and report the credentials as configured."""
        env = tmp_path / '.env'
        env.write_text('APPMAX_CLIENT_ID=\n', encoding='utf-8')

        assert store(('new-id', 'new-secret'), env) is False
        assert env.read_text(encoding='utf-8') == 'APPMAX_CLIENT_ID=\n'
