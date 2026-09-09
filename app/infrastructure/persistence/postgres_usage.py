"""Every model call, as a row.

The one rule this file has: **it never raises into its caller.** A generation
that succeeded and then failed because the bookkeeping could not be written
would be a resume the customer paid for and did not get, lost to an accounting
row. So the write is wrapped, the failure is logged, and the generation carries
on with one row missing from a dashboard.

That is the opposite of how the credit ledger behaves, and deliberately: a
credit that cannot be recorded must stop the generation, because the alternative
is giving the work away. This ledger is what the *vendor* charges us, after the
fact, and there is nothing to protect by refusing.

The trace id is attached when there is one in scope, which is what turns a
number on the billing dashboard into a link to the request that produced it --
"this generation cost 4 cents" and "here is exactly what it did" become the same
click.

Implements ``UsageLedger``.
"""

from __future__ import annotations

import logging

from opentelemetry import trace

from ...domain.models import ModelUsage
from .postgres import Database

log = logging.getLogger(__name__)


def current_trace_id() -> str | None:
    """The active trace, as the 32-character hex Tempo searches by.

    ``None`` when nothing is being traced, which is the normal case in the test
    suite and on a laptop with no collector running.
    """
    span = trace.get_current_span()
    context = span.get_span_context()

    if not context.is_valid or not context.trace_id:
        return None

    return format(context.trace_id, '032x')


class PostgresUsageLedger:
    """Token counts in Postgres, one row per call."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def record(
        self,
        usage: ModelUsage,
        *,
        resume_id: int | None = None,
        owner: str | None = None,
    ) -> None:
        try:
            with self._db.connect() as connection:
                connection.execute(
                    """
                    INSERT INTO model_calls
                        (resume_id, owner, purpose, provider, model,
                         input_tokens, output_tokens, latency_ms, attempt, ok, trace_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        resume_id,
                        owner,
                        usage.purpose,
                        usage.provider,
                        usage.model,
                        usage.input_tokens,
                        usage.output_tokens,
                        usage.latency_ms,
                        usage.attempt,
                        usage.ok,
                        current_trace_id(),
                    ),
                )
        except Exception as failure:  # noqa: BLE001 - see the module docstring
            log.warning(
                'Could not record a %s call to %s: %s', usage.purpose, usage.model, failure
            )


    def disown(self, owner: str) -> int:
        """Clear the owner on an account's calls, keeping the tokens.

        See the port: the personal half of these rows is the owner column, the
        accounting half is everything else, and closing an account should take
        the first without rewriting the second.
        """
        with self._db.connect() as connection:
            rows = connection.execute(
                'UPDATE model_calls SET owner = NULL WHERE owner = %s RETURNING id', (owner,)
            ).fetchall()

        return len(rows)


class NoUsageLedger:
    """Records nothing, for the paths that have no database.

    The evaluation suite and the unit tests build a selector without one, and a
    ``None`` check at every call site would be four of them for a method whose
    whole body is a write.
    """

    def record(
        self,
        usage: ModelUsage,
        *,
        resume_id: int | None = None,
        owner: str | None = None,
    ) -> None:
        return None

    def disown(self, owner: str) -> int:
        return 0
