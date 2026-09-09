"""The schema as it stood when migrations were introduced.

Everything before this revision was one idempotent SQL file replayed on every
boot -- ``CREATE TABLE IF NOT EXISTS`` all the way down, with late columns bolted
on by ``ADD COLUMN IF NOT EXISTS``. That is a fine way to run for a while and its
own docstring said where the line was: the moment a column has to be *changed*
rather than added, it gets replaced by a migration tool. Multi-tenancy crossed
that line -- ``profile_header`` had its primary key dropped and rebuilt around an
owner -- so here is the tool.

**This file is a snapshot and must never be edited.** It is the state of the
database on the day Alembic arrived, frozen. A migration that changes when the
application changes cannot reproduce the past, which is the only thing a
migration is for. Everything after this goes in a new revision.

**It is safe on a database that already has these tables**, which is the whole
reason the snapshot was taken verbatim rather than rewritten as ``op.create_table``
calls: every statement in it is idempotent, so an installation that predates
Alembic upgrades by running this once, changing nothing, and recording the
version. No ``alembic stamp`` step, and no instructions for an operator to get
wrong.

There is no downgrade. The way back from the first revision is an empty
database, and a ``DROP TABLE`` cascade of eleven tables dressed up as a
reversible step would be a loaded gun with a safety catch painted on.

Revision ID: 0001_baseline
Revises:
"""

from __future__ import annotations

from alembic import op

revision = '0001_baseline'
down_revision = None
branch_labels = None
depends_on = None

