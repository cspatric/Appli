"""Every table, in one place.

Under SQLite each store carried its own DDL, which was the cohesive choice while
each one also opened its own connection. It stopped being cohesive the moment
they shared a pool: creation order matters between tables, ``IF NOT EXISTS``
hides a rename rather than performing it, and five modules racing to create five
schemas on startup is five chances to half-create one.

The whole thing is idempotent and runs on every boot. That is enough at this
size -- one file, read top to bottom, is a schema anybody can hold in their head
-- and the moment a column has to be *changed* rather than added, this is the
file that gets replaced by a migration tool rather than extended.

Two Postgres facts the SQLite version had to work around:

- ``ADD COLUMN IF NOT EXISTS`` exists here, so the dictionary of late columns
  and the ``PRAGMA table_info`` inspection that drove it are gone;
- a partial unique index is spelled the same, but ``ON CONFLICT`` can finally
  name it -- which is what lets the ledger deduplicate a refund without
  catching an integrity error to find out whether it happened.

Timestamps are ``timestamptz``. JSON columns are ``jsonb``, so the database can
index into them and the stores stop calling ``json.dumps`` on the way in.
"""

from __future__ import annotations

SCHEMA = """
-- Generated resumes -----------------------------------------------------------

CREATE TABLE IF NOT EXISTS resumes (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner       text,
    title       text        NOT NULL,
    language    text        NOT NULL,
    status      text        NOT NULL DEFAULT 'running',
    job_posting text        NOT NULL,
    notes       text,
    content     jsonb       NOT NULL DEFAULT '{}'::jsonb,
    latex       text        NOT NULL DEFAULT '',
    token       text,
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS resumes_by_date  ON resumes (created_at DESC);
CREATE INDEX IF NOT EXISTS resumes_by_owner ON resumes (owner, created_at DESC);

-- Credits ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS credit_entries (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner      text        NOT NULL,
    amount     integer     NOT NULL,
    reason     text        NOT NULL,
    note       text        NOT NULL DEFAULT '',
    resume_id  bigint,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS credit_entries_by_owner ON credit_entries (owner, id DESC);

-- One spend and at most one refund per resume. The refund path can be reached
-- twice -- a retried task, a person hitting the endpoint again -- and paying
-- somebody back twice is the same bug as charging them twice, in reverse.
CREATE UNIQUE INDEX IF NOT EXISTS credit_entries_one_per_resume
    ON credit_entries (resume_id, reason) WHERE resume_id IS NOT NULL;

-- Purchases -------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS purchases (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner      text        NOT NULL,
    email      text        NOT NULL DEFAULT '',
    plan       text        NOT NULL,
    credits    integer     NOT NULL,
    cents      integer     NOT NULL,
    status     text        NOT NULL DEFAULT 'awaiting_payment',
    order_id   text,
    method     text        NOT NULL DEFAULT 'link',
    checkout   text        NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    settled_at timestamptz
);

CREATE INDEX IF NOT EXISTS purchases_by_owner ON purchases (owner, id DESC);
CREATE INDEX IF NOT EXISTS purchases_pending  ON purchases (status, email);
CREATE UNIQUE INDEX IF NOT EXISTS purchases_one_per_order
    ON purchases (order_id) WHERE order_id IS NOT NULL;

-- Unfinished sign-ins ---------------------------------------------------------

CREATE TABLE IF NOT EXISTS login_attempts (
    state_hash  text PRIMARY KEY,
    provider    text        NOT NULL,
    nonce       text        NOT NULL,
    verifier    text        NOT NULL,
    redirect_to text        NOT NULL DEFAULT '/',
    expires_at  timestamptz NOT NULL
);

-- The profile -----------------------------------------------------------------
--
-- The translated fields are jsonb objects keyed by language code. A plain
-- string arriving from an edit is merged into whatever that record already has,
-- so writing the Portuguese of a description does not delete its English.

CREATE TABLE IF NOT EXISTS profile_header (
    field text PRIMARY KEY,
    value text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS profile_skills (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    label        text    NOT NULL,
    technologies text    NOT NULL DEFAULT '',
    position     integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_languages (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    language text    NOT NULL,
    line     text    NOT NULL,
    position integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_entries (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text    NOT NULL,
    title        jsonb   NOT NULL DEFAULT '{}'::jsonb,
    organization jsonb   NOT NULL DEFAULT '{}'::jsonb,
    period       jsonb   NOT NULL DEFAULT '{}'::jsonb,
    description  jsonb   NOT NULL DEFAULT '{}'::jsonb,
    tags         jsonb   NOT NULL DEFAULT '[]'::jsonb,
    position     integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_projects (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title        jsonb   NOT NULL DEFAULT '{}'::jsonb,
    description  jsonb   NOT NULL DEFAULT '{}'::jsonb,
    technologies jsonb   NOT NULL DEFAULT '[]'::jsonb,
    date         text    NOT NULL DEFAULT '',
    link         text    NOT NULL DEFAULT '',
    position     integer NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS profile_entries_by_kind ON profile_entries (kind, position);

-- What each model call cost, in tokens -------------------------------------
--
-- Tokens are stored; money is not. That is the one decision in this file worth
-- arguing about, and it goes this way for two reasons.
--
-- A price changes. Storing dollars would freeze last month's rate into last
-- month's rows, so a correction -- and the published rates for these models
-- have moved twice this year -- would mean either rewriting history or living
-- with a total that no longer adds up. Joining against a price table means one
-- UPDATE recomputes every report ever run.
--
-- And Prometheus cannot do this job. It is a sampling time-series database:
-- labels have a cardinality budget, one series per user blows it, and a scrape
-- that is missed is a number that is gone. A bill has to be exact and has to
-- group by user, so the bill lives in the transactional database and Grafana
-- reads it over the Postgres datasource. Prometheus gets the request rates,
-- where sampling is the right trade.

CREATE TABLE IF NOT EXISTS model_calls (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    resume_id     bigint,
    owner         text,
    -- 'selection' for a resume being chosen, 'embedding' for indexing or a
    -- query. They are billed at wildly different rates and mixing them in one
    -- total hides which one is actually costing anything.
    purpose       text        NOT NULL,
    provider      text        NOT NULL,
    model         text        NOT NULL,
    input_tokens  integer     NOT NULL DEFAULT 0,
    output_tokens integer     NOT NULL DEFAULT 0,
    latency_ms    integer     NOT NULL DEFAULT 0,
    -- Which pass of the graph's retry cycle this was. An attempt above 1 is a
    -- call the fidelity check caused, and knowing what that costs is the only
    -- way to tell whether the cycle pays for itself.
    attempt       integer     NOT NULL DEFAULT 1,
    ok            boolean     NOT NULL DEFAULT true,
    trace_id      text,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS model_calls_by_time  ON model_calls (created_at DESC);
CREATE INDEX IF NOT EXISTS model_calls_by_owner ON model_calls (owner, created_at DESC);
CREATE INDEX IF NOT EXISTS model_calls_by_model ON model_calls (model, created_at DESC);

-- The published rates, editable ---------------------------------------------
--
-- Seeded with what the vendors listed in September 2026 and deliberately not
-- hardcoded anywhere in Python: an operator who finds a rate wrong fixes a row.
-- Embedding models charge for input only, so their output rate is zero rather
-- than absent -- an absent rate would make the join drop the row and the cost
-- silently disappear.

CREATE TABLE IF NOT EXISTS model_prices (
    model                  text PRIMARY KEY,
    provider               text    NOT NULL,
    input_usd_per_million  numeric(12, 6) NOT NULL,
    output_usd_per_million numeric(12, 6) NOT NULL,
    note                   text    NOT NULL DEFAULT '',
    updated_at             timestamptz NOT NULL DEFAULT now()
);

-- Numbers that are neither a price nor a measurement: the exchange rate that
-- lets a dollar cost and a real of revenue appear in one column.
CREATE TABLE IF NOT EXISTS billing_config (
    key        text PRIMARY KEY,
    value      numeric(14, 6) NOT NULL,
    note       text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- One call, with what it cost ------------------------------------------------
--
-- LEFT JOIN, and ``usd`` is null for a model with no price rather than zero. A
-- zero would read as "this was free" on a dashboard; a null reads as "nobody
-- told me what this costs", which is the truth and is visible.

CREATE OR REPLACE VIEW model_call_costs AS
SELECT
    c.id,
    c.resume_id,
    c.owner,
    c.purpose,
    c.provider,
    c.model,
    c.input_tokens,
    c.output_tokens,
    c.latency_ms,
    c.attempt,
    c.ok,
    c.trace_id,
    c.created_at,
    (c.input_tokens  * p.input_usd_per_million
     + c.output_tokens * p.output_usd_per_million) / 1000000.0 AS usd
FROM model_calls c
LEFT JOIN model_prices p ON p.model = c.model;

-- What one resume cost to produce -------------------------------------------

CREATE OR REPLACE VIEW resume_costs AS
SELECT
    r.id            AS resume_id,
    r.owner,
    r.title,
    r.status,
    r.created_at,
    COALESCE(SUM(c.usd), 0)                                   AS usd,
    COALESCE(SUM(c.input_tokens), 0)                          AS input_tokens,
    COALESCE(SUM(c.output_tokens), 0)                         AS output_tokens,
    COALESCE(MAX(c.attempt), 0)                               AS attempts,
    COUNT(c.id)                                               AS calls
FROM resumes r
LEFT JOIN model_call_costs c ON c.resume_id = r.id
GROUP BY r.id, r.owner, r.title, r.status, r.created_at;

-- Revenue against cost, per account ------------------------------------------
--
-- Revenue is settled purchases only. A purchase that is still awaiting payment
-- is not money, and counting it would make the margin look best exactly when
-- nobody has paid.

CREATE OR REPLACE VIEW owner_economics AS
WITH rate AS (
    SELECT COALESCE(
        (SELECT value FROM billing_config WHERE key = 'usd_brl'), 5.0
    ) AS usd_brl
),
revenue AS (
    SELECT owner, SUM(cents) / 100.0 AS brl, COUNT(*) AS purchases
    FROM purchases
    WHERE status = 'paid'
    GROUP BY owner
),
spend AS (
    SELECT owner, SUM(usd) AS usd, COUNT(*) AS calls
    FROM model_call_costs
    GROUP BY owner
),
generated AS (
    SELECT owner, COUNT(*) AS resumes
    FROM resumes
    GROUP BY owner
)
SELECT
    accounts.owner,
    COALESCE(revenue.brl, 0)                                  AS revenue_brl,
    COALESCE(spend.usd, 0) * rate.usd_brl                     AS cost_brl,
    COALESCE(revenue.brl, 0) - COALESCE(spend.usd, 0) * rate.usd_brl AS profit_brl,
    CASE
        WHEN COALESCE(revenue.brl, 0) > 0
        THEN (COALESCE(revenue.brl, 0) - COALESCE(spend.usd, 0) * rate.usd_brl)
             / revenue.brl
    END                                                       AS margin,
    COALESCE(generated.resumes, 0)                            AS resumes,
    COALESCE(revenue.purchases, 0)                            AS purchases,
    COALESCE(spend.calls, 0)                                  AS model_calls
FROM (
    SELECT owner FROM resumes WHERE owner IS NOT NULL
    UNION SELECT owner FROM purchases
    UNION SELECT owner FROM model_calls WHERE owner IS NOT NULL
) AS accounts
CROSS JOIN rate
LEFT JOIN revenue   ON revenue.owner   = accounts.owner
LEFT JOIN spend     ON spend.owner     = accounts.owner
LEFT JOIN generated ON generated.owner = accounts.owner;
"""
