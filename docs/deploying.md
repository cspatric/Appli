# Deploying, and taking payments

> The `prod` profile below assumes a machine whose ports 80 and 443 are free. appli.lat itself
> runs on a host where another proxy already owns them; that variant is in
> [`deploy/README.md`](../deploy/README.md).

## The frontend

React 19 + TypeScript + Vite, in its own repository:
[Appli-React](https://github.com/cspatric/Appli-React).

The part worth knowing here: **it does not declare a single API type of its own.**
`src/api/schema.d.ts` is generated from `/openapi.json`, which is generated from
the Pydantic models that validate the requests. Rename a field on the server and
the frontend stops compiling — which is the whole point of having made the
document derive from the code rather than be written alongside it.

It is served two ways, and both are the same origin as the API: Vite's proxy in
development, an edge routing by path in production — Caddy in this repository's
compose file, the shared nginx on appli.lat itself. That is what keeps the
`SameSite=Lax` session cookie and the JavaScript-read CSRF token behaving
identically in both — the frontend's own nginx proxies nothing, so nothing in
the image has to know the API's address.

## Deploying it — appli.lat

The whole thing, behind one domain, with TLS that renews itself:

```bash
git clone git@github.com:cspatric/Appli.git && cd Appli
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

Caddy sends `/api/*`, `/auth/*`, `/appmax/*`, `/mercadopago/*` and the documents
to `api:5000` and everything else to `web:80`. Caddy itself publishes nothing
else, but the base compose file does — Postgres, Redis, RabbitMQ, Grafana and
Flower all bind host ports there, which is right on a laptop. On a public
address layer [`docker-compose.prod.yml`](../docker-compose.prod.yml) over it
(it expects the external `appli-edge` network, which [`deploy/README.md`](../deploy/README.md)
creates), which closes the first three and binds the rest to the loopback, and
reach Grafana and Flower over an SSH tunnel.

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

The port is in [`app/domain/payments.py`](../app/domain/payments.py) and it is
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
working pair loses it. The image carries no `.env` of its own, so run from the
container it prints the pair and then has nothing to write it into — copy the
two lines in by hand.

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
  back to the first `X-Forwarded-For` hop, and to the connecting address when
  there is none.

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

What each one does is in [`appmax_routes.py`](../app/presentation/http/appmax_routes.py):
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
- **Grafana**: leave it unpublished — the [Caddyfile](../deploy/Caddyfile) has no
  block for it on purpose, because the compose file runs it with anonymous admin
  and the login form off — and reach it through an SSH tunnel.
