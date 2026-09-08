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
"""
