<h1 align="center">Appli</h1>

<p align="center">
  <b>Paste a job posting, get a resume PDF built for it.</b><br>
  The model chooses the content. The server owns the format.
</p>

<p align="center">
  <img src="docs/img/pipeline.gif" alt="The seven steps of one generation, highlighted in turn: classify, retrieve, read, write, verify, render, compile. A failed verify sends the findings back to write once." width="100%">
</p>

Give Appli a link to a job posting, or paste its text. It reads the posting, ranks
what is in your profile against it, writes a one-page resume in Portuguese, English
or Spanish, checks every claim against the profile and compiles the PDF. It runs at
[appli.lat](https://appli.lat).

Two guarantees hold up everything else:

| Guarantee | How it is kept |
| --- | --- |
| **The PDF cannot break.** | The model never writes LaTeX. It returns a JSON object whose shape is enforced by a JSON Schema, and one template owned by the server turns it into a `.tex`. |
| **The resume cannot invent experience.** | Only what is in the profile can appear, and that is *verified* by deterministic code on every generation, not merely requested in the prompt. |

There are three ways in: the web page ([Appli-React](https://github.com/cspatric/Appli-React)),
the HTTP API (OpenAPI at `/docs`), and an [MCP server](#as-an-mcp-server) so an
assistant can build a resume from inside a conversation.

## How it works

One generation is a [LangGraph](https://langchain-ai.github.io/langgraph/) state machine with
five nodes and one retry edge: `classify` (is it a posting at all?), `retrieve`, `read` (how well
does the profile fit, and what is missing?), `write`, and `verify`. Three of them call a text model,
`retrieve` calls an embedding model and `verify` is plain code. Compiling the PDF happens outside the graph on purpose, which is what lets the
queue redeliver a task without paying for the same model call twice. Node by node:
[docs/generation.md](docs/generation.md), and in Portuguese
[docs/selection-graph.md](docs/selection-graph.md).

### The vector map

<p align="center">
  <img src="docs/img/vector-search.gif" alt="Profile records scatter, then cluster by meaning in a 3D embedding space; the posting lands among them and its nearest neighbours are picked one by one." width="100%">
</p>

The whole profile used to go into every prompt. Now each record becomes a point, and the
posting is placed among them.

- **Multilingual, one index.** A posting arrives in whichever language the company wrote it in, and the
  profile is stored in three. Chunks are built from the English rendering only and embedded with
  Cohere's multilingual model (Titan behind it), so a Portuguese posting still lands next to English records.
- **A match is an id, never text.** Retrieval cannot paraphrase a company name on its way into the prompt, and
  the fidelity check still compares against the untouched profile.
- **It ranks; it never has the last word.** Reordering is lossless, so it always happens. Trimming drops
  records, so it only happens above a floor of six per section.
- **It is optional.** No Pinecone key and the vectors stay in-process. No Bedrock key and the whole profile
  goes into the prompt, as it did before retrieval existed.

More in [docs/retrieval.md](docs/retrieval.md).

### The models

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
flowchart LR
    subgraph W["Writing the resume: ordered by quality"]
        direction LR
        C1["Claude<br/>Sonnet 4.5"] -- "503, quota, 403" --> N1["Nova Lite"] -- "fails" --> G1["Gemini<br/>Flash-Lite"]
    end
    subgraph G["Is this a posting? Ordered by price"]
        direction LR
        N2["Nova Lite"] --> G2["Gemini<br/>Flash-Lite"] --> C2["Claude<br/>Haiku 4.5"]
    end
```

<sub>Defaults. The order and the models are configuration (`LLM_CHAIN`, `BEDROCK_*_MODEL`).</sub>

- **A chain, not a model.** Each stumble costs one link, not the request. Claude and Nova share a vendor, which
  protects against quota; Gemini closes the chain elsewhere, which protects against the vendor being down.
- **The shape is not in the prompt.** On Bedrock it is the input of a tool the model is forced to call; on Gemini it
  is `responseSchema`. What comes back is already an object, not an answer inside a code fence.
- **The cheap question comes first.** Deciding whether text is a posting does not need the model that writes the
  resume, so it gets its own price-ordered chain, and a refusal costs no embedding either. The gate
  *fails open* (text somebody pasted is text they were looking at); the link importer *fails closed*
  (nothing vouches for what a browser found at an address).

Why each of these is the way it is: [docs/decisions.md](docs/decisions.md).

### Slow work stays off the request path

`POST /api/resumes` records the request and returns an id. With `QUEUE_BACKEND=celery` (what the compose file runs) the generation
runs on a Celery worker behind RabbitMQ and the PDF on a second one, because a model call can take ninety seconds and a compile half of
one. Messages are acknowledged after the work, so a deploy loses nothing, and the use case is split into two idempotent
halves so a redelivery never buys the same answer twice. See [docs/queue.md](docs/queue.md).

## Architecture

<p align="center">
  <img src="docs/img/architecture.svg" alt="Four layers: presentation, application, domain, infrastructure. Dependencies point inward." width="100%">
</p>

Dependencies point inward, and that is **checked rather than trusted**: an architecture test fails the build if the
domain imports outward or if anything but the composition root names a concrete adapter.

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
flowchart TB
    WEB["Web page<br/>Appli-React"] -- HTTP --> API["API<br/>Flask + gunicorn"]
    ASSIST["Assistant"] -- MCP --> MCP["MCP server"]
    API -- publish --> MQ[("RabbitMQ")]
    MQ --> WORK["Celery workers<br/>generation, compilation"]
    API --> PG[("Postgres")]
    MCP --> PG
    WORK --> PG
    API --> LLM["Bedrock, Gemini"]
    WORK --> LLM
    WORK --> VEC[("Pinecone<br/>one namespace per account")]
    WORK --> TEX["LaTeX"]
```

Postgres holds the profile, the resumes, the credit ledger and the model bill. Prometheus, Loki, Tempo and Grafana
come in the same compose file ([docs/observability.md](docs/observability.md)).

## Quick start

Everything runs in containers, tests included. The frontend is its own repository and has to sit beside this one.

```bash
git clone git@github.com:cspatric/Appli.git
git clone git@github.com:cspatric/Appli-React.git
cd Appli

cp .env.example .env        # then fill in the keys (see below)
docker compose up -d        # API :5000, web :8080, Grafana :3000, Flower :5555
```

The database builds itself: the application runs `alembic upgrade head` when it starts.

| You need | For |
| --- | --- |
| `BEDROCK_API_KEY` and/or `GEMINI_API_KEY` | The models. With neither, nothing can be generated. |
| `SECRET_KEY` | Session signing. `openssl rand -hex 32`. |
| `OIDC_GOOGLE_CLIENT_ID` and `_SECRET` | Sign-in. Off until a provider has both. |
| `PINECONE_API_KEY` | Optional. Without it the vectors stay in-process. |

Every setting is documented inline in [`.env.example`](.env.example). Hot-reload development, the dev profile and
migrations are in [docs/development.md](docs/development.md); production in [docs/deploying.md](docs/deploying.md).

### As an MCP server

Point any MCP client at the stdio server by adding it to the client's server list:

```json
{
  "mcpServers": {
    "appli": {
      "command": "docker",
      "args": ["compose", "-f", "/path/to/Appli/docker-compose.yml",
               "run", "--rm", "-T", "api", "python", "-m", "entrypoints.mcp_server"]
    }
  }
}
```

Three tools: `profile_material` (what exists and may go in), `build_resume` (the PDF path, what was prioritised and what
does not line up) and `list_resumes`. It reimplements nothing: same services, same prompt, same check.

## Tests

```bash
docker compose --profile tools run --rm tests
```

About 1,400 tests, and **not one of them calls a model**: every generation path runs against a stub selector, so the
suite is free, deterministic and safe to run in a loop. Integration tests use a real Postgres schema per test, a real
`pdflatex`, and a real OIDC provider on localhost. CI enforces a 90% coverage floor. What a real model does is measured
separately by the [evaluation suite](docs/testing.md#the-evaluation-suite).

## Documentation

| | |
| --- | --- |
| [How one generation runs](docs/generation.md) | The graph, node by node, and why `read` comes before `write` |
| [The agent graph (pt-BR)](docs/selection-graph.md) | The same graph with state, purposes and retry budget |
| [Retrieval](docs/retrieval.md) | Embeddings, chunks, ranking versus trimming |
| [Opening the link](docs/opening-links.md) | Headless Chromium, published metadata, the SSRF rules |
| [Architecture](docs/architecture.md) | Layout, the dependency rule, SOLID where it shows, identifiers |
| [API, sign-in and protection](docs/api-and-auth.md) | Routes, OIDC, CSRF, passwords, rate limiting |
| [The queue](docs/queue.md) | RabbitMQ, Redis, `acks_late`, retries, what only appeared when it ran |
| [Observability](docs/observability.md) | Four stores for four shapes of question |
| [Tests and evaluation](docs/testing.md) | Benchmarks and the labelled evaluation suite |
| [Running and developing](docs/development.md) | Compose profiles, hot reload, migrations |
| [Deploying and payments](docs/deploying.md) | appli.lat, Mercado Pago, Appmax |
| [Decisions worth explaining](docs/decisions.md) | The reasoning behind the choices above |

## Repositories

| | |
| --- | --- |
| **Appli** (this one) | Flask API, Celery workers, MCP server, the generation pipeline |
| [**Appli-React**](https://github.com/cspatric/Appli-React) | React 19 + TypeScript frontend. Its API types are generated from this repository's OpenAPI document |
