"""What a cheap model read out of a posting, kept.

One row per reading, never updated. A second look at the same posting is a
second row, because the two answers can differ and the interesting question
later is what the person was actually shown -- not what the model would say now.

Reading back is scoped by owner wherever an owner exists, the same rule the
resume repository follows: an id in a URL is a number somebody can change.

Implements ``InsightStore``.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from psycopg.sql import SQL

from ...domain.models import JobInsight
from .postgres import Database, stamp


class PostgresInsightStore:
    """Postings as they were read, one row at a time."""

    def __init__(self, database: Database) -> None:
        self._db = database

    def record(self, insight: JobInsight) -> JobInsight:
        """Write one reading and return it with the id the database assigned."""
        values = (
            insight.owner,
            insight.link,
            insight.job_posting,
            insight.title,
            insight.company,
            insight.summary,
            insight.seniority,
            insight.arrangement,
            insight.pay_low,
            insight.pay_high,
            insight.pay_currency,
            insight.pay_period,
            insight.pay_is_stated,
            json.dumps(insight.readings),
            insight.provider,
            insight.language,
        )

        with self._db.connect() as connection:
            # Written out rather than assembled from a list of column names:
            # twenty placeholders are ugly either way, and a literal statement
            # is one a reader can check against the schema without running it.
            row = connection.execute(
                """
                INSERT INTO job_insights
                    (owner, link, job_posting, title, company, summary, seniority, arrangement,
                     pay_low, pay_high, pay_currency, pay_period, pay_is_stated,
                     readings, provider, language)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s)
                RETURNING *
                """,
                values,
            ).fetchone()

        return self._to_insight(row or {})

    def find_public(self, public_id: str, *, owner: str | None = None) -> JobInsight | None:
        """One reading by the id a client knows it as.

        The uuid is parsed here: Postgres raises on a malformed literal, and a
        typo in a URL is a 404 rather than a 500.
        """
        try:
            wanted = UUID(str(public_id))
        except (ValueError, AttributeError, TypeError):
            return None

        return self._one('public_id = %s', str(wanted), owner=owner)

    def find(self, insight_id: int, *, owner: str | None = None) -> JobInsight | None:
        """One reading by its internal key, for callers that already hold it."""
        return self._one('id = %s', insight_id, owner=owner)

    def _one(self, where: str, value: Any, *, owner: str | None) -> JobInsight | None:
        """One reading. With an ``owner``, only if it belongs to them."""
        query = SQL('SELECT * FROM job_insights WHERE {}').format(SQL(where))
        parameters: list[Any] = [value]

        if owner is not None:
            query = SQL('{} AND owner = %s').format(query)
            parameters.append(owner)

        with self._db.connect() as connection:
            row = connection.execute(query, parameters).fetchone()

        return self._to_insight(row) if row else None

    def forget(self, owner: str) -> int:
        """Delete an account's readings. They quote its postings and score its profile."""
        with self._db.connect() as connection:
            rows = connection.execute(
                'DELETE FROM job_insights WHERE owner = %s RETURNING id', (owner,)
            ).fetchall()

        return len(rows)

    @staticmethod
    def _to_insight(row: dict[str, Any]) -> JobInsight:
        return JobInsight(
            id=row['id'],
            public_id=str(row.get('public_id') or ''),
            owner=row['owner'],
            link=row['link'],
            job_posting=row['job_posting'],
            title=row['title'],
            company=row['company'],
            summary=row['summary'],
            seniority=row['seniority'],
            arrangement=row['arrangement'],
            readings=row.get('readings') or {},
            # `numeric` comes back as Decimal, which does not survive JSON
            # serialisation. Floats are right for a pay range: nobody is
            # settling an invoice against this number.
            pay_low=float(row['pay_low']),
            pay_high=float(row['pay_high']),
            pay_currency=row['pay_currency'],
            pay_period=row['pay_period'],
            pay_is_stated=bool(row['pay_is_stated']),
            provider=row['provider'],
            language=row.get('language') or 'en',
            created_at=stamp(row['created_at']),
        )
