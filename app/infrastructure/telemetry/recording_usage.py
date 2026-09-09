"""One recorded call, going to both places at once.

A decorator over ``UsageLedger``: it writes the row through to whatever ledger
it wraps, and increments the Prometheus counters on the way past. Two
destinations, one call site, and neither the graph nor the embedder has to know
there are two.

Why a decorator rather than two calls in the graph: the graph would then have to
hold both collaborators and remember to use both, and the day somebody adds a
third model call is the day one of the two gets forgotten. Wrapping makes
"recording a call" a single thing that happens to fan out.

The split of *what* goes where is the point, and it is argued in
``metrics.py``: Prometheus gets the shape of the traffic and no owner label,
Postgres gets the exact rows that a bill is made of.
"""

from __future__ import annotations

from ...domain.models import ModelUsage
from ...domain.ports import UsageLedger
from .metrics import observe_model_call


class RecordingUsageLedger:
    """Writes a call to the ledger and to the metrics. Implements ``UsageLedger``."""

    def __init__(self, ledger: UsageLedger) -> None:
        self._ledger = ledger

    def record(
        self,
        usage: ModelUsage,
        *,
        resume_id: int | None = None,
        owner: str | None = None,
    ) -> None:
        observe_model_call(
            usage.provider,
            usage.model,
            usage.purpose,
            # The vendors report milliseconds and Prometheus histograms are
            # conventionally in seconds. Converting here rather than storing
            # seconds keeps the database column in the unit the API returned.
            usage.latency_ms / 1000.0,
            ok=usage.ok,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            attempt=usage.attempt,
        )

        self._ledger.record(usage, resume_id=resume_id, owner=owner)

    def disown(self, owner: str) -> int:
        """Straight through: there is no metric to correct.

        The Prometheus counters carry no owner label — deliberately, see
        ``metrics.py`` — so an account leaving changes nothing there. Only the
        rows behind it name anybody.
        """
        return self._ledger.disown(owner)