#: Copied verbatim from ``app/infrastructure/persistence/schema.py`` as it was
#: on the day this revision was written. That module is gone now; this is where
#: its contents live.
BASELINE = """\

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

-- Which layout the resume was asked for. Added rather than assumed: a row from
-- before there was a choice is a row that chose the default.
ALTER TABLE resumes ADD COLUMN IF NOT EXISTS template text NOT NULL DEFAULT 'classic';

-- Which reading of the posting the person was looking at when they decided.
-- Nullable and unconstrained on purpose: a resume outlives a reading, and a
-- reading deleted with an account must not take a resume with it.
ALTER TABLE resumes ADD COLUMN IF NOT EXISTS insight_id bigint;

-- The layouts on offer --------------------------------------------------------
--
-- A catalogue, not the templates themselves: the `.tex.j2` files stay on disk
-- where a diff can read them, and this table says which of them are offered,
-- in what order, under what name. That is the split that lets an operator
-- retire a layout or reword a blurb without a deploy, while the thing that
-- actually renders stays under review.
--
-- `code` is the primary key because it is what travels: it is written on the
-- resume row, so a resume fetched again a year later still names the layout it
-- was printed in, and a row deleted here does not invalidate that resume -- the
-- renderer falls back rather than failing.
--
-- Seeded from `domain/resume_templates.py` with ON CONFLICT DO NOTHING, for the
-- same reason the prices are: these are defaults, and a boot that overwrote an
-- operator's edit would undo it silently.
CREATE TABLE IF NOT EXISTS resume_models (
    code     text    PRIMARY KEY,
    name     text    NOT NULL,
    blurb    text    NOT NULL DEFAULT '',
    file     text    NOT NULL,
    preview  text    NOT NULL DEFAULT 'centered',
    position integer NOT NULL DEFAULT 0,
    enabled  boolean NOT NULL DEFAULT true
);

-- What a cheap model read out of a posting ------------------------------------
--
-- Written before a resume exists, because it is what a person reads while
-- deciding whether to spend a credit at all: the role, the pay, and how well
-- this profile fits it.
--
-- Stored and not recomputed. The call costs money, the answer is not
-- deterministic, and the score on screen is the one somebody decided on -- a
-- number that quietly changed between being read and being acted on would be a
-- different number than the one they agreed to.
--
-- Nothing in this table reaches a resume. The generator gets the posting text,
-- as it always did, and can still only claim what the profile backs.
CREATE TABLE IF NOT EXISTS job_insights (
    id            bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner         text,
    link          text        NOT NULL DEFAULT '',
    job_posting   text        NOT NULL,
    title         text        NOT NULL DEFAULT '',
    company       text        NOT NULL DEFAULT '',
    summary       text        NOT NULL DEFAULT '',
    seniority     text        NOT NULL DEFAULT '',
    arrangement   text        NOT NULL DEFAULT '',
    pay_low       numeric     NOT NULL DEFAULT 0,
    pay_high      numeric     NOT NULL DEFAULT 0,
    pay_currency  text        NOT NULL DEFAULT '',
    pay_period    text        NOT NULL DEFAULT '',
    pay_is_stated boolean     NOT NULL DEFAULT false,
    match_score   integer     NOT NULL DEFAULT 0,
    match_summary text        NOT NULL DEFAULT '',
    strengths     jsonb       NOT NULL DEFAULT '[]'::jsonb,
    gaps          jsonb       NOT NULL DEFAULT '[]'::jsonb,
    provider      text        NOT NULL DEFAULT '',
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS job_insights_by_owner ON job_insights (owner, id DESC);

-- The same reading in each interface language, keyed by code. Added rather than
-- assumed: a row written before the interface could switch language holds only
-- the language it was asked for, and `JobInsight.reading_in` falls back to the
-- flat columns for exactly those rows.
ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS readings jsonb NOT NULL DEFAULT '{}'::jsonb;

-- Which language the flat fields on the row are written in, and therefore which
-- entry of `readings` is the original rather than a translation of it. Without
-- it, a reading translated into three languages has no first among them, and
-- there is no way to retry the two that are copies without redoing the one that
-- is not.
ALTER TABLE job_insights ADD COLUMN IF NOT EXISTS language text NOT NULL DEFAULT 'en';

-- Resumes in the other languages -----------------------------------------------
--
-- A row per resume per language, holding the translated content and the LaTeX
-- rendered from it. Not a column on `resumes`: a translation is written after
-- the resume is finished, can fail on its own, can be retried on its own, and
-- there are two of them — all four of which are properties of a row rather than
-- of a field.
--
-- The LaTeX is stored beside the content for the same reason the original's is:
-- a PDF in Spanish is a different document, and rendering it again from the
-- stored source costs no model call. The translation itself is done by the
-- cheap chain from the finished content — never by generating the resume twice,
-- which would spend the good model's tokens to say the same thing again and
-- would not even say the same thing.
CREATE TABLE IF NOT EXISTS resume_translations (
    resume_id  bigint      NOT NULL REFERENCES resumes (id) ON DELETE CASCADE,
    language   text        NOT NULL,
    content    jsonb       NOT NULL DEFAULT '{}'::jsonb,
    latex      text        NOT NULL DEFAULT '',
    provider   text        NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (resume_id, language)
);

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

-- Every one of these carries an owner, and that is the correction of a real
-- leak: they had none. This began as one person's resume generator, where one
-- profile per deployment was the truth; the moment accounts existed, "one
-- profile" meant every account reading and overwriting the same name, the same
-- jobs and the same roadmap. A new account saw somebody else's plan.
--
-- `owner` is nullable, and NULL is not "anybody" -- it is the single account of
-- a deployment with no sign-in, which is a real configuration this application
-- supports. Every query matches it with IS NOT DISTINCT FROM, so NULL matches
-- NULL and never matches a signed-in owner.

CREATE TABLE IF NOT EXISTS profile_header (
    owner text,
    field text NOT NULL,
    value text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS profile_skills (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner        text,
    label        text    NOT NULL,
    technologies text    NOT NULL DEFAULT '',
    position     integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_languages (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner    text,
    language text    NOT NULL,
    line     text    NOT NULL,
    position integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profile_entries (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner        text,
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
    owner        text,
    title        jsonb   NOT NULL DEFAULT '{}'::jsonb,
    description  jsonb   NOT NULL DEFAULT '{}'::jsonb,
    technologies jsonb   NOT NULL DEFAULT '[]'::jsonb,
    date         text    NOT NULL DEFAULT '',
    link         text    NOT NULL DEFAULT '',
    position     integer NOT NULL DEFAULT 0
);

-- The roadmap -----------------------------------------------------------------
--
-- What is being learned, in order, and whether it has been. Deliberately not
-- part of the material a resume is built from: a skill on this list may be one
-- nobody has yet, and the whole promise of the generator is that it can only
-- claim what the profile can back. So this table is read by the page and by
-- nothing that talks to a model -- `raw()` and `material()` both leave it out,
-- which is what keeps a plan from turning into a claim.
--
-- `note` is plain text rather than the translated jsonb the resume fields use,
-- because it is never printed on a resume. That is also what lets the section be
-- replaced whole on save with no risk of dropping a translation.
CREATE TABLE IF NOT EXISTS profile_roadmap (
    id       bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner    text,
    skill    text    NOT NULL,
    learned  boolean NOT NULL DEFAULT false,
    note     text    NOT NULL DEFAULT '',
    position integer NOT NULL DEFAULT 0
);

-- Columns added to tables that already existed without them. A deployment
-- upgrading into accounts keeps its rows, and they belong to the account that
-- had no name: NULL, the no-sign-in owner.
ALTER TABLE profile_header    ADD COLUMN IF NOT EXISTS owner text;
ALTER TABLE profile_skills    ADD COLUMN IF NOT EXISTS owner text;
ALTER TABLE profile_languages ADD COLUMN IF NOT EXISTS owner text;
ALTER TABLE profile_entries   ADD COLUMN IF NOT EXISTS owner text;
ALTER TABLE profile_projects  ADD COLUMN IF NOT EXISTS owner text;
ALTER TABLE profile_roadmap   ADD COLUMN IF NOT EXISTS owner text;

-- The header was keyed by field alone, which is exactly the shape of the bug:
-- two accounts writing their own name collided on one row. Dropped rather than
-- altered, because a primary key cannot be widened in place.
ALTER TABLE profile_header DROP CONSTRAINT IF EXISTS profile_header_pkey;
CREATE UNIQUE INDEX IF NOT EXISTS profile_header_by_owner
    ON profile_header (owner, field) NULLS NOT DISTINCT;

CREATE INDEX IF NOT EXISTS profile_entries_by_kind ON profile_entries (owner, kind, position);
CREATE INDEX IF NOT EXISTS profile_skills_by_owner ON profile_skills (owner, position);
CREATE INDEX IF NOT EXISTS profile_projects_by_owner ON profile_projects (owner, position);
CREATE INDEX IF NOT EXISTS profile_roadmap_by_owner ON profile_roadmap (owner, position);
CREATE INDEX IF NOT EXISTS profile_languages_by_owner ON profile_languages (owner, language);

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

-- Accounts --------------------------------------------------------------------
--
-- Until now an "owner" was whatever string the session carried, and the only
-- way in was Google. A row here is what an owner key now points at, which is
-- what lets somebody sign in with a password, keep the same account after
-- linking Google to it, and own data that no other row can reach.
--
-- ``id`` is a uuid rather than the email: an address changes hands, and every
-- resume, credit entry and profile row in this database is filed under this
-- value. Re-keying those because somebody switched jobs is not a migration
-- anyone wants to run.
--
-- ``password_hash`` is empty for an account that only ever signed in with
-- Google. That is not the same as "no password": a blank hash must never
-- verify, which is checked in ``passwords.verify`` rather than trusted here.

CREATE TABLE IF NOT EXISTS users (
    id            text        PRIMARY KEY,
    email         text        NOT NULL,
    name          text        NOT NULL DEFAULT '',
    password_hash text        NOT NULL DEFAULT '',
    -- Bumped whenever the password changes. Every token carries the value it
    -- was minted under, so a change makes the outstanding ones stop verifying.
    -- It is the only revocation a JWT session has, and it is one integer.
    password_version integer  NOT NULL DEFAULT 1,
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_seen_at  timestamptz,
    -- The two ways an onboarding ends. Both are timestamps rather than one
    -- boolean because "finished" and "skipped" are different facts about a
    -- person, and a product that asks again later needs to know which happened.
    onboarded_at  timestamptz,
    skipped_at    timestamptz
);

-- One address, one account, case-insensitively. Postgres compares text
-- case-sensitively, so ``Patrick@x.com`` and ``patrick@x.com`` would be two
-- accounts -- and the second one would silently start with an empty profile.
CREATE UNIQUE INDEX IF NOT EXISTS users_by_email ON users (lower(email));

-- External identities pointing at a local account -----------------------------
--
-- Separate from ``users`` because one account may arrive by more than one door:
-- a password today, Google tomorrow, both afterwards. The pair (provider,
-- subject) is what the provider promises is stable -- not the email, which is
-- exactly the field that moves.
--
-- Linking by address is only safe because ``SignIn`` refuses an identity the
-- provider has not marked verified. Without that check, anybody who could type
-- an address would inherit the account behind it.

CREATE TABLE IF NOT EXISTS user_identities (
    provider   text        NOT NULL,
    subject    text        NOT NULL,
    user_id    text        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    email      text        NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (provider, subject)
);

CREATE INDEX IF NOT EXISTS user_identities_by_user ON user_identities (user_id);

-- Columns added after the tables above already existed --------------------------
--
-- ``CREATE TABLE IF NOT EXISTS`` is a no-op on a table that is already there, so
-- it never adds a column. Every field added to a table after its first release
-- needs a line here as well, or a database created last week comes up missing
-- it and the failure is a ``KeyError`` deep in a row mapper rather than anything
-- that says "migration".
--
-- ``ADD COLUMN IF NOT EXISTS`` is idempotent, which is what lets this run on
-- every boot next to the creates.

ALTER TABLE users ADD COLUMN IF NOT EXISTS password_version integer NOT NULL DEFAULT 1;
ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen_at timestamptz;
ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarded_at timestamptz;
ALTER TABLE users ADD COLUMN IF NOT EXISTS skipped_at   timestamptz;
"""


def upgrade() -> None:
    # `exec_driver_sql` rather than `op.execute`: the latter hands the string to
    # SQLAlchemy's `text()`, which reads `:name` as a bind parameter -- and this
    # schema is full of `::jsonb` casts. Driver-level execution parses nothing.
    op.get_bind().exec_driver_sql(BASELINE)


def downgrade() -> None:
    raise NotImplementedError('The way back from the baseline is an empty database.')
