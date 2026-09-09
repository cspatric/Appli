"""Password-reset tokens, hashed, one shot each.

The whole class is three statements, and each one exists to make a particular
mistake impossible.

**Only hashes are written.** The caller mints a token, emails it and hands this
module the digest. An unspent row is a live way into an account, so a table of
tokens in the clear would turn a database copy into a list of open doors — the
same argument as for the password column beside it.

**Opening a request spends the previous ones.** Somebody who clicks "forgot my
password" three times has three links in their mailbox, and only the newest
should work: the older messages are the ones most likely to be forwarded,
screenshotted, or read by whoever had the mailbox before. So `open` marks the
account's outstanding tokens used before inserting.

**Claiming is one statement.** ``UPDATE ... WHERE used_at IS NULL RETURNING`` —
two requests arriving with the same token both run it and exactly one comes back
with a row. Read-then-write would let both through, which is a reset link that
works twice.

Implements ``PasswordResetStore``.
"""

from __future__ import annotations

import logging

from .postgres import Database

log = logging.getLogger(__name__)


class PostgresPasswordResets:
    def __init__(self, database: Database) -> None:
        self._db = database

    def open(self, *, user_id: str, token_hash: str, ttl_seconds: int) -> None:
        with self._db.connect() as connection:
            connection.execute(
                'UPDATE password_resets SET used_at = now()'
                ' WHERE user_id = %s AND used_at IS NULL',
                (user_id,),
            )
            connection.execute(
                'INSERT INTO password_resets (user_id, token_hash, expires_at)'
                " VALUES (%s, %s, now() + make_interval(secs => %s))",
                (user_id, token_hash, ttl_seconds),
            )

    def claim(self, token_hash: str) -> str | None:
        """Spend a token and answer whose account it was.

        Expiry is checked in the same statement as the spend, so a link that
        went stale between the mailbox and the click is refused rather than
        honoured a second late.
        """
        with self._db.connect() as connection:
            row = connection.execute(
                'UPDATE password_resets SET used_at = now()'
                ' WHERE token_hash = %s AND used_at IS NULL AND expires_at > now()'
                ' RETURNING user_id',
                (token_hash,),
            ).fetchone()

        return str(row['user_id']) if row else None

    def forget(self, user_id: str) -> int:
        with self._db.connect() as connection:
            result = connection.execute(
                'DELETE FROM password_resets WHERE user_id = %s', (user_id,)
            )

        return result.rowcount if result.rowcount and result.rowcount > 0 else 0
