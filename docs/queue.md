# The queue

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'fontFamily': 'monospace', 'fontSize': '14px', 'primaryColor': '#f1f1f0', 'primaryTextColor': '#161616', 'primaryBorderColor': '#4a4a4a', 'secondaryColor': '#e2e2e1', 'tertiaryColor': '#fdfdfc', 'lineColor': '#767676', 'textColor': '#161616', 'mainBkg': '#f1f1f0', 'nodeBorder': '#4a4a4a', 'clusterBkg': '#fafaf9', 'clusterBorder': '#9a9a9a', 'edgeLabelBackground': '#fdfdfc', 'noteBkgColor': '#fdfdfc', 'noteTextColor': '#161616', 'noteBorderColor': '#9a9a9a', 'actorBkg': '#f1f1f0', 'actorBorder': '#4a4a4a', 'actorTextColor': '#161616', 'actorLineColor': '#9a9a9a', 'signalColor': '#4a4a4a', 'signalTextColor': '#161616', 'labelBoxBkgColor': '#f1f1f0', 'labelBoxBorderColor': '#4a4a4a', 'labelTextColor': '#161616', 'loopTextColor': '#161616', 'activationBkgColor': '#e2e2e1', 'activationBorderColor': '#4a4a4a', 'sequenceNumberColor': '#fdfdfc', 'transitionColor': '#767676', 'transitionLabelColor': '#161616', 'stateLabelColor': '#161616', 'specialStateColor': '#4a4a4a', 'stateBkg': '#f1f1f0', 'compositeBackground': '#fafaf9', 'altBackground': '#e2e2e1'}}}%%
sequenceDiagram
    autonumber
    participant B as Browser
    participant A as API
    participant Q as RabbitMQ
    participant G as worker-generation
    participant C as worker-compilation
    participant D as Postgres
    B->>A: POST /api/resumes
    A->>D: record the request
    A->>Q: publish resume.choose_content
    A-->>B: the resume id, nothing generated yet
    Q->>G: deliver (acknowledged after the work)
    G->>G: classify, retrieve, read, write, verify
    G->>D: store the chosen content
    G->>Q: chain resume.compile
    Q->>C: deliver
    C->>D: render the .tex, compile, store the PDF
    B->>A: GET /api/resumes/{id}/state
    A-->>B: running, then ready
```

## Running it

```bash
docker compose up -d           # rabbitmq, redis, postgres, api, the two workers, flower, and the rest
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
