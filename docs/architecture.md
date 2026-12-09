# Architecture

> The layers, the rules that hold them, and the decisions behind them. The picture is in the [README](../README.md#architecture).

## Layout

```
app/
├── config.py              Settings, read from the environment in one place
├── domain/                Entities, ports and pure rules. Imports nothing below.
│   ├── models.py          Resume, ResumeContent, FidelityFinding, ResumeStatus
│   ├── ports.py           The interfaces the application depends on
│   ├── resume_schema.py   The JSON Schema of a resume
│   ├── fidelity.py        Chosen content checked against the profile
│   ├── house_style.py     The one style every resume is held to
│   ├── retrieval.py       Chunks, matches, and the rule for ranking versus trimming
│   ├── judgement.py       The rubric the evaluation judge scores against
│   └── payments.py, plans.py, referrals.py, readiness.py, ...
├── application/           Use cases, and the composition root (container.py)
│   ├── generate_resume.py, selection_graph.py (the LangGraph machine)
│   ├── import_posting.py, read_posting.py, ask_about_profile.py, translate.py
│   ├── checkout.py, purchases.py, billing.py
│   └── accounts.py, sign_in.py, passwords.py, close_account.py
├── infrastructure/        Adapters. The only place a vendor is named.
│   ├── llm/               Provider chain, Bedrock, Gemini, tolerant JSON parsing
│   ├── embeddings/        Bedrock: Cohere multilingual, Titan behind it
│   ├── vectors/           Pinecone, and an in-process store
│   ├── scraping/          Playwright fetcher and the address rules (SSRF)
│   ├── latex/             Escaping, compiler discovery, rendering, compilation
│   ├── persistence/       Postgres stores and the migration runner
│   ├── payments/          Mercado Pago and Appmax
│   ├── auth/              OIDC (discovery, PKCE, JWKS), passwords, tokens
│   ├── queue/             Thread pool and Celery, both behind one port
│   ├── telemetry/         Logs, metrics, traces, model-usage recording
│   └── email/, profile/, rate_limit.py
└── presentation/
    ├── http/              Routes, Pydantic models, the OpenAPI document
    └── mcp/               The MCP tool surface

entrypoints/               How the processes start: wsgi, celery_worker, mcp_server
migrations/                Alembic revisions, one per schema change
resources/                 What the application reads at runtime, and is not code
deploy/                    Edge config and the observability stack
evaluation/                The suite that measures the generator
tests/                     Unit, integration, benchmark
```

The frontend lives in its own repository, [Appli-React](https://github.com/cspatric/Appli-React).

Everything at the repository root is there because a tool looks for it exactly
there. Everything else is in a folder that says what it is.

Dependencies point inward. `domain` defines the interfaces and everyone else
implements or consumes them — and that is **checked rather than trusted**, in
[`tests/unit/test_architecture.py`](../tests/unit/test_architecture.py): the domain
imports nothing outward, the application never imports the presentation, only
the composition root names a concrete adapter — with the use cases that still
do recorded in the test as known debt, and the list pinned so it can only shrink
— there is exactly one Alembic head, and every store method touching an owned
table mentions the owner. An architecture nobody enforces is a convention, and a
convention lasts until the first hurried afternoon.

## SOLID, where it actually shows

Not as decoration — each principle here answers a problem this codebase had.

**Single responsibility.** Rendering and compiling were one class and are now
two: `LatexRenderer` and `LatexCompiler`. They are two failure modes — a template
that will not render is a programming error, a document that will not compile is
an environment problem — and splitting them let the page render a `.tex` on a
machine with no TeX at all. `CompilerLocator` is a third, because "is there a
compiler here?" is asked where no compilation is happening.

**Open-closed.** `ProviderChain` receives its providers already built and
ordered. Adding a fourth vendor means writing an adapter and registering it in
`llm/factory.py`; the chain does not change. It used to construct Bedrock and
Gemini in its own constructor, which meant every new vendor edited the class that
was working.

**Liskov.** Every provider is substitutable for the port: same signature, failure
always as an exception, never a silent empty answer. That is what lets the chain
treat a Bedrock 503 and a Gemini schema rejection identically.

**Interface segregation.** `ResumeReader` and `ResumeWriter` are separate
protocols; `ResumeRepository` joins them for the callers that need both, and one
Postgres class implements the pair. The split is the seam for a consumer that
only reads — a route that cannot write cannot corrupt a record by accident — but
today every caller (`GenerateResume`, `CloseAccount`, the routes, the PDF route
included, which stores a fresh compilation token) takes the joined port.

**Dependency inversion.** `domain/ports.py` holds the interfaces and the domain
owns them. `GenerateResume` imports ports and nothing from `infrastructure` —
the concrete classes are named in one file, `application/container.py`, bar the
nine use cases the architecture test lists as debt (the model chain, the users
store, the payment gateway and `make_verifier` are still reached directly).
The ports are `Protocol`, so an adapter satisfies one by having the right shape:
no infrastructure class inherits from the domain, and a test double is a plain
object with two methods.

## The response shape comes from the protocol

The format is not written in the prompt. It is a JSON Schema
([`domain/resume_schema.py`](../app/domain/resume_schema.py)) delivered through each
provider's own mechanism: on Bedrock as the input of a tool the model is required
to call (forced tool use, via `toolConfig`); on Gemini as `responseSchema`. What
comes back is already an object.

That erased this project's most annoying class of failure — the right answer
inside a ```` ```json ```` fence, or behind a polite sentence — and shortened the
prompt, which stopped drawing braces and quotes and now talks only about
priority, about not inventing, and about language. The tolerant parser
([`llm/parsing.py`](../app/infrastructure/llm/parsing.py)) stays as a net, for when a
model answers in text anyway.

Spoken languages do not go through the model: they are fixed profile data, and
routing them through it only created a chance for it to rewrite them.

## The rule that does not bend is verified

Asking a model to invent nothing is not guaranteeing it. The check in
[`domain/fidelity.py`](../app/domain/fidelity.py) is deterministic, costs no tokens
and runs on every generation: it compares every company, institution, project and
technology name against the account's profile (in the database; `profile.yaml`
is only the seed), and compares periods by the years they
cite — because "Mar 2025 – Present" and "mar 2025 – atual" are the same period in
two languages, and demanding the exact string would flag translation as
invention. Descriptions are not checked: rewriting descriptions is the job.

Whatever does not line up appears on the page above the PDF button, and does
**not** block the generation: a false positive must not stop a legitimate resume,
and the decision to send it belongs to the person applying.

That is how a real case surfaced during development: on a Laravel posting, the
model put the Senac technical course in the experience section, as if it were a
job. The PDF came out looking fine and wrong; the check caught it, and the prompt
gained the sentence that separates the sections.

## Two identifiers per row, and why

Every row a client can name has two: the `bigint` key the database joins on, and
a `public_id` UUID that is the only one to leave the process.

```
resumes
  id         bigint PK     joined on by resume_translations, credit_entries, model_calls
  public_id  uuid UNIQUE   /api/resumes/9f3a1c7e-…
```

The UUID exists because a sequential id in a URL says two things it should not.
It invites walking the range — ownership scoping answers 404, but the attempt is
free — and it publishes volume: anybody who buys twice can read the growth rate
off their own purchase ids.

The key stays an integer because nothing outside sees it and 8 bytes index
better than 16. Swapping it would rewrite every foreign key pointing at it for
no external gain. So the boundary translates: a route takes a UUID, the
repository resolves it once, and everything inside works with the key. Where a
resume needs to publish which reading it came from, a `LEFT JOIN` brings that
reading's UUID along rather than exposing the key it stores.

Three tables have one: `resumes`, `purchases`, `job_insights` — the three a
client addresses. Catalogues keep their codes: `starter` and `classic` are
readable in a URL, in a log and in code, and a UUID there would be a worse
identifier, not a safer one.
