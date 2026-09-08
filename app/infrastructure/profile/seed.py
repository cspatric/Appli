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
SECTIONS = ('header', 'skills', 'languages', 'experience', 'education', 'certificates', 'projects')


def seed_from_yaml(repository: Any, path: Path) -> bool:
    """Import the file if there is one and the database is empty."""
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

    log.info('Imported the profile from %s', path)

    return True


def _shape(section: str, content: Any) -> Any:
    """Turn a YAML section into what ``replace_section`` expects.

    Only skills need it: the file writes them as a mapping of family to a string
    of technologies, and the editable form is a list, because a list has an order
    somebody can change.
    """
    if section == 'skills' and isinstance(content, dict):
        return [{'label': label, 'technologies': technologies} for label, technologies in content.items()]

    return content
