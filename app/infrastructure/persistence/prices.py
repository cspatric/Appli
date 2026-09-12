"""The published rates, seeded once and then left alone.

``ON CONFLICT DO NOTHING``, deliberately. These are defaults, not the truth: the
moment an operator corrects a rate, a boot that overwrote it would undo the
correction silently and every report would go back to being wrong. So the seed
fills gaps and never argues.

The rates below are what the vendors listed in **September 2026**, per million
tokens, and they are worth distrusting on principle -- published model prices
move, and two of these moved this year. Because ``model_calls`` stores tokens
rather than dollars, a wrong rate here is one ``UPDATE`` away from being right
across the whole history:

    UPDATE model_prices SET input_usd_per_million = 0.9 WHERE model LIKE '%haiku%';

Embedding models bill for input only. Their output rate is 0 rather than absent,
because the cost view joins on the model and an absent row would make the call
cost null -- which reads on a dashboard as "free" instead of "unpriced".
"""

from __future__ import annotations

import logging

from .postgres import Database

log = logging.getLogger(__name__)

#: model id -> (provider, input $/1M, output $/1M, where the number came from)
PUBLISHED_RATES: dict[str, tuple[str, float, float, str]] = {
    # The model that writes the resume, and the one that was missing. Without a
    # row here every cost view read the most expensive call in the product as
    # free: `resume_costs` said 0.66 cents a resume when the true figure is
    # about 23, and the note in `plans.py` reasoned from that number. A model
    # nobody priced does not show up as a gap on a dashboard, it shows up as a
    # margin that looks too good.
    #
    # The rate is the Sonnet tier's list price and it is the one number here
    # that has not been read off an invoice -- Bedrock publishes its own and
    # AWS's pricing page would not answer. Check it against a statement and
    # correct it with the UPDATE above; the tokens are stored, so the whole
    # history reprices.
    'us.anthropic.claude-sonnet-4-5-20250929-v1:0': (
        'claude', 3.00, 15.00, 'Sonnet tier list price, unconfirmed against the invoice',
    ),
    'us.anthropic.claude-haiku-4-5-20251001-v1:0': (
        'claude', 1.00, 5.00, 'Bedrock on-demand, Sept 2026',
    ),
    'us.amazon.nova-lite-v1:0': (
        'nova', 0.06, 0.24, 'Bedrock on-demand, Sept 2026',
    ),
    'gemini-flash-lite-latest': (
        'gemini', 0.10, 0.40, 'Gemini API paid tier, Sept 2026; free tier is 0',
    ),
    'cohere.embed-multilingual-v3': (
        'cohere', 0.10, 0.00, 'Bedrock, Sept 2026; input only',
    ),
    'amazon.titan-embed-text-v2:0': (
        'titan', 0.02, 0.00, 'Bedrock US regions, Sept 2026; input only',
    ),
}

#: Everything that is a number but not a price. One entry today.
DEFAULT_CONFIG: dict[str, tuple[float, str]] = {
    'usd_brl': (
        5.40,
        'Model costs are billed in USD and plans are sold in BRL. Profit needs '
        'one currency, so this is the rate the views convert at. Set it to what '
        'the card statement actually charged, not to the spot rate.',
    ),
}


def seed_prices(database: Database) -> None:
    """Fill in any rate or setting that has no row yet."""
    with database.connect() as connection:
        for model, (provider, input_rate, output_rate, note) in PUBLISHED_RATES.items():
            connection.execute(
                """
                INSERT INTO model_prices
                    (model, provider, input_usd_per_million, output_usd_per_million, note)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (model) DO NOTHING
                """,
                (model, provider, input_rate, output_rate, note),
            )

        for key, (value, note) in DEFAULT_CONFIG.items():
            connection.execute(
                'INSERT INTO billing_config (key, value, note) VALUES (%s, %s, %s) '
                'ON CONFLICT (key) DO NOTHING',
                (key, value, note),
            )
