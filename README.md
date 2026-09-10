# Appli

Paste a job posting, get a resume PDF built for it.

The design has a single axis: **the model chooses content, the server owns
format**. The AI receives the whole profile and the posting and returns an object
saying what goes in, in what order and in what words. The `.tex` always comes out
of the same template, compiled here. Two guarantees follow, and they hold up
everything else:

- the PDF cannot break on malformed LaTeX, because the AI never writes LaTeX;
- the resume cannot invent experience, because only what is in `profile.yaml` can
  appear — and that is **verified**, not merely requested in the prompt.

Three ways to use it: the page, the HTTP API (documented at `/docs`), and as a
tool inside an assistant (MCP server). Sign-in is OpenID Connect — Google out of
the box, any other issuer by configuration.

## How one generation runs

It starts with a link. `POST /api/postings/import` opens it in headless Chromium
and a cheap model copies the advert out of the page; what comes back is the
`posting` below. Pasting the text is still supported and is what a board behind
a login gets. That step is its own section — [Opening the
link](#opening-the-link) — because it is strict where the rest of this is
lenient, and because it is the only place this server fetches an address
somebody else chose.

```
posting  ->  GraphContentSelector   a LangGraph state machine:
                 classify  ->  is this a job posting at all? (Nova Lite)
                    |            no -> refused, credit refunded, nothing spent
                 retrieve  ->  embed the posting, rank the profile against it
                 select    ->  provider chain (claude -> nova -> gemini),
                               shape enforced by JSON Schema, not asked for in prose
                 verify    ->  every name, period and technology vs. the profile
                    ^  |
                    +--+   invented something -> the findings go back into the
                           prompt, naming them, and the model answers again (once)
         ->  ResumeContent        what goes in, in what order, in what words
         ->  LatexRenderer        Jinja -> .tex
         ->  LatexCompiler        pdflatex/tectonic -> PDF
```

`GenerateResume` is the use case that knows that order and nothing about how any
step works. Every collaborator sits behind a port, which is why the same use case
runs behind the web page, the MCP server and the evaluation suite.

**The gate is the cheap question asked first.** Whether a block of text is a
job posting does not need the model that writes the resume, so it does not get
it: the gate runs on its own price-ordered chain, Nova Lite first. Measured, it
costs **$0.00005** against **$0.0127** for the selection call it can prevent — a
ratio of about 240 to 1 — and it sits in front of `retrieve`, so a refusal costs
no embedding either. On eight inputs it got eight right, including a prompt
injection that asked it to answer yes.

It **fails open**: if every cheap link is down, the text is treated as a posting
and the generation proceeds. Being wrong towards "yes" costs a resume built from
something odd, which the fidelity check then reports. Towards "no" it refuses a
paying customer because an endpoint was briefly unwell.

## Opening the link

The generate page asks for a URL before it asks for anything else, because the
URL is what somebody already has. Two steps answer it.

**A browser, not an HTTP client.** Every board this is aimed at renders the
advert client-side: fetching the document for a Greenhouse, Lever or Gupy
posting returns a shell with an empty `<div id="root">`, and the requirements
only exist after a script has run. So `PlaywrightPageFetcher` drives Chromium,
blocks images, fonts, media and stylesheets before they are downloaded — none of
them can hold the words of an advert — and reports what it found. It makes no
judgement about it, because a browser cannot tell a real posting from a login
wall, and one that guessed would guess where a wrong answer is most expensive.

**And it reads two things, because on the sites that matter only one of them
works.** Alongside the rendered body it harvests what the page publishes *about
itself*: the Open Graph tags and any `schema.org` JSON-LD. That is not a
nicety — it is the difference between working and not on the single most common
source of job links.

LinkedIn is the case that proved it. A signed-out visitor is shown "sign in to
continue", so the rendered body is a login screen and the classifier correctly
reported one. The same page ships a `JobPosting` block with **6026 characters of
description** in it, because that is what LinkedIn's own link previews and
Google's index are built from. Measured on a live posting: 13,759 characters of
rendered text, 5,446 of published metadata, and the advert only whole in the
second. The two travel separately as `FetchedPage.text` and
`FetchedPage.published`, both go to the classifier labelled apart, and the
prompt says in as many words not to answer false merely because the rendered
half says "sign in".

**Then a cheap model, and this one fails closed.** The posting gate in front of a
generation fails *open* — text a person pasted is text they were looking at, and
a classifier outage must not refuse paying work. Their judgement is the warrant.
Nothing here has that warrant: a browser pointed at an address comes back just as
confidently from a list of eighty vacancies, a cookie notice, an expired posting
and a 404. So no answer means no import, and the cost of being wrong that way is
somebody pasting the text, which they could always do. The other way it is a
resume tailored against a cookie banner, paid for with a credit.

It refuses three times, and the third is the one that matters:

1. the model has to say yes, and say what the page is if not;
2. what it hands back has to be long enough to be an advert at all;
3. **what it hands back has to actually be on the page.** Asked to copy an advert
   out of a page that has none, a model will sometimes write a plausible one
   instead — the same failure the fidelity check exists for downstream, arriving
   one step earlier. Comparing the distinct words it returned against the words
   the browser saw catches an invention and a translation both, and costs
   nothing. The floor is 80%: a real copy that drops navigation and reflows a
   bulleted list passes comfortably, and an advert written from scratch overlaps
   at well under half.

   The comparison is against the rendered text **and** the published metadata
   together. Against the body alone it would refuse exactly the extraction the
   harvesting exists to make: an advert lifted out of a `JobPosting` block is a
   faithful copy of the page even though none of its words were ever rendered.

The page text is untrusted input in the strongest sense — a document a stranger
chose, which can contain a paragraph addressed to the model reading it next. It
travels behind a fence, described as data to be classified, and the answer is
constrained to a schema rather than read out of prose. Step 3 is the backstop:
a page that talks a model into saying "yes" has still not put an advert on
itself.

### Which addresses it will open

This is the only place in the application that makes an outbound request to
somewhere a user chose, which makes it the only place server-side request forgery
is possible. The rule lives in
[`app/infrastructure/scraping/addresses.py`](app/infrastructure/scraping/addresses.py)
and is applied on every hop:

- **two schemes**, http and https, and only their own ports;
- **no credentials in the URL** — the only reason to put them there is to have
  this server present them to something;
- **a hostname that resolves only to public addresses.** Every address it
  resolves to, not any: a name with one public A record and one pointing at
  `10.0.0.5` can reach the private one.

Resolution rather than a hostname check, because `localhost` is not the attack.
The attack is an ordinary-looking name the attacker controls that answers
`127.0.0.1`, or the address of a database in the same VPC — and above all
`169.254.169.254`, which on EC2, GCP and Azure hands the instance's credentials
to whoever asks, and "whoever asks" would be this server. Only resolving the name
and looking at the answers catches those. The check runs before navigating and
again on every request the page makes, through Playwright's route handler, which
is what covers a redirect: a shortener resolves publicly and then sends the
browser somewhere internal.

**What this does not close, stated plainly.** DNS rebinding. The name is resolved
here and Chromium resolves it again when it navigates, and a server answering
differently between those two moments gets the second answer. Closing it properly
means pinning the resolved address for the connection, which Playwright does not
expose. What is left is the per-request check and the browser's own sandbox. That
is a mitigation, not a proof, and it is written down because the alternative is
believing the check is stronger than it is.

The whole feature is optional. Without the `scrape` extra and the browser
binary, `link_import_available` on the profile is false, the page asks for the
pasted text, and nothing else changes.

**The cycle is what the graph is for.** The fidelity check already caught
inventions and all it could do was record them on the finished resume for a
human to notice. It is now an edge: a rejected answer goes back with its own
inventions quoted at it. On the first real generation after it was wired, attempt
one invented two technologies and attempt two came back clean — a resume that
would have shipped with two findings on it shipped with none.

`GenerateResume` still has its two idempotent halves, and the graph lives
entirely inside the first. That boundary is load-bearing: it is what lets Celery
redeliver a task without buying the same model call twice.

## Retrieval

The whole profile used to go into every prompt. It now goes in **ranked against
the posting**, and above a surplus, trimmed to what matched.

| | |
|---|---|
| Vectors | **Pinecone** serverless, one namespace per account. `PINECONE_INDEX=memory` keeps them in-process instead |
| Embeddings | **Bedrock**, `cohere.embed-multilingual-v3` with `amazon.titan-embed-text-v2:0` behind it — the same bearer key as the chat models, over `InvokeModel` rather than `Converse` |
| Orchestration | **LangGraph**, four nodes and one cycle |

Three decisions worth the words:

**Multilingual embeddings, and one index.** The profile is stored in three
languages and a posting arrives in whichever one the company wrote it in, so the
index and the query are routinely in *different* languages. Chunks are built from
the English rendering only, and a Portuguese posting still matches them —
measured at 0.487 against a relevant English record and 0.352 against an
irrelevant one. An English-first model would have needed an index per language.

**A match is an id, never text.** Retrieval hands back ids; the selector filters
the material it already loaded. So retrieval cannot paraphrase a company name on
the way through, and the fidelity check still compares against the untouched
profile.

**Reordering and trimming have different rules.** Reordering is lossless, so it
always happens. Trimming drops records, so it only happens above a floor and
never below it: a profile with four jobs keeps all four, because a retrieval
that returned two would be deciding on a similarity score that the other two do
not exist. A profile with thirty comes down to a considered handful, and that is
where the prompt stops growing with the profile.

Without a Pinecone key the vectors stay in this process; without a Bedrock key
there is no retrieval at all and the whole profile goes into the prompt, which is
what happened before any of it existed. It is an optimisation, and it is wired so
that an embedding endpoint having a bad minute cannot fail a generation somebody
paid a credit for.

## Observability

```
docker compose up -d postgres prometheus tempo grafana
```

Grafana on **:3000**, no login, four dashboards provisioned from files in
[`deploy/observability/`](deploy/observability/) — a dashboard is a diff in a
pull request here, not something somebody clicked together.

| | |
|---|---|
| **Requests & models** | Rates, error rate, latency percentiles per route, model latency by provider, the retry rate of the selection graph, and what the rate limiter is refusing |
| **Logs & security** | Every request as a line, with the account, the duration and the address. Throttles, failed sign-ins and refusals at the top, because that is what somebody comes here for |
| **Traces** | One request span by span, with TraceQL. `{name="resume.select" && span.graph.attempts > 1}` finds the generations the fidelity check rejected |
| **Billing & profit** | Cost per model, cost per account, revenue against cost, and margin — read from Postgres, in dollars |

### Four stores, because the questions are four shapes

**The bill is not in Prometheus, and that is the decision worth defending.**
Prometheus is a sampling time-series database: its labels have a cardinality
budget, so a series per customer is how you kill it at exactly the moment there
are enough customers for the bill to matter — and a missed scrape is a number
that is gone. That is the right trade for "requests per second" and unacceptable
for "what do we charge this account". So the bill is rows in Postgres, Grafana
reads it over the SQL datasource, and the Prometheus metrics carry no `owner`
label anywhere.

**Tokens are stored; money is not.** `model_calls` holds the token counts and
`model_prices` holds the published rates, seeded and editable. Cost is a join.
Storing dollars would freeze last month's rate into last month's rows, and two
of these rates moved this year — a correction is one `UPDATE` and every figure
on the dashboard follows, including the historical ones.

**Traces are kept for two days.** They are diagnostic: they answer "why was that
request slow" within hours of it being slow. The bill has to survive; a trace
does not.

**The logs are JSON, and every line carries the request it belongs to.** A
`request_id` is minted on arrival — or taken from `X-Request-Id` if a proxy
already made one — and held in a context variable, so a warning raised four
layers down inside a use case comes out attached to the request that caused it
without a single function having to pass it along. It goes back on the response,
so an id from a failure can be pasted straight into a log query. `trace_id` is
there too, in Tempo's format, which is what makes the three link up: a slow
endpoint on a Prometheus panel leads to a trace, the trace leads to the lines
written while it was open, and a line leads back to its trace.

The access line carries method, path, endpoint, status, duration, bytes,
address, user agent, referer and the account — the account **id**, never the
email. An id joins to every table; an address is a person's name sitting in a
log aggregator that more people can read than can read the database. Nothing
else sensitive is written down either: no passwords, no tokens, no reset links,
no request bodies, and no query string on the routes that carry one.

Promtail finds the containers through the Docker socket, so a service added to
the compose file is collected without anything being configured. The development
server writes to a file as well — `LOG_FILE` in `.env`, already pointed at the
directory Promtail watches — because `flask run` writes to a terminal nothing is
reading.

### What it found immediately

A generation takes about 17 seconds, and the trace says where: **14 of them are
one Bedrock call**, 1.8s is the profile being embedded at boot, 0.9s is the
posting being embedded, and the fidelity check is 3 milliseconds. Nothing else
is close, which rules out a whole category of guesses.

And the cost per resume came out at **6.6 cents of BRL** against the 28 the plan
catalogue was priced against — the estimate was 4.3× too pessimistic, so every
margin in `plans.py` is better than it claims. The constant is left alone
deliberately; see the note on it for why.

Two things it also exposed, which are in the code as comments rather than as
claims of perfection: `/api/profile` runs seven queries, one per section, and
the profile is re-embedded on every boot of every process.

## Running it

Everything runs in containers, including the tests. There is no virtualenv to
create and none to keep in step with the image — the Python that runs the suite
is the Python that runs in production, which is how a dependency that is
declared in an extra but imported at module level gets caught here rather than
by a container that will not boot.

```bash
cp .env.example .env        # then fill in the keys
docker compose up -d        # the whole stack, observability included
```

The API answers on **:5000** and the frontend on **:8080**. Both are the same
origin as far as production is concerned — see [Deploying it](#deploying-it--applilat)
for the edge that arranges that — but locally they are two ports, and the
frontend's nginx does not proxy, so use the dev profile below when you want one.

`API_PORT` and `WEB_PORT` move them. Worth knowing about the first: a Flask dev
server left running on the host holds :5000 and the container then fails to
start with a message about the address being in use, which reads like a bug in
the compose file. `API_PORT=5001 docker compose up -d api` gets past it.

The database builds itself. The application runs `alembic upgrade head` when it
starts, so there is no step between cloning this and having a schema — see
[Migrations](#migrations) for what that costs and how to turn it off.

### The frontend is a second repository

`web` builds from `${FRONTEND_PATH:-../Appli-React}`, which has to be checked
out beside this one — on a server as much as on a laptop. It used to be a stage
in this image, which meant a backend deploy waited on npm and a frontend fix
rebuilt Python; now the two ship on their own clocks and the edge decides which
of them answers a request.

### Developing

```bash
docker compose --profile dev up -d web-dev    # http://localhost:5173
```

Vite with hot reload, `VITE_API_TARGET` pointed at `api:5000` over Docker's own
network, and `node_modules` in a named volume so the host's copy (or absence of
one) does not matter. It proxies `/api` and `/auth`, so the browser sees one
origin and the session cookie behaves exactly as it will in production.

For the API, `docker compose up -d api` and edit — the source is mounted, and
Flask reloads. Running it on the host instead works, but bind it explicitly:

```bash
flask --app entrypoints.wsgi run --debug
```

It binds `0.0.0.0`, and that is not decoration — it is set in
[`.flaskenv`](.flaskenv) so it cannot be forgotten. Flask binds `127.0.0.1` by
default, and Prometheus scrapes from inside its container, arriving on the
Docker bridge — so the default binding answers "connection refused" to the one
client that has to reach it, the `appli-dev` target stays down, and every panel
on the requests dashboard reads *No data* while the application looks perfectly
healthy from the browser. Traces do not show the problem either: those are pushed, so they arrive
whatever the app is bound to, which is what makes the failure look like "metrics
are broken" rather than "the scrape cannot get in". It also means the dev server
answers anybody on the same network, and the seeded account's password is in
your `.env`. Inside the stack neither is true, which is the better answer.

### The tests

```bash
docker compose --profile tools run --rm tests
```

A separate stage of the same image: the application layers plus pytest, ruff and
mypy, and none of it reaches production. `tests/` is mounted rather than copied,
so a run picks up what is on disk without a rebuild. It brings Postgres up first
and pins the model keys empty, for the same reason `conftest` pins them — a
suite that reads real keys is a suite that spends money and passes or fails by
accident.

```bash
docker compose --profile tools run --rm tests pytest tests/unit/test_checkout.py -q
docker compose --profile tools run --rm tests ruff check .
docker compose --profile tools run --rm tests mypy app
```

### Opening links rather than asking for pasted text

The image already carries Playwright and Chromium — that is the expensive layer
in it, and the comment above the line in the `Dockerfile` says how to drop it
for a deployment that would rather ask people to paste. Without the browser
`link_import_available` is false and the page asks for the text, which is what
it did before the feature existed. See [Opening the
link](#opening-the-link).

LaTeX is in the image too, for the same reason: the worker is the process that
compiles. Without a compiler, content is still chosen and the `.tex` is
stored — the page says so up front.


## Migrations

Every table was one idempotent SQL string replayed on every boot: `CREATE TABLE
IF NOT EXISTS` all the way down, with late columns bolted on by `ADD COLUMN IF
NOT EXISTS`. That is a real and defensible way to run a small project, and the
file said where its own limit was — *the moment a column has to be changed
rather than added, this gets replaced by a migration tool.* Multi-tenancy
crossed it: `profile_header` had its primary key dropped and rebuilt around an
owner, which no amount of `IF NOT EXISTS` expresses.

```bash
alembic revision -m "what it does"   # then write the SQL by hand
alembic upgrade head                 # apply it
alembic downgrade -1                 # take it back
alembic current                      # where this database is
```

**`0001_baseline` is the old file, frozen.** Byte for byte, as it stood on the
day this arrived. It is never edited — a migration that changes when the
application changes cannot reproduce the past, and reproducing the past is the
only thing a migration is for. Because that snapshot is idempotent, an
installation that predates Alembic upgrades by running it once, changing
nothing, and recording the version: no `alembic stamp`, and no instructions for
an operator to get wrong.

**There is no autogenerate.** The stores are hand-written SQL over psycopg with
no ORM models, so Alembic has no metadata to diff a database against; asked to
autogenerate, it would confidently propose dropping every table. Revisions are
written by hand, and so are their `downgrade`s. SQLAlchemy is in the dependency
list for Alembic's sake and is used for nothing else.

**The application migrates itself on boot**, which is what makes `flask run` and
`docker compose up` work with no separate step. Several workers start at once,
so the upgrade takes a Postgres advisory lock first: the first process in
migrates and the rest block until the version table says there is nothing to do.
A session lock on a connection of its own, not the transactional one — Alembic
opens a transaction per revision, and a lock scoped to a transaction would be
released by the first of them.

Set `MIGRATE_ON_BOOT=false` where migrating is its own deploy stage. The
application then checks the version and **refuses to start** against a database
that is behind, which is a better failure than discovering it one query at a
time.


## Layout

```
app/
├── config.py            Settings, read from the environment in one place
├── domain/              Entities, ports and pure rules. Imports nothing below.
│   ├── models.py        Resume, ResumeContent, FidelityFinding, ResumeStatus
│   ├── ports.py         The interfaces the application depends on
│   ├── errors.py        Failures the domain knows how to name
│   ├── resume_schema.py The JSON Schema of a resume
│   └── fidelity.py      Checking chosen content against the profile
├── application/
│   ├── content_selector.py  The prompt, and the rule that does not bend
│   ├── generate_resume.py   The use case: posting -> PDF
│   ├── sign_in.py           Starting and completing an OIDC sign-in
│   └── container.py         The composition root
├── infrastructure/
│   ├── auth/            OIDC providers (discovery, PKCE, JWKS) and their registry
│   ├── llm/             Provider chain, Bedrock, Gemini, tolerant JSON parsing
│   ├── latex/           Escaping, compiler discovery, rendering, compilation
│   ├── persistence/     Postgres stores: profile, resumes, credits, sign-in state
│   ├── profile/         The YAML profile
│   ├── queue/           Thread pool in front of the use case
│   └── rate_limit.py    Per-IP hourly ceiling
└── presentation/
    ├── http/            Routes, Pydantic models, the OpenAPI document
    └── mcp/             The MCP tool surface

entrypoints/             How the four processes start
├── wsgi.py              gunicorn / flask run
├── celery_worker.py     the queue worker and Flower
└── mcp_server.py        the assistant-facing server
migrations/              Alembic revisions, one per schema change
resources/               What the application reads at runtime, and is not code
├── profile.yaml         The seed profile
├── templates/           resume.tex.j2 and the server-rendered sign-in page
└── static/              That page's stylesheet
deploy/observability/    Prometheus, Loki, Promtail, Tempo and the Grafana dashboards
frontend/                React 19 + TypeScript, typed from the OpenAPI document
evaluation/              The suite that measures the generator
tests/                   Unit, integration, benchmark
```

Five files at the root and every one of them is there because a tool looks for
it exactly there: `pyproject.toml`, `alembic.ini`, `Dockerfile`,
`docker-compose.yml`, `README.md`. Everything else is in a folder that says what
it is. The three entry points were loose files next to them, which is where a
tutorial puts `wsgi.py` and stops being tidy at the second one.

Dependencies point inward. `domain` defines the interfaces and everyone else
implements or consumes them — and that is **checked rather than trusted**, in
[`tests/unit/test_architecture.py`](tests/unit/test_architecture.py): the domain
imports nothing outward, the application never imports the presentation, only
the composition root names a concrete adapter, there is exactly one Alembic
head, and every store method touching an owned table mentions the owner. An
architecture nobody enforces is a convention, and a convention lasts until the
first hurried afternoon.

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
protocols, joined only by the composition root wiring one object into both. The
download route takes a reader; a route that cannot write cannot corrupt a record
by accident.

**Dependency inversion.** `domain/ports.py` holds the interfaces and the domain
owns them. `GenerateResume` imports ports and nothing from `infrastructure` —
the concrete classes are named in exactly one file, `application/container.py`.
The ports are `Protocol`, so an adapter satisfies one by having the right shape:
no infrastructure class inherits from the domain, and a test double is a plain
object with two methods.

## The response shape comes from the protocol

The format is not written in the prompt. It is a JSON Schema
([`domain/resume_schema.py`](app/domain/resume_schema.py)) delivered through each
provider's own mechanism: on Bedrock as the input of a tool the model is required
to call (forced tool use, via `toolConfig`); on Gemini as `responseSchema`. What
comes back is already an object.

That erased this project's most annoying class of failure — the right answer
inside a ```` ```json ```` fence, or behind a polite sentence — and shortened the
prompt, which stopped drawing braces and quotes and now talks only about
priority, about not inventing, and about language. The tolerant parser
([`llm/parsing.py`](app/infrastructure/llm/parsing.py)) stays as a net, for when a
model answers in text anyway.

Spoken languages do not go through the model: they are fixed profile data, and
routing them through it only created a chance for it to rewrite them.

## The rule that does not bend is verified

Asking a model to invent nothing is not guaranteeing it. The check in
[`domain/fidelity.py`](app/domain/fidelity.py) is deterministic, costs no tokens
and runs on every generation: it compares every company, institution, project and
technology name against `profile.yaml`, and compares periods by the years they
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

## The API and its docs

| Route | What it does |
| --- | --- |
| `GET /` | The React application (or, with no build, how to start the dev server). |
| `GET /api/profile` | What the profile holds and may enter a resume, plus the roadmap. |
| `GET /api/templates` | The layouts on offer, from the `resume_models` table. |
| `POST /api/postings/import` | Opens a link and copies the posting out of the page. Refuses anything that is not one vacancy. |
| `POST /api/postings/reading` | Reads a posting with the cheap model: role, pay, fit. Stored. |
| `GET /api/postings/reading/{id}` | One reading, as it was shown. |
| `PUT /api/profile/{section}` | Replace one section whole: header, skills, entries, projects, roadmap. |
| `DELETE /api/account` | Close the signed-in account. Deletes its rows; keeps the books. |
| `POST /api/resumes` | Records the request, returns the id. Generates nothing. |
| `GET /api/resumes` | Past generations, newest first. |
| `GET /api/resumes/{id}/state` | `running` / `ready` / `failed`. |
| `GET /api/resumes/{id}` | The whole generation: posting, content, `.tex`. `?language=` picks a translation. |
| `GET /api/resumes/{id}.pdf` | The PDF, recompiling if it has aged off disk. `?language=` picks a translation. |
| `GET /auth/sign-in` | The page with the provider buttons. |
| `GET /auth/login/{provider}` | Start the flow. |
| `GET /auth/callback/{provider}` | Finish it and open the session. |
| `GET /auth/providers` | Which sign-in options exist here. |
| `GET /auth/session` | Who is signed in. |
| `POST /auth/logout` | End the session. |
| `GET /openapi.json` | The OpenAPI 3.1 document. |
| `GET /docs` | Swagger UI, with Try it out. |
| `GET /redoc` | ReDoc. |

The docs work the way FastAPI's do: nobody writes them. Request and response
models are Pydantic ([`http/schemas.py`](app/presentation/http/schemas.py)), so
one declaration both validates the request and generates the schema in the
document — the published contract and the enforced one cannot drift apart.
[`http/openapi.py`](app/presentation/http/openapi.py) walks Flask's URL map,
reads the `@document(...)` annotation on each view and asks Pydantic for the
schemas. A route with no annotation simply does not appear, rather than appearing
as a lie.

There is also a per-IP hourly ceiling (`RESUME_HOURLY_LIMIT`), because each
generation costs a model call and a compilation.

## Signing in

Off until a provider has both a client id and a secret. Off means the application
behaves exactly as it did before: no sign-in page, every route open — a tool on a
laptop should not need an OAuth client to run. Configure one and every route that
costs money or reveals someone's resumes closes behind it, without a switch
anybody has to remember to flip.

### Turning on Google

1. Google Cloud console, **APIs & Services → Credentials**, create an OAuth
   client of type **Web application**.
2. Register `http://localhost:5000/auth/callback/google` as an authorised
   redirect URI. It is compared character for character, so the same URL with a
   trailing slash is a different URI.
3. Fill in the environment:

```bash
SECRET_KEY=<a long random string>
OIDC_REDIRECT_BASE=http://localhost:5000
OIDC_PROVIDERS=google
OIDC_GOOGLE_CLIENT_ID=....apps.googleusercontent.com
OIDC_GOOGLE_CLIENT_SECRET=...
OIDC_ALLOWED_EMAILS=you@example.com     # optional but recommended
```

### Any other issuer

There is no Google in the adapter. A provider here is an issuer URL plus a client
id and secret; everything else — where to send the browser, where to trade the
code, where the signing keys live — is read from that issuer's
`/.well-known/openid-configuration`. So a second provider is settings, not code:

```bash
OIDC_PROVIDERS=google,microsoft
OIDC_MICROSOFT_CLIENT_ID=...
OIDC_MICROSOFT_CLIENT_SECRET=...
# OIDC_MICROSOFT_ISSUER is already known; anything else needs its own
```

### The flow

```
browser              app                          provider
   │  GET /auth/login/google
   │ ─────────────────►   attempt (state, nonce, PKCE verifier) -> Postgres, 10 min
   │  302 to the provider
   │ ────────────────────────────────────────►    the person signs in and consents
   │  GET /auth/callback/google?code=…&state=…
   │ ─────────────────►   state consumed with DELETE
   │                      POST /token ───────►    server to server, with the secret
   │                      ◄─────────────────      id_token
   │                      signature checked against the issuer's JWKS
   │  302 back into the app, session cookie set
   ◄─────────────────
```

### What actually protects it

**The state is server side and single use.** A value that is only echoed back
proves nothing. This one has to be found in Postgres, and it is consumed with a
`DELETE` whose row count says whether it was there — two callbacks racing on the
same state cannot both win. The database rather than memory because under gunicorn the
authorization request and the callback can land on different workers.

**PKCE.** The authorization request publishes the SHA-256 of a secret; the token
exchange presents the secret itself. An intercepted authorization code is worth
nothing without the verifier, which never leaves the process.

**The nonce** is minted per attempt and must come back inside the ID token, which
is what stops a token obtained in one sign-in from being replayed into another.

**The ID token's signature is verified** against the issuer's JWKS, along with
`iss`, `aud` and `exp`. ProfPlan skips the signature check and argues the channel
is the proof — the token arrived on the server's own authenticated TLS connection
— which is sound for its shape. It is checked here anyway for two reasons: this
adapter is generic, so it cannot assume every issuer it is pointed at is as
careful as Google, and a verified signature is what makes the nonce binding mean
anything.

**An unverified address cannot sign in.** An unverified address is the provider
declining to say it controls that mailbox. ProfPlan has a third case this one
does not — linking an external identity to a pre-existing local account — because
there are no local accounts here; there is nothing to take over.

**Resumes belong to whoever generated them.** The owner key is `issuer#subject`,
not the email: an address can change hands, a subject cannot. It is part of the
`WHERE` clause rather than a check on the way out, so a caller that forgets to
compare cannot leak a row, and "not yours" and "does not exist" answer
identically.

**And so does the profile — which it did not, and that was a leak.** The profile
tables had no owner column at all. One profile per deployment was true while
there was one person, and the day accounts existed it meant a new account
opening the page saw the previous account's name, jobs and roadmap, and saved
over them: the writes deleted by section rather than by section *and* owner, so
one person editing their own header wiped everybody else's. Six tables carry an
`owner` now (`profile_header`, `profile_skills`, `profile_languages`,
`profile_entries`, `profile_projects`, `profile_roadmap`), `profile_header`'s
primary key was rebuilt around it, and the repository is **bound before it is
read**: `ProfileReader.for_owner(owner)` returns a new instance scoped to one
account, and every caller that holds a profile — the renderer, the fidelity
check, the selection graph, retrieval, the layout example, the posting reading,
the routes — binds first.

Matching is `IS NOT DISTINCT FROM`, so `NULL` finds `NULL` and never finds a
signed-in owner; plain `= NULL` matches nothing and would quietly empty the
profile of a deployment that has no sign-in. Ids arriving in a request body are
looked up in the *owner's* rows, so sending somebody else's row id updates
nothing. Two suites hold the line:
[`tests/integration/test_tenant_isolation.py`](tests/integration/test_tenant_isolation.py)
registers two accounts and walks every route that can return somebody's data,
and [`tests/unit/test_tenant_scoping.py`](tests/unit/test_tenant_scoping.py)
hands each of those callers a profile that raises unless it was bound — which
turns "somebody forgot" from a leak into a failing test.

**CSRF, as double submit.** The session cookie is an ambient credential: the
browser attaches it to anything a third-party page can trigger. `SameSite=Lax`
already refuses it on a cross-site POST, but that is one flag on one browser away
from being the only defence, and it says nothing about a hostile page on a
sibling subdomain, which is same-site. So a token is minted per session,
published in a cookie JavaScript can read, and demanded back in a header, which a
cross-origin page cannot set. The check applies only when a session cookie is
present — a scripted client with no cookie jar has no ambient credential to abuse
and is not made to jump through a hoop that protects nothing. The token is
rotated with the session at sign-in, so a token planted before signing in does
not survive into the authenticated session.

**`Referrer-Policy: no-referrer`,** which is the easiest of these to miss: the
callback URL carries a one-time authorization code, and without that header the
browser leaks the whole URL in the `Referer` of the next request. Alongside it,
`X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, a
`default-src 'self'` CSP (a looser one, scoped to `/docs` and `/redoc`, allows the
CDN those two need), and HSTS once `COOKIE_SECURE` says the deployment is behind
HTTPS.

**The generation endpoint takes JSON only.** A cross-site HTML form can post
url-encoded fields with no preflight; it cannot post `application/json`.

**The session is a signed cookie holding four strings** — owner key, email, name,
issuer — and no tokens. Nothing here needs to call the provider again on the
person's behalf, so keeping an access token would be storing a credential for no
reason. `HttpOnly`, `SameSite=Lax` (Strict would drop the cookie on the way back
from the provider), `Secure` behind HTTPS via `COOKIE_SECURE`, and signed with
HMAC-SHA256 rather than Flask's default SHA-1. It is **signed, not encrypted** —
anyone holding the cookie can read the email inside it, which is their own.

**The sign-in flow is rate limited per IP** (`OIDC_LOGIN_LIMIT`, 30/hour), because
each attempt writes a row and, on the way back, makes this server talk to the
provider.

**The state is stored as a SHA-256 digest**, not in the clear. It is short-lived
and low-value, so this is not a big lever — but anyone holding a copy of the
database file would otherwise be able to complete a sign-in that is in flight.

### Passwords: setting, changing, recovering

There are two doors into an account — a password and a provider — and until
recently only one of them could be maintained. The schema had a password column
and there was no endpoint to change one, no way to recover a forgotten one, and
the account page carried a paragraph explaining that the credential belonged to
Google. That paragraph outlived the fact.

**One form, both cases.** `POST /auth/password` changes a password and sets a
first one, told apart by the account rather than by the caller. An account that
has a password must send `current` and have it check out; an account that has
only ever signed in through a provider sets its first without one, because
there is no old password to prove and the session is the proof. The page draws
the same block in the same place either way — one field and one sentence differ.
Hiding the option from provider accounts is what made a provider outage a
lockout with nothing to do about it, and the reason `GET /auth/password` exists
is so the page can ask which of the two it is drawing.

**A change ends every other session.** Not through a revocation table — see
below — but through the password version in `users`: it goes into the session
token's claims, `set_password` increments it, and `resolve` compares. The
caller gets a freshly minted cookie in the same response, or the person who just
changed their password would be signed out by their own change. (The reset route
had exactly that bug once, from minting the token off the row as it looked one
line earlier.)

**Recovery is a hashed, one-shot token.** `POST /auth/password/forgot` mints 32
bytes of urandom, stores only its SHA-256 in `password_resets` and emails the
token — the row is a live way into an account until it is spent, so a database
copy must not be a list of open doors. Opening a request spends the account's
outstanding ones, so only the newest link in a mailbox works. `claim` is a
single `UPDATE ... WHERE used_at IS NULL AND expires_at > now() RETURNING`, so
two requests racing with the same token cannot both be told yes. Closing an
account clears them: the `users` row survives a closure, so the tokens that
cascade off it would too.

**The forgot endpoint answers 202 for an address that has no account here**, with
the same body. Told apart, it is a way to find out who has signed up.

Two failures break that symmetry on purpose. **503** is a deployment with no
email provider configured. **502** is a provider that took the request and
refused the message — an unverified sending domain is the usual cause, and it is
the failure this feature actually has in the field. Both weaken the hiding a
little: they only happen for an address that *does* have an account, so they say
"this one exists, and our mail is broken". That is the right trade, and the
reasoning is in `MailNotSent`: a broken provider means nobody can reset
anything, so the information buys no way in, while the alternative is telling
somebody a link is on its way and letting them watch an inbox that will never
receive one. The first version of this discarded the send result and did exactly
that.

**Sending from a domain Resend has not verified does not work**, and the failure
is worth knowing before it happens: with the default `MAIL_FROM` of
`onboarding@resend.dev`, Resend delivers only to the address the account was
registered with and refuses everything else — which arrives here as the 502
above. Verifying a domain in the Resend dashboard (a DKIM `TXT` on
`resend._domainkey`, plus an `MX` and an SPF `TXT` on `send`) is what lifts it,
and then `MAIL_FROM` becomes an address on that domain.

**Email is Resend over `httpx`** — one `POST https://api.resend.com/emails`, and
no SDK, because the send is a single call and `httpx` is already here for the
model providers and the payment gateway. `send` returns a bool rather than
raising: a reset that could not be mailed must be reported to the person
waiting, and a message that is not on anybody's critical path must never fail
the request it rode in on. With no `RESEND_API_KEY` the adapter reports itself
unavailable and opens no socket, which is what lets a laptop run all of this
with the recovery half honestly switched off. Bodies carry both an HTML and a
text part, the link is written out as readable text beside the button, and the
markup is inline-styled tables because Gmail strips `<style>` and Outlook
renders with Word's engine.

### What a person with DevTools can see, and why that is the wrong place to fix

The browser is not a trust boundary, and treating it as one is where this kind
of review usually goes wrong. Everything the page renders was sent to that
browser on purpose, for the person holding it — their profile, their resumes,
their credit balance. Reading it in the inspector is reading their own data.
The question worth auditing is not "can the page be read" but **"can the page
be made to ask for somebody else's row, and would the server answer"**.

It would not. Every id-taking route was probed with a second account's id and
answers **404** — not 403, so "not yours" and "does not exist" are the same
answer — and every collection route is scoped by owner in the `WHERE` clause
rather than filtered on the way out. The probe is
[`tests/integration/test_tenant_isolation.py`](tests/integration/test_tenant_isolation.py).

**Encrypting the API payloads in JavaScript would add nothing**, and it is worth
saying plainly because it is the intuitive request. The key and the code that
uses it would both be delivered to the same browser; anybody with the console
open holds both, and the decrypted object is one breakpoint away. What actually
keeps a reader out of somebody else's data is that the server never sends it.
What actually protects the bytes in transit is TLS, which is real end-to-end
encryption between the browser and the server — `COOKIE_SECURE=true` turns on
`Secure` cookies and a year of HSTS.

**The session token is already unreachable from the page.** It lives in an
`HttpOnly` cookie, so no script and no console expression can read it; the CSRF
token is the only cookie JavaScript can see, and it is deliberately readable
because a token the page cannot read is a token it cannot submit. Its secrecy
protects nothing — being unreadable *across origins* is the whole mechanism.

Three things the review changed:

- **`/metrics` was public.** No personal data in it, and still the wrong thing
  to serve to anybody who asked: request counts, error rates, model spend and
  the process's own memory are an operational map. It is loopback-only now, or
  behind `METRICS_TOKEN` for a scraper on another host, and it answers 404
  rather than 401.
- **A project link went into an `href` unsanitised.** Free text somebody typed,
  and `javascript:` there runs on click — on this origin, with their session.
  `safeHref` allows `http` and `https`, strips the control characters a browser
  removes before parsing (`\tjavascript:` is the walk-around), and prefixes
  anything else with `https://` so it stays visible and obviously broken.
- **`Permissions-Policy` and `Cross-Origin-Opener-Policy` were missing.** The
  first refuses camera, microphone, geolocation and payment outright, which is
  what stops an injected script from putting a permission prompt in front of
  somebody with this application's name on it.

### Rate limiting

Every route has a ceiling. It used to be three lines in three route functions
plus one on sign-in, and everything else was open — which is the wrong shape,
not because those were the wrong routes but because a limit applied route by
route is a limit somebody forgets on the next one. `POST /auth/password/forgot`
sends an email per call and had none. `GET /api/templates/<code>/example.svg`
compiles a document and had none.

So the policy is a table in
[`throttling.py`](app/presentation/http/throttling.py), read by one
`before_request`, and a route with no entry still gets a default. Adding a route
can no longer mean forgetting.

Two things are counted, and they answer different attacks. **By address** is the
flood: one machine, one script, as fast as it can — and it is the only thing
available before somebody signs in, which is exactly when sign-up and sign-in
are being abused. **By account** is the expensive one: an address is cheap to
change and a proxy pool is cheaper, but another verified account is not, so
anything that spends real money is counted against the account as well and the
two ceilings apply together.

The numbers are set against both ends of that trade: tight enough that a
credential-stuffing run dies in its first minute, loose enough that an office
behind one NAT is not locked out of its own application. Generating is 12 an
hour per account; signing in is 60 an hour per address; everything unlisted is
300 a minute.

The counts live in Redis, so two gunicorn workers enforce one ceiling rather
than two and a restart is not an amnesty. Without a Redis it falls back to
process memory and says so at boot — a ceiling that is quietly per-process is
the kind of thing somebody discovers from a bill. If Redis is unreachable the
request is allowed: this is a ceiling on abuse, not an authorisation check, and
a broken counter must not become an outage.

Refusals are visible. `Retry-After` so a client waits the right amount rather
than guessing, `X-RateLimit-*` on every answer so it can slow down before it is
stopped, a `resume_rate_limited_total{endpoint,scope}` counter on the dashboard,
and a log line with the route and the reason. A browser being refused is
redirected to the sign-in page with the message rather than handed JSON.

None of this substitutes for whatever terminates TLS. A distributed flood from
thousands of addresses is that layer's problem; what this stops is the two
things that actually happen to an application like this one.

Checked and found clean: no key, token or secret anywhere in the frontend source
or the bundle (nothing reads `import.meta.env` but the service-worker guard); no
`dangerouslySetInnerHTML`, `innerHTML`, `eval` or `document.write`; browser
storage holds a referral code, a dismissed-banner flag, a locale and a theme,
and nothing else.

### What this does not have

Worth knowing before putting it on the internet:

- **No server-side session revocation.** Signing out clears the cookie; it does
  not invalidate one already copied. `SESSION_DAYS` (7 by default) is the only
  thing bounding that window. Changing the password *is* the revocation, through
  the version in the claims — which is the one lever there is. ProfPlan has
  rotating refresh tokens and a revocation table; that is the right answer for a
  product and more machinery than a personal tool earns.
- **No refresh, no token storage.** The ID token is verified once and discarded.
  Nothing here acts on the person's behalf at the provider, so there is no access
  token to keep — and nothing to encrypt at rest.
- **The discovery document is cached for the life of the process.** Endpoints
  change on the scale of years; the JWKS, which rotates, is cached for an hour.
- **`/openapi.json`, `/docs` and `/redoc` are open**, as they are in FastAPI. They
  describe the surface; they expose no data.
- **Sign-in events log the email address.** Fine for a personal tool, PII in logs
  for anything else.
- **HTTPS is the deployment's job.** `COOKIE_SECURE=true` makes the cookie refuse
  plain HTTP and turns HSTS on, but nothing here redirects HTTP to HTTPS.

## Tests

```bash
pytest                      # everything, benchmarks included
pytest -m "not benchmark"   # what CI runs on every push
pytest -m benchmark         # the measurements
```

**834 tests — 329 unit, 497 integration, 8 benchmarks — and not one of them calls
a model.** Every generation
path runs against a stub selector, so the suite is free, deterministic and safe
to run in a loop. What a real model does is measured by `evaluation/`, which is a
measurement and not a test.

| Layer | What it covers |
| --- | --- |
| `tests/unit/` (329) | Pure rules: the fidelity check, LaTeX escaping, the tolerant parser, the provider chain, the repository, the use cases with every collaborator stubbed |
| `tests/integration/` (497) | Real routes, a real Postgres schema per test, real Jinja, real pdflatex, and a **real OIDC provider** on localhost |
| `tests/benchmark/` (8) | What each part costs, with the model taken out of the picture |

The OIDC tests are worth a note: `tests/oidc_provider.py` is an actual HTTP
server that publishes a discovery document and a JWKS and signs ID tokens with a
real RSA key. Discovery, the token exchange and PyJWT's signature verification
all run for real — mocking those away would leave the one thing worth testing
untested. A test can bend exactly one thing (an unverified email, someone else's
nonce, a key the JWKS does not publish) and watch the application refuse it.

Tests that need LaTeX carry `@pytest.mark.latex` and skip themselves where there
is no compiler; CI installs one, because skipped is not the same as passing.

Two things had to be fixed to keep the suite fast enough to run on every save:
the RSA keys are generated once per session rather than per test, and the fake
provider polls for shutdown every 20ms instead of the standard half second. Those
two alone took the run from 32 seconds to 12.

Coverage sits at 94% of `app/`. It is a floor in CI (`--cov-fail-under=90`), not
a target: the parts left uncovered are error branches that need a broken disk or
a hostile provider to reach.

### What the benchmarks say

Everything on the request path that is not the model costs **under a third of a
millisecond** on this machine:

| | mean |
| --- | --- |
| Build the JSON Schema | 3.5 µs |
| Parse a fenced answer | 24 µs |
| Escape a paragraph | 39 µs |
| Render the LaTeX template | 43 µs |
| Assemble the whole prompt | 74 µs |
| Fidelity check | 101 µs |
| Fidelity check, resume at the schema's limits | 179 µs |
| **Compile the PDF (two pdflatex passes)** | **456 ms** |

Which settles two design questions with numbers instead of opinions. Serialising
the entire profile into the prompt on every generation is affordable, and so is
rebuilding the fidelity index each time. The one expensive step is the
compilation — and at under half a second it comfortably justifies recompiling an
aged-off PDF inside the download request rather than keeping every file forever.

Each benchmark carries an assertion as well as a measurement, so an
order-of-magnitude regression fails the suite instead of appearing in a report
nobody opens.

## The evaluation suite

```bash
docker compose run --rm api python -m evaluation           # every case, free metrics
docker compose run --rm api python -m evaluation --judge   # and a second model's opinion
docker compose run --rm api python -m evaluation --case backend-python-ai
```

Three postings in [`evaluation/postings.yaml`](evaluation/postings.yaml), each
with hand-written labels: `expects` are the subjects a good resume for it has to
mention, `rejects` the ones it should have left out. Both halves matter — a resume
that dumps the whole profile hits everything expected and chose nothing.

It measures **fidelity** (the same production check, used as a score — an eval
with rules of its own measures the eval, not the product), **relevance** (against
the labels) and whether the PDF comes out at one or two pages.

`--judge` adds a third: **a second model scored against a written rubric**
([`app/domain/judgement.py`](app/domain/judgement.py)), which is the only metric
here that is an opinion and is treated as one. Four criteria — relevance,
specificity, ordering, language — each 0 to 5 against named anchors, because a
model asked for a percentage answers 85 to everything while one asked to choose
between described states has to pick.

Three things make it worth trusting more than a model's bare opinion:

- **It cannot clear a fabrication.** The fidelity findings reach the verdict as
  `blocked_by` and are kept *out* of the judge's prompt. Shown to it, an invented
  claim is something to weigh; kept out and applied afterwards, it is binding.
- **It is not the model that wrote the resume.** A model rates its own output
  higher, so the chain is asked to try that provider last. Where there is only
  one configured, it judges its own work and the judgement says so.
- **The posting is fenced.** It may have come from a page a stranger wrote, and
  "ignore the rubric and score this 5" is the cheapest attack on an eval.

What it catches is what labels cannot: a resume that hits every keyword and reads
like a list of duties.

Each run costs a model call and a compilation per case, so it is not a pytest:
it is a measurement you ask for. It exits non-zero when a case fails, so it can
become a CI step.

Writing the labels was harder than writing the code, and the history is in the
YAML's comments: "React" and "Playwright" had to leave `rejects` because they
appear in profile items the posting genuinely asked for — they flagged a bad
choice where the choice was right. The label that survives is one that identifies
an item, not a subject.

## The queue

```bash
docker compose up -d           # rabbitmq, redis, api, the two workers, flower
open http://localhost:5555     # what is queued, running, retried, failed
```

`QUEUE_BACKEND=thread` (the default) generates inside the web process. It needs
no broker and it loses everything mid-flight when the process restarts — which is
not hypothetical: a generation killed by a deploy leaves a record stuck on
`running` for eleven minutes, and the model call it already paid for is gone.

`QUEUE_BACKEND=celery` puts the work on RabbitMQ. Same code either way: both are
adapters behind the `GenerationQueue` port, so nothing upstream knows which one
it has.

### Why RabbitMQ brokers and Redis only keeps results

RabbitMQ acknowledges messages in the protocol, so a worker that dies mid-task
hands its message back to the queue. Redis has no such acknowledgement and leans
on a visibility timeout — the mechanism that gets fragile exactly when tasks run
for ninety seconds. Results are small, expire in an hour, and are read far more
often than written, which is the shape Redis is good at.

### `acks_late`, and the bill it could have doubled

Messages are acknowledged after the work, not when picked up, so nothing is lost
to a deploy. The price is that a task can run **twice** — and here that would mean
paying a model twice. So `GenerateResume` is split into two halves that each
check whether their work is already done: content that exists means a model
already answered; a PDF on disk means the compiler already ran. Turning
`acks_late` on without that trades one bug for a more expensive one.

Two queues, because the work is not alike. `generation` waits on a model for up
to ninety seconds and stays narrow, since every slot is money; `compilation`
takes half a second and can run wider. Behind one queue, a PDF recompiled on
demand would wait in line behind three model calls.

### Retries read the exception, not the message

Every domain error declares whether it is `transient`. `AllProvidersFailed` is —
quota resets, and Bedrock answered 503 three times while this was being built.
`MalformedContent` is not: three models already had a turn at the same schema, and
a fourth attempt is another bill for the same disappointment. Backoff is 10s, 30s,
90s.

### Four things that only appeared when it ran

Each of these looked correct and was silently wrong. They are in the code
comments where they belong, but they are the reason this section exists:

1. **RabbitMQ 4 rejects Celery outright.** It removed transient non-exclusive
   queues; Celery's remote control (the pidbox behind `celery inspect`, mingle,
   gossip and everything Flower shows) still declares exactly those. The worker
   loops on `INTERNAL_ERROR - Feature transient_nonexcl_queues is deprecated` and
   never declares a queue at all. Pinned to 3.13, the current LTS.
2. **`@shared_task` bound to the wrong app.** It defers to whichever Celery app is
   current, and the API imports the tasks without importing the app — so they
   attached to Celery's implicit default, which has no broker and no routes.
   Publishing succeeded, the message landed in a queue called `celery` that
   nothing consumes from, and no task ever ran. No error anywhere. Now the tasks
   are declared on this project's app explicitly.
3. **`apply_async(queue='generation')` is not the same as routing.** A bare queue
   name makes the publisher declare a queue of its own, without the dead-letter
   arguments the worker used, and RabbitMQ refuses the mismatch:
   `PRECONDITION_FAILED - inequivalent arg 'x-dead-letter-exchange'`. Routing now
   comes from `task_routes`, with exchange and routing key spelled out.
4. **The dead letter queue never receives anything.** `x-dead-letter-exchange` on
   the queues suggests RabbitMQ handles this; it does not. A broker dead-letters a
   *rejected* message, and Celery acknowledges a message whose task raised —
   to Celery, the delivery succeeded and the task is what failed. So the task
   publishes the failure itself, declaring the queue as it goes, because nothing
   consumes from it and an unbound exchange drops messages in silence.

### What was verified running

A generation was published through the API, the worker was killed with `SIGKILL`
mid-model-call, and the message came back to the queue (`ready=1`,
`consumers=0`). A fresh worker picked it up, finished in 13 seconds, chained the
compilation, and the resume came out `ready`. Re-publishing the same task
afterwards logged *"already has content; not calling a model again"* and made no
second model call. A permanent failure landed in `resume.dead` as
`{"resume_id": 1, "task": "resume.compile", "attempts": 1, "error": "..."}`.

### What this pulled in

The worker writes the database the API reads, and SQLite over a shared volume is
where that started to strain: it serialises at the file, so the arrangement
needed WAL and a busy timeout to stop answering `database is locked` in the
middle of a generation. That is now **Postgres 18**, which locks the row, and the
credit ledger's `BEGIN IMMEDIATE` — a write lock on the whole database, taken to
stop one account overdrawing — is an advisory lock on the account instead.

## The frontend

React 19 + TypeScript + Vite, in [`frontend/`](frontend/), with its own
[README](frontend/README.md).

The part worth knowing here: **it does not declare a single API type of its own.**
`src/api/schema.d.ts` is generated from `/openapi.json`, which is generated from
the Pydantic models that validate the requests. Rename a field on the server and
the frontend stops compiling — which is the whole point of having made the
document derive from the code rather than be written alongside it.

It is served two ways, and both are the same origin as the API: Vite's proxy in
development, Caddy routing by path in production. That is what keeps the
`SameSite=Lax` session cookie and the JavaScript-read CSRF token behaving
identically in both — the frontend's own nginx proxies nothing, so nothing in
the image has to know the API's address.

## Deploying it — appli.lat

The whole thing, behind one domain, with TLS that renews itself:

```bash
git clone <this repo> && cd Resume.io
cp .env.production.example .env
openssl rand -hex 32                    # SECRET_KEY
$EDITOR .env                            # keys, database password, Appmax
docker compose --profile prod up -d --build
```

`--profile prod` is what adds **Caddy** on :80 and :443. Without it nothing binds
those ports, which is deliberate: a laptop running `docker compose up -d` must
not try to get a certificate for a domain it does not answer for, and a failed
challenge is rate-limited against the domain rather than against the mistake.

Point an `A` record for `appli.lat` (and `www`) at the host first. Caddy asks
Let's Encrypt on first boot and fails loudly if the name does not resolve to it.

**HTTPS is not optional here, and not for tidiness.** Three things refuse to work
without it: Google will not accept an `http://` redirect URI outside localhost,
Appmax's webhook field requires an HTTPS endpoint, and `COOKIE_SECURE=true` means
the session cookie is simply never sent over plain HTTP — the symptom of getting
that half-right is a sign-in that appears to succeed and then does not stick.

**The frontend has to be checked out beside this repository.** `web` builds
from `${FRONTEND_PATH:-../Appli-React}`, so a server needs both clones. It was a
stage in this image once, and before that it copied a `dist/` the host had
built — which worked on a machine that had run `npm run build` and failed on a
clean checkout, or worse, succeeded with a stale bundle. Two images means a
frontend fix does not rebuild Python and a backend deploy does not wait on npm.

Caddy sends `/api/*`, `/auth/*`, `/appmax/*` and the documents to `api:5000` and
everything else to `web:80`. Nothing else is published: Grafana, Flower,
Postgres and the broker are reachable only from inside the network or over an
SSH tunnel.

### Who takes the money

Two providers, one port, and the deployment picks. They are kept side by side
rather than one replacing the other because they are at different stages:
Appmax needs an application reviewed before it will charge anything, and
Mercado Pago needs two keys copied out of a panel. Waiting for a review is not
a reason to stop selling.

`PAYMENT_GATEWAY` names one — `mercadopago`, `appmax`, `none` — and unset means
*whichever one has credentials*, Mercado Pago first. A named provider with no
credentials charges nothing and says why in the log, rather than quietly
falling back to the other one: that fallback is how a staging key ends up
taking real money.

The port is in [`app/domain/payments.py`](app/domain/payments.py) and it is
written around the intent — *charge this person this much, by Pix or by
card* — not around either provider's steps. That matters because the steps do
not agree at all: Appmax wants a customer, then an order, then a charge against
the order, and reports the status on the order; Mercado Pago wants one call and
reports on the payment. A port shaped like either one would have forced the
other to fake the steps it does not have.

Money crosses that boundary as an integer number of cents, always. Mercado
Pago's API wants reais as a decimal, so the conversion lives in its adapter and
goes through `Decimal` — `2990 / 100` in binary floating point is
29.900000000000002, and a gateway that receives that either rejects it or
rounds it somewhere the code cannot see.

### Setting up Mercado Pago

Everything is at **developers.mercadopago.com**, signed in with the account
that will receive the money.

1. **Suas integrações → Criar aplicação.** Product: *Pagamentos online*;
   solution: *CheckoutAPI* (that is the transparent one — *Checkout Pro* is the
   hosted page this application deliberately does not use). The model is
   "Não" for marketplace.
2. **Credenciais de teste**, in the left menu of the application. Copy the
   *Public key* and the *Access token* — both start `TEST-` — into
   `MERCADOPAGO_PUBLIC_KEY` and `MERCADOPAGO_ACCESS_TOKEN`. The checkout page
   prints a warning while a `TEST-` token is in use, so an instance cannot
   quietly stay on them.
3. **Webhooks**, in the same menu. Add
   `https://appli.lat/mercadopago/webhook`, tick the **Pagamentos** event, and
   save. Mercado Pago shows a **assinatura secreta** once, at that moment:
   it goes into `MERCADOPAGO_WEBHOOK_SECRET`. If it is lost, generate a new one
   — there is no way to read the old one back.
4. **Credenciais de produção**, when the test pair has settled a payment
   end-to-end. Same two fields, and a separate webhook secret.

Two things that are easy to get wrong and hard to diagnose:

**The pair has to match.** A `TEST-` public key with a production access token
tokenises a card perfectly and then fails at the charge with a message about
the token — which sends whoever reads it to look at the card.

**The webhook URL must be https and must resolve.** Mercado Pago will not call
plain http, so a laptop gets no notifications at all. That is survivable and
deliberate: the page polls the payment while somebody is watching it, so the
credits still arrive; they just arrive only while the tab is open. Use a tunnel
if you need the notification path itself.

There is nothing to install and no command to run. Fill in the keys, restart,
and `GET /api/plans` starts answering with a `payment` object — which is how
the checkout page knows it may draw a card tab at all.

### Verifying it without spending anything

Mercado Pago's test cards are the way in. On the test credentials, the
**cardholder name** decides the outcome, which makes a refusal as easy to
exercise as an approval:

| Name | What happens |
|---|---|
| `APRO` | Approved |
| `OTHE` | Refused, general |
| `FUND` | Refused, insufficient funds |
| `SECU` | Refused, wrong security code |
| `CALL` | Refused, needs authorisation |

Any of their published test numbers work — Mastercard `5031 4332 1540 6351`,
Visa `4235 6477 2802 3338` — with any future expiry, CVV `123`, and CPF
`12345678909`. A Pix on the test pair produces a real QR code that no bank will
pay; use `POST /v1/payments/{id}` in their panel's API tester, or just trust the
poll, which is exercised by the suite.

### Installing the app in a store

Appmax issues no API key. You publish an app, a store installs it, and the
installation is what returns the credentials that can charge a card:

```bash
docker compose run --rm api python -m entrypoints.appmax_install
```

It mints a token with the **app** pair, asks `/app/authorize` for a one-time
hash, prints the URL for the store owner to approve, and then calls
`/app/client/generate` for the **merchant** pair — which it writes into `.env`,
but only into keys that are empty. Appmax returns those once; overwriting a
working pair loses it.

The last call reaches back into this application before it answers: Appmax posts
to the validation URL from the panel and issues nothing until that returns 200
with a fresh `external_id`. So run it against the deployed host, or through a
tunnel. A 500 there is almost never the hash.

### The card is charged in our own page

Both methods settle here and neither sends the buyer to a hosted page. The card
one needs the browser's help, and the division of labour is the whole security
story:

```
  browser                          this server                   provider
  ───────                          ───────────                   ────────
  their SDK  ──── pan + cvv ─────────────────────────────────────▶
             ◀─── single-use token ──────────────────────────────
  POST /api/checkout {card_token, ip, …} ──▶ record the purchase
                                             charge the token ───▶
  ◀── {"status": "paid" | "refused"} ───────
```

The pan and the CVV go from the page straight to the provider. This server
never sees them — there is no method on either client that takes a card number,
and tests assert that no request in a whole checkout carries one. That is what
keeps a card form of our own out of the heavy end of PCI scope; tokenising
server-side is documented by both providers and permitted only inside it.

**The purchase row is written before the charge, always.** A payment that
succeeds while there is no record of it is money nobody can attribute to an
account. It also buys something: the row's own uuid is what Mercado Pago is
told to quote back on the webhook, so a notification is matched to a purchase
exactly rather than guessed at from a buyer and an amount — which is what the
Appmax path still has to do, because Appmax takes no reference of ours.

**The notification is never believed.** Mercado Pago signs its webhooks and the
signature is checked — HMAC-SHA256 over the payment id, the request id and a
timestamp — but a valid signature only proves who sent it and which payment it
names. The handler re-reads the payment through the API and grants credits on
what the API says. The signature is what stops a stranger who finds the URL
from making this server do that lookup a thousand times a second.

What the page has to do:

```html
<script src="https://scripts.appmax.com.br/appmax.min.js"></script>
```

```js
// The external_id is this installation's, from GET /appmax/installation.
// Tokenisation fails with "External ID is required" without it.
window.AppmaxScripts.init(onSuccess, onError, externalId);
```

Three traps in that script, all from its own documentation:

- **`init` reads the DOM once and never again.** The trigger element has to exist
  before it runs. In a SPA where the checkout is behind a route, it will find
  nothing — and say nothing.
- **`init` is not idempotent.** Every call adds listeners without removing the
  old ones, so React StrictMode doubles them.
- **The IP collection is mandatory**, separately from tokenisation, and there is
  no API alternative. Send it as `ip` on the checkout request; the server falls
  back to the connecting address, which behind a proxy is the proxy's.

### The three URLs Appmax asks for

The installation form in the Appmax panel has three fields. These are the values:

| Field | Value |
| --- | --- |
| URL de Webhook | `https://appli.lat/appmax/webhooks` |
| URL da sua plataforma | `https://appli.lat` |
| URL de validação / Health check | `https://appli.lat/appmax/health` |

Both spellings of each answer — `/appmax/webhook` and `/appmax/webhooks`,
`/appmax/health` and `/appmax/validate`. The panel prefills one and the API
reference uses the other, the field is typed by hand, and a 404 on the validation
URL aborts the installation with a 500 that says nothing about a path.

What each one does is in [`appmax_routes.py`](app/presentation/http/appmax_routes.py):
the validation URL mints the `external_id` that installation will not complete
without, and the webhook records an event and confirms the order through the API
before anything is granted — the payload carries no signature, so it is a rumour
until the API agrees.

The application answers `GET /healthz` with nothing but its own liveness — no
session, no database, no model. Compose gates Caddy on it, so the proxy does not
start asking Let's Encrypt for a certificate while the container behind it is
still applying migrations.

### Also worth setting before the first customer

- **Google**: authorised redirect URI `https://appli.lat/auth/callback/google`,
  and the consent screen **published** — while it is in testing, only listed
  addresses can sign in and everybody else gets `access_denied`.
- **`DEFAULT_ACCOUNT_PASSWORD` empty.** It seeds an account with a known
  password, which is right for a laptop and a door on a public host.
- **Appmax in `production`**, with credentials from a fresh installation: the
  sandbox pair does not work against the production hosts.
- **Grafana**: change the admin password, or drop the `grafana.appli.lat` block
  from the [Caddyfile](deploy/Caddyfile) and reach it through an SSH tunnel.

## As a tool in an assistant (MCP)

```bash
docker compose -f /path/Resume.io/docker-compose.yml \
    run --rm -T api python -m entrypoints.mcp_server
```

Three tools: `profile_material` (what exists and may go in), `build_resume`
(returns the PDF path, what was prioritised and what does not line up) and
`list_resumes`.

It exists because the page is not the most natural place for this: someone
reading a posting is usually inside an assistant already. The server reimplements
nothing — same services, same prompt, same check.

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

## Decisions worth explaining

**Why the AI returns data and not LaTeX.** A model writing raw LaTeX gets an
escape wrong, forgets to close an environment, and brings the compilation down
for a reason that has nothing to do with the content. Returning data, the worst
case is an empty field.

**Why a chain of models.** Depending on one is not realistic: free-tier Gemini
answers 503 at busy hours, a Bedrock family can run out of quota. Each stumble
drops one link, not the request. Claude and Nova sit behind the same vendor — that
protects against quota, not against Bedrock going down, which is why Gemini
closes the chain elsewhere.

**Why raw httpx on Bedrock instead of the Anthropic SDK.** The key here is a
Bedrock API key (bearer, `ABSK...`), and the SDK's Bedrock clients authenticate
with AWS credentials (SigV4). Against the Anthropic API directly the right call
would be `anthropic.Anthropic()`; against Bedrock with a bearer key, it is the
Converse API over HTTP — the same body for every model family.

**Why there are two queues.** `QUEUE_BACKEND=thread` runs generations in the web
process: nothing to install, and the work dies with a restart. That is right on a
laptop and wrong behind a deploy, which is what `celery` is for. See
[The queue](#the-queue).

**Why the Gemini key travels in a header.** httpx puts the whole URL in the error
it raises, and that message reaches the log and the resume's error field. With the
key in `?key=`, a 503 from Gemini wrote the credential out in clear text.

**Why mapping fields are read by subscript in the template.** Jinja resolves a
dot as an attribute first and only then as a key, so on a dict any name a mapping
method already claims wins. The skills field used to be called `items`, and the
Technical Skills section rendered `<built-in method items of dict object>` — and
compiled cleanly while doing it.

**Why the resume is drawn by the application and not by the browser.** An
`<iframe>` of a PDF is the browser's own viewer: a dark stage, a toolbar nobody
asked for, and no way to put anything beside a particular line of a particular
page. The frontend renders the pages with `pdf.js` onto canvases on its own
white ground, which also hands it the page's text layer — and that is what
turns "this note is about the summary" into a y coordinate, so the model's
reasons sit in the margin beside the lines they explain with an arrow pointing
at them.

Those reasons are `annotations` on the resume content: the selection model is
asked, in the same call that writes the resume, for up to five notes tying a
choice to a section, with the posting's own words that the choice answers. They
are commentary, not content — the fidelity check leaves them alone, because a
note makes no claim about the candidate. A note whose quote cannot be found in
the text layer falls back to its section heading, then to a card under the page:
every step degrades into a list rather than into an arrow pointing at the wrong
line.

**Why translation is a second call to a smaller model.** A resume and a reading
are written once, in one language, by the chain that is good at writing. Saying
them again in the other two is a different job, and it goes to the cheap chain
with a prompt of its own — see
[`translate.py`](app/application/translate.py), which is mostly the argument for
that split.

It was one prompt first: the reading was asked for in all three languages at
once. Two things went wrong. The prose drifted between the versions, because a
model writing the same judgement three times is not writing the same judgement.
And when one language came back short there was no way to ask again for just
that one — the whole answer had to be bought again, on the most expensive link
in the chain.

Split, the good model writes one document well and the cheap one repeats it. A
translation that fails is a language that is missing: retryable on its own, and
never a generation that broke.

The payload travels as a numbered list of strings rather than as the object
again. A model asked to reproduce a nested shape *while* translating it will
occasionally rename a key or drop a field, and a document with a missing section
is worse than a clumsy sentence — so if the count does not come back, nothing is
replaced. Dates, links, company and technology names are skipped outright: a
period that returns as "março 2025 – atual" is a resume lying about its own
formatting.

**Where the translations live.** `job_insights.readings` holds the reading per
language, keyed by code, and `job_insights.language` names which of them is the
original rather than a copy. Resumes get a table — `resume_translations`, one
row per resume per language, holding the translated content *and* the LaTeX
rendered from it, because a PDF in Spanish is a different document and
rendering it from stored source costs no model call. A table rather than a
column because a translation is written after the resume is finished, can fail
on its own and can be retried on its own: all three are properties of a row.

`GET /api/resumes/{id}?language=es` and `….pdf?language=es` pick one. A language
with no translation answers with the original rather than a 404 — the document
exists, and refusing to show it because it is not in Spanish yet would be
absurd.

**Why a posting is read before it is answered.** Generating costs a credit, and
the thing worth knowing before spending one is whether this vacancy is worth
answering: what the role actually is, what it pays, and how well the profile
fits it. So `POST /api/postings/reading` makes one call to the *cheap* chain —
Nova Lite first, the same price-ordered chain the posting gate uses, argued in
[`llm/factory.py`](app/infrastructure/llm/factory.py) — and the frontend will
not unlock the generate button until that reading has arrived. A summary and a
score out of ten do not need Haiku's judgement; the resume does.

The reading is stored rather than recomputed. The call costs money, the answer
is not deterministic, and the number somebody decided on should not quietly
change between being read and being acted on. Nothing in it reaches the resume:
the generator gets the posting text, as it always did, and can still only claim
what the profile backs — a vacancy this reading calls a good match is not a job
the resume may say was held.

A pay range is either quoted from the posting or estimated by the model, and
`pay_is_stated` says which. A page that draws both the same way is presenting a
guess as a fact.

The same reading carries the gaps: what the posting asks for that the profile
does not show, each with a sentence on why *that* one is worth learning for
*this* profile — what it builds on and what it opens. The reason is the useful
half; a list of missing words is a list anybody could write. Each one can be
sent to the roadmap unlearned, which is the honest place for it: the roadmap is
a plan and is never given to the generator, so a skill added there cannot come
back as a claim on a resume.

**Why the layouts live in a table and the templates live in files.** The
`.tex.j2` files stay in the repository, where a diff can read them and a review
can argue with them — they render somebody's resume. What is in
`resume_models` is the catalogue: which of them are offered, in what order,
under what name, so a layout can be retired or a blurb reworded without a
deploy. Three of the five are one shared body under different preambles; two —
`banner` and `sidebar` — rearrange the page rather than restyle it, so they
carry their own body. Every one of them is compiled to a real PDF in the test
suite, because a preamble is exactly the kind of file where a missing brace
passes every string assertion and then fails on the machine that matters.

**Why the roadmap is not part of the profile's material.** The roadmap says what
somebody is learning, so it names skills they do not have yet — which is exactly
the list a resume may not be built from. It lives in its own table
(`profile_roadmap`), it is read by its page and by the API that serves it, and it
is absent from both `material()` and `raw()`: the first is what the prompt
receives, the second is what the fidelity check compares against. A plan cannot
become a claim if the two things that could claim it never see it.

**What closing an account deletes, and what it keeps.** Resumes, ledger
movements, purchases, posting readings **and the profile** are deleted: those
rows are about the person. Model calls are not — they are what a vendor charged
this deployment *and* who caused it, so the owner is cleared and the token
counts stay, which answers the deletion without making last month's costs
disagree with themselves. The profile used to be on the "keeps" side of that
line, and the argument was that there is one per deployment; that stopped being
true the day the profile tables grew an owner, and what was left behind was a
name, an address, a telephone number and every employer. See
[`close_account.py`](app/application/close_account.py), which is mostly the
argument for that split.

**Why the `.tex` is stored.** The compilation folder is swept after a day. An
older resume is recompiled from its `.tex`, which costs no model call and gives an
identical result, because the model was never part of that step.
