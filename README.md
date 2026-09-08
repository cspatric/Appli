# Resume Builder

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

```
posting  ->  GraphContentSelector   a LangGraph state machine:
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

Grafana on **:3000**, no login, three dashboards provisioned from files in
[`observability/`](observability/) — a dashboard is a diff in a pull request
here, not something somebody clicked together.

| | |
|---|---|
| **Requests & models** | Rates, error rate, latency percentiles per route, model latency by provider, and the retry rate of the selection graph |
| **Traces** | One request span by span, with TraceQL. `{name="resume.select" && span.graph.attempts > 1}` finds the generations the fidelity check rejected |
| **Billing & profit** | Cost per model, cost per account, revenue against cost, and margin — read from Postgres |

### Three stores, because the questions are three shapes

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

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,mcp]"
cp .env.example .env        # then fill in the keys
.venv/bin/flask --app wsgi run --debug
```

And the frontend, in a second terminal:

```bash
cd frontend && npm install && npm run dev     # http://localhost:5173
```

Vite proxies `/api` and `/auth` back to Flask, so the browser sees one origin and
the session cookie behaves exactly as it will in production. For a single-origin
deployment, `npm run build` once — Flask then serves the bundle at `/` and the
dev server is not needed at all.

In production:

```bash
.venv/bin/gunicorn wsgi:app --workers 2 --timeout 120
```

LaTeX has to exist on the machine: `tectonic` (a single binary that fetches the
packages it needs) or `pdflatex` (`apt install texlive-latex-recommended`).
Without either, content is still chosen and the `.tex` is stored — the page says
so up front.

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
    └── mcp/             (the server itself is mcp_server.py at the root)

frontend/                React 19 + TypeScript, typed from the OpenAPI document
evaluation/              The suite that measures the generator
templates/               resume.tex.j2 and the server-rendered sign-in page
profile.yaml             The source of truth
```

Dependencies point inward. `domain` defines the interfaces and everyone else
implements or consumes them.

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
| `GET /api/profile` | What the profile holds and may enter a resume. |
| `POST /api/resumes` | Records the request, returns the id. Generates nothing. |
| `GET /api/resumes` | Past generations, newest first. |
| `GET /api/resumes/{id}/state` | `running` / `ready` / `failed`. |
| `GET /api/resumes/{id}` | The whole generation: posting, content, `.tex`. |
| `GET /api/resumes/{id}.pdf` | The PDF, recompiling if it has aged off disk. |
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

### What this does not have

Worth knowing before putting it on the internet:

- **No server-side session revocation.** Signing out clears the cookie; it does
  not invalidate one already copied. `SESSION_DAYS` (7 by default) is the only
  thing bounding that window. ProfPlan has rotating refresh tokens and a
  revocation table; that is the right answer for a product and more machinery
  than a personal tool earns.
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

**193 tests — 106 unit, 79 integration, 8 benchmarks — in about 12 seconds, and
not one of them calls a model.** Every generation
path runs against a stub selector, so the suite is free, deterministic and safe
to run in a loop. What a real model does is measured by `evaluation/`, which is a
measurement and not a test.

| Layer | What it covers |
| --- | --- |
| `tests/unit/` (106) | Pure rules: the fidelity check, LaTeX escaping, the tolerant parser, the provider chain, the repository, the use cases with every collaborator stubbed |
| `tests/integration/` | Real routes, a real Postgres schema per test, real Jinja, real pdflatex, and a **real OIDC provider** on localhost |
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
.venv/bin/python -m evaluation                       # every case
.venv/bin/python -m evaluation --case backend-python-ai
```

Three postings in [`evaluation/postings.yaml`](evaluation/postings.yaml), each
with hand-written labels: `expects` are the subjects a good resume for it has to
mention, `rejects` the ones it should have left out. Both halves matter — a resume
that dumps the whole profile hits everything expected and chose nothing.

It measures **fidelity** (the same production check, used as a score — an eval
with rules of its own measures the eval, not the product), **relevance** (against
the labels) and whether the PDF comes out at one or two pages.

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
docker compose up -d           # rabbitmq, redis, api, worker, flower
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
development, Flask serving `frontend/dist` in production. That is what keeps the
`SameSite=Lax` session cookie and the JavaScript-read CSRF token behaving
identically in both.

## As a tool in an assistant (MCP)

```bash
/path/Resume.io/.venv/bin/python \
    /path/Resume.io/mcp_server.py
```

Three tools: `profile_material` (what exists and may go in), `build_resume`
(returns the PDF path, what was prioritised and what does not line up) and
`list_resumes`.

It exists because the page is not the most natural place for this: someone
reading a posting is usually inside an assistant already. The server reimplements
nothing — same services, same prompt, same check.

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

**Why the `.tex` is stored.** The compilation folder is swept after a day. An
older resume is recompiled from its `.tex`, which costs no model call and gives an
identical result, because the model was never part of that step.
