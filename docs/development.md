# Running and developing it

> Everything runs in containers, tests included. Migrations are at the bottom.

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
origin as far as production is concerned — see [Deploying it](deploying.md#deploying-it--applilat)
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

For the API, `docker compose up -d --build api` after an edit — the source is
copied into the image rather than mounted, and gunicorn does not reload. Running
it on the host instead gets Flask's reloader, but bind it explicitly:

```bash
flask --app entrypoints.wsgi run --debug
```

It binds `0.0.0.0`, and that is not decoration — it is set in
[`.flaskenv`](../.flaskenv) so it cannot be forgotten. Flask binds `127.0.0.1` by
default, and Prometheus scrapes from inside its container, arriving on the
Docker bridge — so the default binding answers "connection refused" to the one
client that has to reach it, the `appli-dev` target stays down, and every panel
on the requests dashboard reads *No data* while the application looks perfectly
healthy from the browser. Traces do not show the problem either: those are pushed, so they arrive
whatever the app is bound to, which is what makes the failure look like "metrics
are broken" rather than "the scrape cannot get in". It also means the dev server
answers anybody on the same network, and the seeded account's password, if you
set `DEFAULT_ACCOUNT_PASSWORD`, is in your `.env`. Inside the stack neither is true, which is the better answer.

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
docker compose --profile tools run --rm tests pytest tests/integration/test_checkout.py -q
docker compose --profile tools run --rm tests ruff check .
docker compose --profile tools run --rm tests mypy app
```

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
