# How one generation runs

> The pipeline, node by node. The overview with pictures is in the [README](../README.md#how-it-works).

![The seven steps of one generation, and the retry edge from verify back to write](img/pipeline.svg)

It starts with a link. `POST /api/postings/import` opens it in headless Chromium
and a cheap model copies the advert out of the page; what comes back is the
`posting` below. Pasting the text is still supported and is what a board behind
a login gets. That step is its own section — [Opening the
link](opening-links.md#opening-the-link) — because it is strict where the rest of this is
lenient, and because it is the only place this server fetches an address
somebody else chose.

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
stateDiagram-v2
    direction LR
    [*] --> classify
    classify --> refused: not a job posting
    classify --> retrieve: a posting
    retrieve --> read
    read --> write
    write --> verify
    verify --> write: invented something (once)
    verify --> done
    refused --> [*]
    done --> [*]
```

| Node | What it does | Who decides |
| --- | --- | --- |
| `classify` | Is this a job posting at all? Runs on its own price-ordered chain. | a cheap model |
| `retrieve` | Embeds the posting and ranks the profile against it ([Retrieval](retrieval.md)). | an embedding model |
| `read` | Reads the posting against the profile: the gaps, four sub-scores, tips. It runs **first** so its `gaps` become a blocklist of exact words handed to the page before a line is written. | a model |
| `write` | Chooses what goes in, in what order and in what words. The shape is a JSON Schema delivered through the provider's own mechanism, not described in prose. | the provider chain |
| `verify` | Every company, institution, project and technology against the profile, and every period by the years it cites. Deterministic and free. | code |

`read` and `write` are two calls because they are two jobs. Asked for the page and
the judgement in a single call against a single schema, a model finishes what is
required and economises on what is optional, and the page lost: four jobs came back
as two.

`GenerateResume` is the use case that knows that order and nothing about how any
step works. Every collaborator sits behind a port, which is why the same use case
runs behind the web page and the MCP server, and the same selector behind the
evaluation suite.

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

**The cycle is what the graph is for.** The fidelity check already caught
inventions and all it could do was record them on the finished resume for a
human to notice. It is now an edge: a rejected answer goes back with its own
inventions quoted at it. On the first real generation after it was wired, attempt
one invented two technologies and attempt two came back clean — a resume that
would have shipped with two findings on it shipped with none.

`GenerateResume` still has its two idempotent halves, and the graph lives
entirely inside the first. That boundary is load-bearing: it is what lets Celery
redeliver a task without buying the same model call twice.
