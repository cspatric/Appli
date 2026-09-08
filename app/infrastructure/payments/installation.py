"""The one fact an installation leaves behind: its ``external_id``.

Appmax asks for it during the health check, this server invents it, and Appmax
then treats it as the store's identifier -- the checkout script sends it back
later as an ``external-id`` header. So the value cannot be minted per request
and forgotten: a restart would leave the store pointing at an id nothing here
recognises.

A JSON file rather than a table. There is exactly one row, it is written once
per installation, and nothing joins against it; a migration for that would be
ceremony. The previous ids are kept alongside the current one because Appmax
requires a new value on every reinstall, and a support conversation about which
store was which is much shorter with the history at hand.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def record_installation(path: Path, request: dict[str, Any]) -> str:
    """Mint the ``external_id`` for an installation and remember it.

    Returns the UUID to answer the health check with. Whatever Appmax sent is
    stored next to it -- only ``app_id`` is guaranteed to be there, and the rest
    is worth having when an installation has to be explained after the fact.
    """
    external_id = str(uuid.uuid4())
    previous = read_installation(path)

    history = list(previous.get('history') or [])

    if current := previous.get('external_id'):
        history.append({'external_id': current, 'replaced_at': _now()})

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                'external_id': external_id,
                'installed_at': _now(),
                'app_id': request.get('app_id'),
                'external_key': request.get('external_key'),
                'client_key': request.get('client_key'),
                'history': history,
            },
            indent=2,
        ),
        encoding='utf-8',
    )

    log.info('Appmax installation recorded: external_id=%s app_id=%s', external_id, request.get('app_id'))

    return external_id


def read_installation(path: Path) -> dict[str, Any]:
    """What was recorded, or an empty dict before the first installation.

    A corrupt or unreadable file reads as empty on purpose. This is consulted
    while answering Appmax, and refusing to serve because a cache file was
    truncated would turn a bookkeeping problem into a failed installation.
    """
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}

    return payload if isinstance(payload, dict) else {}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')
