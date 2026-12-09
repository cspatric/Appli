# The API, signing in, and what protects it

> Interactive documentation is served by the application itself at `/docs`.

## The API and its docs

| Route | What it does |
| --- | --- |
| `GET /` | The React application when `FRONTEND` points at a build of it, otherwise a page saying there is none. In the compose stack the app is its own image, [Appli-React](https://github.com/cspatric/Appli-React), and the edge picks which of the two answers. |
| `GET /healthz` | Liveness. No session, no database, no model. |
| `GET /metrics` | Prometheus. Loopback only, or behind `METRICS_TOKEN`; answers 404 otherwise. |
| `GET /api/profile` | What the profile holds and may enter a resume, plus the roadmap. |
| `GET` / `POST` / `DELETE /api/profile/photo` | The profile photograph, as bytes from this origin. PNG, JPEG or WebP, up to 2 MB. |
| `GET /api/templates` | The layouts on offer, from the `resume_models` table. |
| `GET /api/templates/{code}/example.svg` | One layout drawn as a finished page, from a fictional profile. |
| `POST /api/postings/import` | Opens a link and copies the posting out of the page. Refuses anything that is not one vacancy. |
| `POST /api/postings/reading` | Reads a posting with the cheap model: what the role is, what it pays. Stored. |
| `POST /api/postings/questions` | What the posting names that the profile does not show, as yes/no questions to ask before generating. |
| `GET /api/postings/reading/{id}` | One reading, as it was shown. |
| `PUT /api/profile/{section}` | Replace one section whole: header, skills, languages, experience, education, courses, certificates, projects, roadmap. |
| `DELETE /api/account` | Close the signed-in account. Deletes its rows; keeps the books. |
| `POST /api/resumes` | Records the request, returns the id. Generates nothing. |
| `GET /api/resumes` | Past generations, newest first. |
| `GET /api/resumes/{id}/state` | `running` / `ready` / `failed`. |
| `GET /api/resumes/{id}` | The whole generation: posting, content, `.tex`. `?language=` picks a translation. |
| `GET /api/resumes/{id}.pdf` | The PDF, recompiling if it has aged off disk. `?language=` picks a translation. |
| `GET /api/plans` | The plans on offer, in cents of BRL. Open on purpose. |
| `GET /api/credits` | The balance, and the ledger that got it there. |
| `GET /api/referrals` | The invite link, and who has used it. |
| `POST /api/credits/purchase` | Buy a plan: a hosted checkout, or an immediate grant where no merchant is configured. |
| `POST /api/checkout` | Open a payment for a plan, by Pix or card. |
| `GET /api/checkout/{purchase_id}` | Whether a payment has arrived. |
| `DELETE /api/checkout/{purchase_id}` | Call off a payment nobody made. |
| `POST /appmax/validate` (`/health`), `POST /appmax/webhook` (`/webhooks`), `GET /appmax/installation` | What Appmax calls. Registered only when anything about Appmax is configured. |
| `POST /mercadopago/webhook` (`/notifications`) | What Mercado Pago calls. Registered only when `MERCADOPAGO_WEBHOOK_SECRET` is set. |
| `POST /auth/register` | Create a password account and open a session. |
| `POST /auth/login` | Sign in with a password. |
| `GET /auth/password` | Whether this account has a password, and whether email works here. |
| `POST /auth/password` | Set or change the password of the signed-in account. |
| `POST /auth/password/forgot` | Send a reset link. |
| `POST /auth/password/reset` | Spend the emailed token and set a new password. |
| `GET /auth/sign-in` | The page with the provider buttons. |
| `GET /auth/login/{provider}` | Start the flow. |
| `GET /auth/callback/{provider}` | Finish it and open the session. |
| `GET /auth/providers` | Which sign-in options exist here. |
| `GET /auth/session` | Who is signed in. |
| `POST /auth/logout` | End the session. |
| `POST /auth/onboarding/complete`, `POST /auth/onboarding/skip` | Record that the opening questions were answered, or skipped. |
| `GET /openapi.json` | The OpenAPI 3.1 document. |
| `GET /docs` | Swagger UI, with Try it out. |
| `GET /redoc` | ReDoc. |

The docs work the way FastAPI's do: nobody writes them. Request and response
models are Pydantic ([`http/schemas.py`](../app/presentation/http/schemas.py)), so
one declaration both validates the request and generates the schema in the
document — the published contract and the enforced one cannot drift apart.
[`http/openapi.py`](../app/presentation/http/openapi.py) walks Flask's URL map,
reads the `@document(...)` annotation on each view and asks Pydantic for the
schemas. A route with no annotation simply does not appear, rather than appearing
as a lie.

There is also an hourly ceiling on generating — 20 per address and 12 per account
— because each generation costs a model call and a compilation. It lives with every
other ceiling in the policy table in
[`throttling.py`](../app/presentation/http/throttling.py); see *Rate limiting*
below.

## Signing in

Not optional. A password account needs nothing configured, so there is no
deployment where "no sign-in" is reachable: every route that costs money or
reveals someone's resumes is closed behind a session, without a switch anybody
has to remember to flip. What is off until a provider has both a client id and a
secret is the *provider* door — Google here — and with none configured
`/auth/providers` lists nothing and the page draws no buttons.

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
`DELETE … RETURNING` whose result says whether it was there — two callbacks racing
on the same state cannot both win. The database rather than memory because under gunicorn the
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
declining to say it controls that mailbox. ProfPlan has a third case — linking an
external identity to a pre-existing local account — and so does this one now that
password accounts exist: a verified address that matches one is linked to it
rather than opening a second, empty account (`PostgresUsers.from_identity`). That
is the takeover shape this check guards against: link by an unverified address
and whoever typed it owns the account.

**Resumes belong to whoever generated them.** The owner key is the account's id —
a uuid minted at registration, or `local` for the account an instance is seeded
with — not the email: an address can change hands, an id cannot. It is part of the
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
[`tests/integration/test_tenant_isolation.py`](../tests/integration/test_tenant_isolation.py)
registers two accounts and walks every route that can return somebody's data,
and [`tests/unit/test_tenant_scoping.py`](../tests/unit/test_tenant_scoping.py)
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
`X-Frame-Options: SAMEORIGIN` (the page shows its own PDF in a frame; everybody
else's framing is refused), `X-Content-Type-Options: nosniff`, a
`default-src 'self'` CSP (a looser one, scoped to `/docs` and `/redoc`, allows the
CDN those two need), and HSTS once `COOKIE_SECURE` says the deployment is behind
HTTPS.

**The generation endpoint takes JSON only.** A cross-site HTML form can post
url-encoded fields with no preflight; it cannot post `application/json`.

**The session is a signed JWT in an `HttpOnly` cookie** (`auth`) holding the
account id, email, name and the password version — and no provider tokens.
Nothing here needs to call the provider again on the person's behalf, so keeping
an access token would be storing a credential for no reason. `HttpOnly`,
`SameSite=Lax` (Strict would drop the cookie on the way back from the provider),
`Secure` behind HTTPS via `COOKIE_SECURE`, and signed HS256 — HMAC-SHA256 — with
`SECRET_KEY`; Flask's own session cookie, which now carries only the CSRF token,
is moved off its default SHA-1 the same way. It is **signed, not encrypted** —
anyone holding the cookie can read the email inside it, which is their own.

**The sign-in flow is rate limited per IP**, because each attempt writes a row
and, on the way back, makes this server talk to the provider: 120 an hour each for
`/auth/login/{provider}` and `/auth/callback/{provider}`, in the policy table
described under *Rate limiting*. (`OIDC_LOGIN_LIMIT` is still read into the
settings, but nothing consults it any more.)

**The state is stored as a SHA-256 digest**, not in the clear. It is short-lived
and low-value, so this is not a big lever — but anyone holding a copy of the
database would otherwise be able to complete a sign-in that is in flight.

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
[`tests/integration/test_tenant_isolation.py`](../tests/integration/test_tenant_isolation.py).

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
[`throttling.py`](../app/presentation/http/throttling.py), read by one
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
