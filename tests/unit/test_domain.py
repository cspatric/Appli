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


class TestTheMatchIsWeighedRatherThanGuessed:
    """What the headline percentage is made of, and what can move it.

    One model call used to answer one number for "how well does this profile
    fit". It read a missing nice-to-have the same way it read a missing core
    skill, so a profile covering the whole stack came back at 3/10 because the
    posting preferred a Computer Science degree, five years instead of one, a
    startup on the CV and time in healthcare. Not one of those is something to
    go and fix this month, and a score driven by them only tells somebody to
    give up.

    The model scores four parts now and the arithmetic here makes the headline.
    Asking a model to weigh nice-to-haves less sometimes works; multiplying by
    0.1 always does.
    """

    @staticmethod
    def _score(skills: int, experience: int, profile: int, edge: int) -> int:
        from app.domain.models import ResumeContent

        return ResumeContent.from_model_output({
            'match_score': 0,
            'match_parts': [
                {'part': 'skills', 'score': skills, 'note': ''},
                {'part': 'experience', 'score': experience, 'note': ''},
                {'part': 'profile', 'score': profile, 'note': ''},
                {'part': 'edge', 'score': edge, 'note': ''},
            ],
        }).match_score

    def test_the_nice_to_haves_barely_move_it(self):
        # The whole complaint, as a number. A candidate with none of the
        # optional extras and one with all of them differ by a point.
        without = self._score(8, 4, 6, 0)
        with_all = self._score(8, 4, 6, 10)

        assert with_all - without <= 1

    def test_while_the_skills_move_it_most(self):
        # Because that is the half somebody can act on between now and Friday.
        from app.domain.models import MATCH_WEIGHTS

        assert MATCH_WEIGHTS['skills'] > MATCH_WEIGHTS['experience']
        assert MATCH_WEIGHTS['experience'] > MATCH_WEIGHTS['profile']
        assert MATCH_WEIGHTS['profile'] > MATCH_WEIGHTS['edge']

        base = self._score(8, 4, 6, 1)
        assert self._score(3, 4, 6, 1) < base

    def test_covering_the_stack_is_not_a_failing_grade(self):
        # The reported case: the stack is covered, the seniority is short, the
        # domain is new and there are no optional extras at all.
        assert self._score(8, 4, 6, 1) >= 5

    def test_the_weights_are_a_whole(self):
        from app.domain.models import MATCH_WEIGHTS

        assert sum(MATCH_WEIGHTS.values()) == pytest.approx(1.0)

    def test_a_part_that_did_not_come_back_does_not_cost_its_weight(self):
        from app.domain.models import ResumeContent

        # Weighed over what arrived. Three tens and a missing fourth is ten,
        # not nine -- an absent part is unknown, not zero.
        content = ResumeContent.from_model_output({
            'match_score': 0,
            'match_parts': [
                {'part': 'skills', 'score': 10, 'note': ''},
                {'part': 'experience', 'score': 10, 'note': ''},
                {'part': 'profile', 'score': 10, 'note': ''},
            ],
        })

        assert content.match_score == 10

    def test_and_an_older_resume_keeps_the_number_it_was_stored_with(self):
        from app.domain.models import ResumeContent

        # Everything generated before this existed has a headline and no parts.
        # Recomputing from nothing would rewrite history as zero.
        assert ResumeContent.from_model_output({'match_score': 7}).match_score == 7

    def test_the_parts_come_back_in_one_order_however_they_arrive(self):
        from app.domain.models import ResumeContent

        # The page draws one ring per part, left to right. Ordered by the model
        # they would swap places between two generations of the same résumé.
        content = ResumeContent.from_model_output({
            'match_score': 0,
            'match_parts': [
                {'part': 'edge', 'score': 1, 'note': ''},
                {'part': 'profile', 'score': 2, 'note': ''},
                {'part': 'skills', 'score': 3, 'note': ''},
                {'part': 'experience', 'score': 4, 'note': ''},
            ],
        })

        assert [one['part'] for one in content.match_parts] == [
            'skills', 'experience', 'profile', 'edge',
        ]


class TestAGapSaysWhetherItCanBeLearned:
    """Which gaps a roadmap can honestly offer a step for.

    The list feeds "add to roadmap", and it was filling with things no roadmap
    reaches: a Computer Science degree when the profile has Software
    Engineering, "startup experience", "healthcare domain", five years instead
    of one. Offering somebody a study plan for a decade in an industry is the
    product telling them to come back later.

    So each gap says what kind of thing it is, and the page can lead with the
    half somebody could start on tonight.
    """

    def test_each_one_is_labelled(self):
        from app.domain.models import ResumeContent

        content = ResumeContent.from_model_output({'gaps': [
            {'skill': 'Terraform', 'why': 'x', 'kind': 'skill'},
            {'skill': 'AWS Solutions Architect', 'why': 'y', 'kind': 'credential'},
            {'skill': 'Healthcare domain', 'why': 'z', 'kind': 'exposure'},
        ]})

        assert [one['kind'] for one in content.gaps] == ['skill', 'credential', 'exposure']

    def test_an_unlabelled_one_is_treated_as_learnable(self):
        from app.domain.models import ResumeContent

        # The forgiving direction on purpose. A skill drawn as a credential is
        # a thing somebody could have done and was told not to bother with; a
        # credential drawn as a skill is a roadmap step that reads oddly.
        content = ResumeContent.from_model_output({'gaps': [{'skill': 'Kubernetes'}]})

        assert content.gaps[0]['kind'] == 'skill'

    def test_and_so_is_a_word_the_model_invented(self):
        from app.domain.models import ResumeContent

        content = ResumeContent.from_model_output({
            'gaps': [{'skill': 'Terraform', 'kind': 'somewhat-hard'}],
        })

        assert content.gaps[0]['kind'] == 'skill'

    def test_a_plain_string_still_becomes_a_gap(self):
        from app.domain.models import ResumeContent

        # A model that answers with strings rather than objects loses the
        # reason, not the gap.
        content = ResumeContent.from_model_output({'gaps': ['GraphQL']})

        assert content.gaps == [{'skill': 'GraphQL', 'why': '', 'kind': 'skill'}]
