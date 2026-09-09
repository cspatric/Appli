"""Resend over httpx: one POST, and the reasons it is only one.

Resend's send is `POST https://api.resend.com/emails` with a bearer key and a
JSON body. There is an official SDK; it wraps this call and brings a dependency
along, and `httpx` is already here for the model providers and the payment
gateway. So this is the same shape as `payments/appmax.py`: an adapter that
knows the wire format, and nothing above it that knows email exists at all.

**It never raises into a request that a person is waiting on.** `send` returns a
bool. A reset that could not be mailed is a real failure and the route says so,
but a welcome message that did not go must not turn a successful sign-up into a
500 -- the account exists either way, and the person is already looking at the
application. The caller decides which kind it is by whether it checks.

**Off is a first-class state.** With no key, `is_available()` is False and
`send` returns False without opening a socket. That is what lets a laptop run
the whole application with no email provider: the reset endpoint answers "email
is not configured here", which is the truth, instead of accepting an address and
silently dropping it.

**Both parts, always.** Every message carries `html` and `text`. A text part is
not politeness -- a mail client that shows only the plain half would otherwise
show an empty message, and spam filters read a missing text part as a signal.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ...config import Settings

log = logging.getLogger(__name__)

ENDPOINT = 'https://api.resend.com/emails'


class ResendMailer:
    """Implements ``Mailer``."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def is_available(self) -> bool:
        return self._settings.email_enabled

    def send(self, *, to: str, subject: str, html: str, text: str) -> bool:
        """Hand one message to Resend. True when it accepted it."""
        if not self.is_available():
            log.info('No email provider configured; not sending %r', subject)

            return False

        payload: dict[str, Any] = {
            'from': self._settings.mail_from,
            'to': [to],
            'subject': subject,
            'html': html,
            'text': text,
        }

        if self._settings.mail_reply_to:
            payload['reply_to'] = self._settings.mail_reply_to

        try:
            answer = httpx.post(
                ENDPOINT,
                json=payload,
                headers={'Authorization': f'Bearer {self._settings.resend_api_key}'},
                timeout=self._settings.mail_timeout,
            )
            answer.raise_for_status()
        except httpx.HTTPError as failure:
            # Logged with the subject and never the body: the body of a reset
            # message contains the token, and a log line is a file.
            log.warning('Resend refused %r for %s: %s', subject, _masked(to), failure)

            return False

        log.info('Sent %r to %s', subject, _masked(to))

        return True


def _masked(address: str) -> str:
    """An address a log can carry: the domain, and how long the name was.

    Enough to answer "did my mail go out" from a log file, without the log file
    becoming a list of who uses this.
    """
    name, _, domain = address.partition('@')

    return f'{name[:1]}{"*" * max(len(name) - 1, 0)}@{domain}' if domain else '***'
