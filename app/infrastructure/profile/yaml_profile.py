"""The profile, read from a YAML file.

It lives in a file rather than a database because this content changes from
month to month, not from minute to minute: versioned in the repository it gets
history, review and diffs, none of which a CRUD table gives you for free.

The file is re-read when it changes on disk. Without that, editing one job
entry would mean restarting the server, and editing is the most common
operation here.

Implements the ``ProfileReader`` port.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import yaml

from ...config import LANGUAGES
from ...domain.models import ProfileMaterial

_LOCK = threading.Lock()
_CACHE: dict[Path, tuple[float, dict[str, Any]]] = {}


def _load(path: Path) -> dict[str, Any]:
    """Read the profile, reusing what was read while the file is unchanged."""
    if not path.is_file():
        raise FileNotFoundError(f'Profile not found at {path}.')

    stamp = path.stat().st_mtime

    with _LOCK:
        cached = _CACHE.get(path)

        if cached and cached[0] == stamp:
            return cached[1]

    with path.open(encoding='utf-8') as handle:
        data = yaml.safe_load(handle) or {}

    if not isinstance(data, dict):
        raise ValueError('The profile must be a mapping at the top level.')

    with _LOCK:
        _CACHE[path] = (stamp, data)

    return data


def localise(value: Any, language: str) -> str:
    """Resolve a field that is either a string or a map of languages.

    The fallback order is deliberate: the requested language, then English, then
    whatever exists. An untranslated field should come out in the wrong language,
    never blank -- a hole in the PDF is worse than an English line in the middle
    of Portuguese.
    """
    if value is None:
        return ''

    if isinstance(value, str):
        return value.strip()

    if isinstance(value, dict):
        for key in (language, 'en', *LANGUAGES):
            found = value.get(key)

            if isinstance(found, str) and found.strip():
                return found.strip()

        return ''

    return str(value)


class YamlProfile:
    """A view of the profile file in one language."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    def raw(self) -> dict[str, Any]:
        return _load(self._path)

    def header(self, language: str = 'en') -> dict[str, str]:
        return {key: localise(value, language) for key, value in (self.raw().get('header') or {}).items()}

    def skills(self) -> dict[str, str]:
        """The whole repertoire, by family.

        The model picks and reorders what fits the posting from this; anything
        not on this list it may not add.
        """
        return {str(label): str(items) for label, items in (self.raw().get('skills') or {}).items()}

    def spoken_languages(self, language: str) -> list[str]:
        declared = self.raw().get('languages') or {}

        return [str(line) for line in (declared.get(language) or declared.get('en') or [])]

    def material(self, language: str) -> ProfileMaterial:
        """The material the prompt receives: everything that really exists."""
        raw = self.raw()

        return ProfileMaterial(
            experience=self._entries(raw.get('experience'), language),
            education=self._entries(raw.get('education'), language),
            certificates=self._entries(raw.get('certificates'), language),
            projects=[
                {
                    'title': localise(entry.get('title'), language),
                    'description': localise(entry.get('description'), language),
                    'technologies': list(entry.get('technologies') or []),
                    'date': localise(entry.get('date'), language),
                    'link': localise(entry.get('link'), language),
                }
                for entry in raw.get('projects') or []
                if isinstance(entry, dict)
            ],
        )

    @staticmethod
    def _entries(entries: Any, language: str) -> list[dict[str, Any]]:
        return [
            {
                'title': localise(entry.get('title'), language),
                'organization': localise(entry.get('organization'), language),
                'period': localise(entry.get('period'), language),
                'description': localise(entry.get('description'), language),
                'tags': list(entry.get('tags') or []),
            }
            for entry in entries or []
            if isinstance(entry, dict)
        ]
