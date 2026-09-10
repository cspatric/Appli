"""The same words in another language, by the cheapest model that can manage it.

Translation is its own step, with its own prompt and its own model, and that is
the decision this module exists to make.

**Why not ask for three languages in one prompt.** It was tried. A model asked
to write a reading *and* write it twice more is doing two jobs in one answer, and
it does both slightly worse: the prose drifts between versions, the numbers
occasionally disagree with each other, and the whole thing costs three times the
output tokens on the expensive chain. Worse, when one language comes back short
there is no way to ask again for just that one — the whole answer has to be
bought a second time.

Written as two steps, the good chain writes one document well, and the cheap
chain says it again in the other two. A translation that fails can be retried on
its own, for a fraction of a cent, without touching what was already written.

**Why strings in a row rather than the object again.** A model asked to
reproduce a nested shape while translating it will occasionally rename a key or
drop a field, and a document with a missing section is a worse outcome than a
clumsy sentence. So the payload is flattened to a numbered list, the list comes
back translated, and it is put back where it came from. If the count does not
match, nothing is replaced: the original survives, and the page shows the
language it was written in.

**What is never translated.** Company names, technology names, dates and links
are data, not prose — a period that comes back as "March 2025 – Current" in
Portuguese is a resume that lies about its own formatting. Structural fields are
skipped outright, and the prompt asks for proper nouns to be left alone.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

from ..domain.house_style import plain_tree
from ..domain.ports import UsageLedger
from ..domain.resume_schema import translation_schema
from ..infrastructure.llm.chain import ProviderChain

log = logging.getLogger(__name__)

#: What each code is called, for a prompt that has to name the target.
LANGUAGE_NAMES = {'pt': 'Brazilian Portuguese', 'en': 'English', 'es': 'Spanish'}

#: Keys whose values are data rather than prose. A date, a URL, a company or a
#: technology reads the same in every language, and a model that "translates"
#: one of them has broken a record rather than localised it.
LITERAL_KEYS = frozenset({
    'period', 'date', 'link', 'provider', 'institution', 'organization', 'company',
    'technologies', 'keywords', 'pay_currency', 'pay_period', 'skill', 'label',
})

#: How many strings one call may carry. A whole resume is about sixty; the cap
#: is there so a profile that grows for years cannot quietly turn one cheap call
#: into one enormous one.
MAX_STRINGS = 160

#: Strings shorter than this are left alone: a one-word field is usually a name,
#: a code or a number, and a model asked to translate "IGMA" will invent
#: something.
MIN_LENGTH = 2


class Translator:
    """Turns a payload written in one language into the same payload in another."""

    def __init__(self, chain: ProviderChain, usage: UsageLedger | None = None) -> None:
        self._chain = chain
        self._usage = usage

    @property
    def is_available(self) -> bool:
        """Whether any cheap model is configured to translate with."""
        return self._chain.is_available

    def payload(
        self,
        payload: Any,
        *,
        into: str,
        source: str,
        owner: str | None = None,
    ) -> Any:
        """The same structure, its prose in ``into``.

        Returns the payload unchanged when there is nothing to translate, when
        the languages are the same, or when the model's answer cannot be trusted
        to line up. The caller stores what comes back either way, so a failed
        translation is a missing translation and never a corrupted one.
        """
        if into == source:
            return payload

        # A language this application does not know is refused rather than
        # passed through. The prompt names the target language, and
        # ``LANGUAGE_NAMES.get(into, into)`` used to fall back to whatever
        # string arrived -- so a caller that forwarded a query parameter here
        # would be writing into the prompt. Nothing does that today; this is
        # what keeps that true.
        if into not in LANGUAGE_NAMES or source not in LANGUAGE_NAMES:
            log.warning('Refusing to translate %r into %r: not a language this application knows',
                        source, into)

            return payload

        paths: list[tuple[Any, ...]] = []
        texts: list[str] = []
        _collect(payload, (), paths, texts)

        if not texts:
            return payload

        translated = self.strings(texts, into=into, source=source, owner=owner)

        if translated is None:
            return payload

        # Through the same door as every other model answer. A translation is
        # prose a model wrote, and the one that writes it never saw the prompt
        # that forbids the dash.
        return plain_tree(_rebuild(payload, dict(zip(paths, translated, strict=True)), ()))

    def strings(
        self,
        texts: list[str],
        *,
        into: str,
        source: str,
        owner: str | None = None,
    ) -> list[str] | None:
        """The strings, translated, in the order given. ``None`` when unusable."""
        if len(texts) > MAX_STRINGS:
            log.warning('Refusing to translate %s strings in one call', len(texts))

            return None

        try:
            answer = self._chain.structure(
                self._prompt(texts, into=into, source=source),
                translation_schema(),
                # An answer that came back in the language it went in is not a
                # translation, however well shaped it is. Refusing it here hands
                # the question to the next model instead of storing the original
                # under another language's name -- which is what used to happen,
                # and what made a Portuguese interface show an English reading.
                accept=lambda payload: _translated(payload, texts),
            )
        except Exception as failure:  # noqa: BLE001 - a translation is a nicety
            # Deliberately swallowed. The document exists in the language it was
            # written in; a missing translation is a page in the wrong language,
            # and a raised exception here would be a generation that failed
            # because a nicety did.
            log.warning('Could not translate into %s: %s', into, failure)

            return None

        if answer.usage is not None and self._usage is not None:
            # Its own purpose, so the dashboard can show what saying everything
            # three times actually costs against what the writing costs.
            self._usage.record(
                replace(answer.usage, purpose='translation', attempt=1), owner=owner
            )

        got = [str(item) for item in (answer.payload.get('texts') or [])]

        if len(got) != len(texts):
            # Nothing is replaced rather than some of it: a payload half in one
            # language is worse than a payload wholly in the other.
            log.warning('Translation came back with %s of %s strings', len(got), len(texts))

            return None

        return got

    def _prompt(self, texts: list[str], *, into: str, source: str) -> str:
        numbered = '\n'.join(f'{index + 1}. {text}' for index, text in enumerate(texts))

        return (
            f'Translate the {len(texts)} numbered strings below from '
            f'{LANGUAGE_NAMES[source]} into '
            f'{LANGUAGE_NAMES[into]}.\n\n'
            f'Every string comes back written in {LANGUAGE_NAMES[into]}. This is a '
            'translation, not a review: a sentence thick with product names is still a '
            'sentence, and returning it as it arrived is not an answer.\n\n'
            'Rules:\n'
            f'- Return exactly {len(texts)} strings, in the same order. Never merge, split, '
            'reorder or drop one.\n'
            '- Keep proper nouns as they are -- company names, product names, technologies, '
            'frameworks, certifications and people -- and translate the sentence around '
            'them.\n'
            '- Leave numbers, dates, periods and URLs exactly as they are.\n'
            '- Keep the register: these are lines from a résumé and notes written to the '
            'candidate. Translate them as a professional writing in that language would, '
            'not word for word.\n\n'
            f'STRINGS\n{numbered}'
        )


#: Long enough that coming back byte-identical means the model did not try.
#: Short strings legitimately survive translation -- "Senior", "Python", "2024"
#: -- so they cannot be evidence either way.
ECHO_LENGTH = 24


def _translated(payload: Any, texts: list[str]) -> bool:
    """Whether this answer looks like a translation rather than an echo.

    The cheapest models in the chain will sometimes return the input unchanged,
    especially for a string dense with product names -- it reads to them as a
    thing to leave alone. The shape is perfect and the content is the question.

    The test is deliberately weak: *one* long string that changed is enough.
    Asking for more would fail honest answers, because a sentence can survive
    translation nearly intact, and the cost of a false negative is a language
    the page does not offer.
    """
    got = [str(item) for item in (payload.get('texts') or [])]

    if len(got) != len(texts):
        # Length is checked again by the caller, which knows what to say about
        # it. Here it only means this answer cannot be judged.
        return True

    long_ones = [(before, after) for before, after in zip(got, texts, strict=True)
                 if len(after.strip()) >= ECHO_LENGTH]

    return not long_ones or any(before != after for before, after in long_ones)


def _collect(
    node: Any,
    path: tuple[Any, ...],
    paths: list[tuple[Any, ...]],
    texts: list[str],
) -> None:
    """Every translatable string in the payload, with where it came from."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in LITERAL_KEYS and not isinstance(value, (dict, list)):
                continue

            _collect(value, (*path, key), paths, texts)

        return

    if isinstance(node, list):
        for index, value in enumerate(node):
            _collect(value, (*path, index), paths, texts)

        return

    if isinstance(node, str) and len(node.strip()) >= MIN_LENGTH:
        paths.append(path)
        texts.append(node)


def _rebuild(node: Any, replacements: dict[tuple[Any, ...], str], path: tuple[Any, ...]) -> Any:
    """A copy of the payload with the translated strings in place."""
    if isinstance(node, dict):
        return {key: _rebuild(value, replacements, (*path, key)) for key, value in node.items()}

    if isinstance(node, list):
        return [_rebuild(value, replacements, (*path, index)) for index, value in enumerate(node)]

    return replacements.get(path, node)


__all__ = ['LANGUAGE_NAMES', 'LITERAL_KEYS', 'MAX_STRINGS', 'Translator']
