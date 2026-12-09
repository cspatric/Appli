# Observability

> Four stores, because the questions are four shapes.

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
flowchart LR
    APP["API and workers"] -->|"scrape /metrics, API only"| PROM[("Prometheus<br/>rates, latency")]
    APP -->|OTLP push| TEMPO[("Tempo<br/>traces, kept 2 days")]
    APP -->|JSON logs, via Promtail| LOKI[("Loki<br/>one line per request")]
    APP -->|rows| PG[("Postgres<br/>tokens and the bill")]
    PROM --> GRAF["Grafana<br/>four dashboards, provisioned from files"]
    TEMPO --> GRAF
    LOKI --> GRAF
    PG --> GRAF
```

```
docker compose up -d postgres prometheus tempo loki promtail grafana
```

Grafana on **:3000**, no login, four dashboards provisioned from files in
[`deploy/observability/`](../deploy/observability/) — a dashboard is a diff in a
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
is close, which rules out a whole category of guesses. Those timings were taken
when selection was one model call; `read` has since become a second one, ahead
of `write`.

And the cost per resume first came out at **6.6 cents of BRL** against the 28
the plan catalogue was priced against. That reading was wrong: the model that
writes the resume had no row in `model_prices`, so the dearest call read as
free. Priced, the same rows say about **23 cents** — close to the 28, not 4.3×
under it, so the headroom in `plans.py` is thin rather than generous. The
constant is left alone deliberately; see the note on it for why.

Two things it also exposed, which are in the code as comments rather than as
claims of perfection: `/api/profile` runs seven queries, one per section, and
the profile is re-embedded on every boot of every process.
