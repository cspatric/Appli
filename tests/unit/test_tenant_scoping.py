"""Every seam where a profile is read, and whether it was bound to an account.

These tables had no owner at all once. One profile per deployment was true when
there was one person; the moment accounts existed it meant a new account opening
the page saw the previous account's name, jobs and roadmap — and saving over
them.

The database side of the fix is tested against a real database in
``tests/integration/test_tenant_isolation.py``. What is tested here is the
plumbing above it: every place that holds a ``ProfileReader`` and reads it must
bind it to somebody first, and a reader that is never bound is exactly how the
leak comes back. The spy below refuses to answer unbound, which turns "somebody
forgot" from a data leak into a failing test.
"""

from __future__ import annotations

import pytest

from app.application.retrieval import Retrieval
from app.domain.fidelity import ProfileFidelityChecker
from app.domain.models import ProfileMaterial, ResumeContent


class Unbound(Exception):
    """Raised when something read a profile without saying whose it is."""


class SpyProfile:
    """A profile that has to be bound before it will answer.

    ``for_owner`` is the whole contract: the object handed to the renderer, the
    checker and the graph is unbound, and reading it directly is the bug this
    class exists to catch.
    """

    def __init__(self, owner: str | None = None, *, bound: bool = False) -> None:
        self.owner = owner
        self.bound = bound
        self.asked: list[str | None] = []

    def for_owner(self, owner: str | None) -> SpyProfile:
        self.asked.append(owner)
        found = SpyProfile(owner, bound=True)
        found.asked = self.asked

        return found

    def _check(self) -> None:
        if not self.bound:
            raise Unbound('a profile was read without an owner')

    def header(self, language: str = 'en') -> dict[str, str]:
        self._check()

        return {'name': f'{self.owner} person', 'title': 'Engineer', 'website': 'example.dev'}

    def skills(self) -> dict[str, str]:
        self._check()

        return {f'{self.owner} family': 'Python'}

    def spoken_languages(self, language: str) -> list[str]:
        self._check()

        return [f'{self.owner}: native']

    def roadmap(self) -> list[dict[str, object]]:
        self._check()

        return []

    def material(self, language: str) -> ProfileMaterial:
        self._check()

        return ProfileMaterial(
            experience=[{
                'title': 'Engineer', 'organization': f'{self.owner} Ltd',
                'period': 'Mar 2025', 'description': 'Built it.', 'tags': [],
            }],
            education=[], courses=[], certificates=[], projects=[],
        )

    def raw(self) -> dict[str, object]:
        self._check()

        return {'experience': [], 'education': [], 'certificates': [], 'projects': [],
                'header': {}, 'skills': {}}


class TestTheRenderer:
    """The header on a resume is somebody's name, address and phone number."""

    def test_it_binds_the_profile_to_the_owner_it_was_given(self, settings):
        from app.config import ROOT
        from app.infrastructure.latex.renderer import LatexRenderer

        profile = SpyProfile()
        renderer = LatexRenderer(settings, profile, ROOT / 'resources' / 'templates')

        output = renderer.render(ResumeContent(summary='s'), 'en', 'classic', 'someone')

        assert profile.asked == ['someone']
        assert 'someone person' in output

    def test_and_two_owners_get_two_headers(self, settings):
        from app.config import ROOT
        from app.infrastructure.latex.renderer import LatexRenderer

        renderer = LatexRenderer(settings, SpyProfile(), ROOT / 'resources' / 'templates')

        first = renderer.render(ResumeContent(summary='s'), 'en', 'classic', 'first')
        second = renderer.render(ResumeContent(summary='s'), 'en', 'classic', 'second')

        assert 'first person' in first
        assert 'first person' not in second


class TestTheFidelityCheck:
    """A profile vouching for a claim has to be the claimant's own profile."""

    def test_it_binds_before_it_compares(self):
        profile = SpyProfile()

        ProfileFidelityChecker(profile).check(ResumeContent(summary='s'), owner='someone')

        assert profile.asked == ['someone']

    def test_an_unbound_read_is_an_error_rather_than_somebody_elses_records(self):
        # The spy refuses; the real repository would have answered with whatever
        # the first account happened to have written.
        with pytest.raises(Unbound):
            SpyProfile().material('en')


class TestRetrieval:
    """Vectors are stored per owner, so the material behind them must be too."""

    def test_indexing_binds_the_profile_to_the_owner_it_indexes_under(self):
        # Both available, or `index_profile` returns before it reads anything —
        # and a test that passes because nothing happened is not a test.
        class StubEmbedder:
            def is_available(self) -> bool:
                return True

            @property
            def dimensions(self) -> int:
                return 3

            def embed(self, texts, *, kind='document'):
                from app.domain.models import EmbeddingResult

                return EmbeddingResult(vectors=[[0.0, 0.0, 0.0] for _ in texts], usage=None)

        class StubStore:
            def is_available(self) -> bool:
                return True

            def upsert(self, owner, chunks):
                return len(chunks)

            def search(self, owner, vector, limit):
                return []

            def forget(self, owner, ids):
                return None

        profile = SpyProfile()
        Retrieval(profile=profile, embedder=StubEmbedder(), store=StubStore()).index_profile(
            'someone'
        )

        assert profile.asked == ['someone']


class TestTheExample:
    """Nothing to bind any more, and that is the better answer.

    There were two tests here: that the layout preview bound the profile to the
    account it was rendering for, and that the PDF cache was keyed per account
    so two people asking for the same layout did not get each other's page.

    Both are gone because the preview is. It no longer reads anybody's profile:
    it renders ``SampleProfile`` — a fictional person, the same for everybody —
    which is a stronger guarantee than binding correctly, because there is now
    no path from the picker to a real name at all. One cached file per layout
    and language, and no owner in the key.

    This class is kept as the record of why the coverage left, so that the next
    person to notice the gap finds the reason instead of re-adding a test for a
    seam that no longer exists. What replaces it is below: an assertion that the
    seam cannot come back by accident.
    """

    def test_the_sample_profile_is_not_read_from_the_database(self):
        # The check that replaces the two above. `SampleProfile` is a constant,
        # so a preview cannot reach a `ProfileReader` even by accident.
        import inspect

        from app.application import example_resume

        source = inspect.getsource(example_resume)

        assert 'ProfileReader' not in source, (
            'the layout preview reads a fictional sample; a profile reader here '
            'would put somebody real back into a page shown to everybody'
        )
