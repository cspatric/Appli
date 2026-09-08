# Frontend

React 19 + TypeScript + Vite, talking to the Flask API in this repository.

```bash
npm install
npm run dev        # http://localhost:5173, proxying the API to :5000
npm test           # 26 tests, no browser needed
npm run build      # dist/, which Flask serves at /
```

Run the API alongside it: `.venv/bin/flask --app wsgi run` from the repository
root.

## The types come from the API

`src/api/schema.d.ts` is generated from the server's `/openapi.json`, which is
itself generated from the Pydantic models that validate the requests. The types
this compiles against and the rules the backend enforces are the same
declaration, two generations removed — rename a field on the server and
`npm run build` fails here, rather than a page failing in front of somebody.

```bash
npm run types      # regenerates it against a running API
```

Nothing in `src/` declares an API shape of its own. Where a field comes back
optional, that is the contract saying it may be absent, and the code handles it
instead of asserting it away.

## Why the dev server proxies instead of calling :5000 directly

The session is an `HttpOnly`, `SameSite=Lax` cookie and the CSRF token is read
from a second cookie by JavaScript. Behind the proxy the browser sees one origin,
so both behave exactly as they will in production, where Flask serves this build
itself. Pointing `fetch` straight at the API would mean CORS, credentialed
requests, and a cookie story that differs from the deployed one — the kind of
difference that only surfaces after a deploy.

## Layout

```
src/
├── api/
│   ├── schema.d.ts     generated; do not edit
│   └── client.ts       the typed client: credentials, CSRF, errors
├── hooks/
│   ├── useSession.ts   who is signed in, and whether sign-in exists at all
│   └── useGeneration.ts  the POST, the polling, and stopping on unmount
├── components/         one concern each, no state beyond their own
└── test/               client, hook and page tests
```

## Tests

26 tests in about 1.5 seconds, none of them touching the network: the client is
tested against a stubbed `fetch`, and the page against a stubbed client. They
cover what a user meets — the button that stays out of reach until the posting is
long enough, the warning that appears above the download link, the sign-in gate
drawn from whatever providers the server actually reports.
