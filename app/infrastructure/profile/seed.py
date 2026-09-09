"""Bringing the YAML profile into the database, once.

The file was the source of truth until the profile became editable, and there is
a real profile in it. This imports it the first time the database is empty and
then never again: the database is authoritative from that moment, and re-running
the import would quietly discard whatever was edited since.

The file stays in the repository. It is a seed and a backup, not a live document,
and the README says so.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

#: Where each YAML section goes. `courses` did not exist in the file; a profile
#: imported from YAML simply starts with none.
SECTIONS = (
    'header', 'skills', 'languages', 'experience', 'education', 'certificates', 'projects',
    'roadmap',
)


def seed_from_yaml(repository: Any, path: Path) -> bool:
    """Import the file if there is one and this account's profile is empty.

    The repository handed in is bound to an account — the container binds it to
    the local one, the id every row written before accounts existed is filed
    under. That is deliberate in both directions: this file is one person's real
    profile, so seeding it into every account that signs up would hand each of
    them somebody else's name and jobs, and seeding it into nobody would leave
    the person who has been using this looking at an empty page.
    """
    if not path.is_file() or not repository.is_empty():
        return False

    document = yaml.safe_load(path.read_text(encoding='utf-8')) or {}

    if not isinstance(document, dict):
        log.warning('The seed profile at %s is not a mapping; skipping it', path)

        return False

    for section in SECTIONS:
        if section not in document:
            continue

        repository.replace_section(section, _shape(section, document[section]))

    if 'roadmap' not in document:
        repository.replace_section('roadmap', _roadmap_from_skills(document.get('skills')))

    log.info('Imported the profile from %s', path)

    return True


def _roadmap_from_skills(skills: Any) -> list[dict[str, Any]]:
    """A first roadmap, out of what the profile already claims.

    A file written before the roadmap existed still describes somebody who has
    learned things, and a page that opens empty invites the reader to conclude
    it is broken. So every technology already in the profile becomes a step that
    is already learned, in the order the families are written, and what comes
    next is added by hand — which is the only part a plan can really state.
    """
    if not isinstance(skills, dict):
        return []

    return [
        {'skill': technology, 'learned': True, 'note': str(family)}
        for family, technologies in skills.items()
        for technology in (str(item).strip() for item in str(technologies).split(','))
        if technology
    ]


def _shape(section: str, content: Any) -> Any:
    """Turn a YAML section into what ``replace_section`` expects.

    Only skills need it: the file writes them as a mapping of family to a string
    of technologies, and the editable form is a list, because a list has an order
    somebody can change.
    """
    if section == 'skills' and isinstance(content, dict):
        return [{'label': label, 'technologies': technologies} for label, technologies in content.items()]

    return content
