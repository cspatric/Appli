"""Entities, settings and the profile reader."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.config import Settings
from app.domain.models import Identity, Resume, ResumeContent, ResumeStatus
from app.infrastructure.profile.yaml_profile import YamlProfile, localise
from app.infrastructure.rate_limit import InMemoryRateLimiter


def make_resume(**overrides) -> Resume:
    now = datetime.now(UTC).isoformat()
    base = {
        # `public_id` is what a URL carries; the row's own number stays internal.
        'id': 1, 'public_id': '', 'owner': None, 'title': 'T', 'language': 'en',
        'status': ResumeStatus.RUNNING,
        'job_posting': 'x' * 60, 'notes': None, 'content': ResumeContent(), 'latex': '',
        'token': None, 'error': None, 'created_at': now, 'updated_at': now,
    }
    base.update(overrides)

    return Resume(**base)


class TestIdentity:
    def test_the_owner_key_is_issuer_and_subject(self):
        # Not the email: an address can change hands, a subject cannot.
        identity = Identity(issuer='https://accounts.google.com', subject='42',
                            email='a@b.com', email_verified=True, name='A')

        assert identity.owner_key == 'https://accounts.google.com#42'

    def test_the_session_payload_carries_no_tokens(self):
        identity = Identity(issuer='iss', subject='42', email='a@b.com', email_verified=True, name='A')

        assert set(identity.as_session()) == {'owner', 'email', 'name', 'issuer'}


class TestResume:
    def test_a_fresh_running_resume_is_not_orphaned(self):
        assert make_resume().is_orphaned(660) is False

    def test_one_last_seen_long_ago_is(self):
        stale = (datetime.now(UTC) - timedelta(seconds=700)).isoformat()

        assert make_resume(updated_at=stale).is_orphaned(660) is True

    def test_a_finished_resume_is_never_orphaned(self):
        stale = (datetime.now(UTC) - timedelta(days=30)).isoformat()

        assert make_resume(status=ResumeStatus.READY, updated_at=stale).is_orphaned(660) is False

    def test_a_corrupt_timestamp_does_not_raise(self):
        assert make_resume(updated_at='not-a-date').is_orphaned(660) is False


class TestResumeContent:
    def test_unknown_keys_from_a_model_are_ignored(self):
        content = ResumeContent.from_model_output({'title': 'T', 'summary': 'S', 'surprise': '?'})

        assert content.title == 'T'
        assert not hasattr(content, 'surprise')

    def test_findings_and_provider_survive_storage(self):
        original = ResumeContent(summary='S', provider='claude')
        original.findings = []

        assert ResumeContent.from_dict(original.as_dict()).provider == 'claude'


class TestProfile:
    def test_a_translation_is_picked_by_language(self, profile_path):
        profile = YamlProfile(profile_path)

        assert profile.material('pt').experience[0]['title'] == 'Engenheiro Back-End'
        assert profile.material('en').experience[0]['title'] == 'Back-End Engineer'

    def test_a_missing_translation_falls_back_rather_than_leaving_a_hole(self):
        # A field in the wrong language beats a blank line in the PDF.
        assert localise({'en': 'English only'}, 'es') == 'English only'

    def test_a_plain_string_serves_every_language(self, profile_path):
        assert YamlProfile(profile_path).material('es').certificates[0]['title'] == 'Meta Back-End Developer'

    def test_the_file_is_reread_when_it_changes(self, tmp_path):
        path = tmp_path / 'profile.yaml'
        path.write_text('header: {name: First}\n', encoding='utf-8')
        profile = YamlProfile(path)
        assert profile.header()['name'] == 'First'

        import time
        time.sleep(0.01)
        path.write_text('header: {name: Second}\n', encoding='utf-8')

        assert profile.header()['name'] == 'Second'

    def test_a_missing_profile_says_so(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            YamlProfile(tmp_path / 'nope.yaml').raw()


class TestRateLimiter:
    def test_it_allows_up_to_the_ceiling(self):
        limiter = InMemoryRateLimiter()

        allowed = [limiter.hit('ip', 3, 60).allowed for _ in range(4)]

        assert allowed == [True, True, True, False]

    def test_callers_are_counted_separately(self):
        limiter = InMemoryRateLimiter()

        assert limiter.hit('a', 1, 60).allowed
        assert limiter.hit('b', 1, 60).allowed

    def test_and_so_is_each_thing_they_are_doing(self):
        # The key carries the endpoint, so being throttled on sign-in is not
        # also being throttled on reading a résumé.
        limiter = InMemoryRateLimiter()

        assert limiter.hit('ip:login:1.2.3.4', 1, 60).allowed
        assert limiter.hit('ip:generate:1.2.3.4', 1, 60).allowed

    def test_zero_means_no_ceiling(self):
        limiter = InMemoryRateLimiter()

        assert all(limiter.hit('ip', 0, 60).allowed for _ in range(50))

    def test_it_says_how_much_room_is_left(self):
        # Published on every answer, so a caller can slow down before it is
        # stopped rather than after.
        limiter = InMemoryRateLimiter()

        assert limiter.hit('ip', 3, 60).remaining == 2
        assert limiter.hit('ip', 3, 60).remaining == 1

    def test_and_how_long_to_wait_once_it_is_not(self):
        # A 429 with no `Retry-After` tells a client to guess, and a client that
        # guesses retries immediately.
        limiter = InMemoryRateLimiter()
        limiter.hit('ip', 1, 60)

        refused = limiter.hit('ip', 1, 60)

        assert refused.allowed is False
        assert 1 <= refused.retry_after <= 60

    def test_a_new_window_is_a_clean_slate(self, monkeypatch):
        import app.infrastructure.rate_limit as module

        now = 1_000_000.0
        monkeypatch.setattr(module.time, 'time', lambda: now)
        limiter = InMemoryRateLimiter()
        limiter.hit('ip', 1, 60)

        assert limiter.hit('ip', 1, 60).allowed is False

        now += 61
        assert limiter.hit('ip', 1, 60).allowed is True

    def test_it_does_not_grow_without_end(self):
        # The key is chosen by the caller, so an unbounded dictionary is a way
        # to run this process out of memory by rotating source addresses.
        import app.infrastructure.rate_limit as module

        limiter = InMemoryRateLimiter()

        for index in range(module.MAX_TRACKED_KEYS + 500):
            limiter.hit(f'ip:{index}', 5, 60)

        assert len(limiter._counts) <= module.MAX_TRACKED_KEYS


class TestSettings:
    def test_sign_in_is_off_until_a_provider_has_both_halves(self, monkeypatch):
        monkeypatch.setenv('OIDC_GOOGLE_CLIENT_ID', 'id-only')
        monkeypatch.delenv('OIDC_GOOGLE_CLIENT_SECRET', raising=False)

        assert Settings(oidc_provider_names=('google',)).authentication_enabled is False

    def test_it_comes_on_with_both(self, monkeypatch):
        monkeypatch.setenv('OIDC_GOOGLE_CLIENT_ID', 'id')
        monkeypatch.setenv('OIDC_GOOGLE_CLIENT_SECRET', 'secret')

        assert Settings(oidc_provider_names=('google',)).authentication_enabled is True

    def test_google_knows_its_own_issuer(self):
        assert Settings(oidc_provider_names=('google',)).oidc_clients()['google']['issuer'] == (
            'https://accounts.google.com'
        )

    def test_the_callback_url_is_derived_from_the_public_origin(self):
        clients = Settings(oidc_provider_names=('google',),
                           oidc_redirect_base='https://resume.example.com').oidc_clients()

        assert clients['google']['redirect_uri'] == 'https://resume.example.com/auth/callback/google'

    def test_an_unknown_name_in_the_chain_is_ignored_not_fatal(self, monkeypatch):
        monkeypatch.setenv('LLM_CHAIN', 'claude,typo,gemini')

        assert Settings().chain == ('claude', 'typo', 'gemini')
