# Deploying appli.lat

The instance at `54.166.115.85` already runs a second application, and that one
owns `:80` and `:443`. Everything unusual about this deployment follows from
that single fact, so it is written down here rather than rediscovered.

## The shape of it

```
                    :80 / :443
                         |
              the portfolio's nginx          <- one process owns the ports
                    /          \
        meetpatric.dev        appli.lat      <- server block from
                                 |              deploy/nginx/appli.lat.conf
                        +--------+--------+
                        |                 |
                   appli-api:5000    appli-web:80
                   (Flask + Celery)  (the built SPA)
```

The two stacks meet on one Docker network, `appli-edge`, and nowhere else. The
portfolio's nginx joins it to reach the two containers; the database, the
broker and Redis are not on it and are not published, so nothing outside this
compose project can reach them at all.

`deploy/Caddyfile` still describes the same routing for a host where the ports
are free. It is not what runs here.

## First time

Both repositories, as siblings -- `FRONTEND_PATH` is `../Appli-React`, and
that is the only reason the layout matters:

```sh
mkdir -p ~/appli && cd ~/appli
git clone git@github.com:cspatric/Appli.git
git clone git@github.com:cspatric/Appli-React.git
```

Connect with `ssh -A` for anything that clones or pulls. GitHub is reached
through the forwarded agent, which is why there is no deploy key on the box to
rotate or leak.

The network, created out of band because both stacks attach to it and neither
one owns it:

```sh
docker network create appli-edge
```

The environment. `.env.production.example` is the list of what has to be set;
`OIDC_REDIRECT_BASE`, `PUBLIC_URL` and `COOKIE_SECURE` are the three that are
wrong by default on a laptop and fatal in production:

```sh
cd ~/appli/Appli
cp .env.production.example .env
$EDITOR .env
```

The certificate, before the server block exists -- nginx will not start with an
`ssl_certificate` pointing at a file that is not there. The challenge is
answered by the portfolio's catch-all on `:80`, which needs no change to serve
a name it has never heard of:

```sh
docker run --rm \
  -v meet-patric_certbot-etc:/etc/letsencrypt \
  -v meet-patric_certbot-www:/var/www/certbot \
  certbot/certbot certonly --webroot -w /var/www/certbot \
  -d appli.lat -d www.appli.lat \
  --non-interactive --agree-tos --register-unsafely-without-email \
  --keep-until-expiring
```

No `-m`, and the flag that says so is louder than it deserves to be here: the
ACME account already in that volume is reused, so this registers nothing and
there is no address to give.

Renewal needs no cron either. The portfolio's certbot container already loops
`certbot renew` over every lineage in the volume, and its nginx reloads on a
timer. One certbot at a time, though -- that loop holds a lock, and a manual
run while it is working fails with *Another instance of Certbot is already
running*. Wait and repeat.

Then the stack, and the server block:

```sh
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

The portfolio's `docker-compose.yml` mounts the vhost and joins the network:

```yaml
  web:
    volumes:
      - /home/ubuntu/appli/Appli/deploy/nginx/appli.lat.conf:/etc/nginx/conf.d/appli.lat.conf:ro
    networks:
      default: {}
      appli-edge: {}

networks:
  appli-edge:
    external: true
```

## Afterwards

```sh
cd ~/appli/Appli-React && git pull
cd ~/appli/Appli        && git pull
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
    up -d --build --remove-orphans
```

`--remove-orphans` because the worker was one service and is now two. A rename
leaves the old container running -- compose only manages the names it currently
knows -- and on this host that is a third Celery process consuming from both
queues, on two cores that were already spoken for. It is the flag that clears
it; without it the machine looks fine and is quietly a container heavier than
the file says.

Seven containers, and the observability stack is behind a profile rather than
absent -- `--profile observability` starts it on a host that can afford it.

## Grafana, and the rest of the observability stack

Not running, by default and on purpose: see *What this machine cannot do*. To
start it:

```sh
cd ~/appli/Appli
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
    --profile observability up -d
```

Nothing it starts is reachable from outside the host -- the overlay binds all of
them to `127.0.0.1`. The way in is a tunnel from your own machine:

```sh
ssh -N -L 3000:localhost:3000 ubuntu@appli.lat
```

Then <http://localhost:3000> in a browser. Prometheus is 9090, Loki 3100, Tempo
3200 and Flower 5555, each the same way.

**Why a tunnel and not a hostname.** Grafana runs with
`GF_AUTH_ANONYMOUS_ORG_ROLE=Admin` and the login form switched off, and its
Postgres datasource connects with the application's own credentials, which can
write. A name in front of that is an admin console over the production database
for anybody who finds the address. Publishing it properly means a password in
the Grafana service, a Postgres role with `SELECT` and nothing else, and only
then a server block.

Stopping it again, which on this host is the usual state:

```sh
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
    --profile observability down prometheus tempo loki promtail grafana flower
```

**Check that the deploy is the deploy you meant.** The frontend is the half that
fails silently: the API answers the same either way, and a stale bundle is a
page that simply behaves the way it did yesterday. The document names its own
hashed bundle, so one line settles it from anywhere:

```sh
curl -s https://appli.lat/ | grep -o '/assets/index-[^"]*\.js'
```

Run it before and after. If the hash did not move, the build did not happen --
and the usual reason is that `git pull` in `Appli-React` had nothing to pull,
because the build context is that checkout and not this one. `FRONTEND_PATH`
says where it is; it defaults to `../Appli-React`, resolved from the directory
holding the compose file rather than from wherever the command was typed.

Migrations run on boot under a lock (`MIGRATE_ON_BOOT=true`), so the API is
what applies them and the workers wait for the port to answer.

Changing `deploy/nginx/appli.lat.conf` needs no rebuild of anything -- it is a
bind mount:

```sh
docker exec meet-patric-web nginx -t && docker exec meet-patric-web nginx -s reload
```

## What this machine cannot do

Two cores and 2 GB of memory, shared with the other application. The overlay
narrows both Celery pools and holds the observability stack behind a
`observability` profile for that reason -- a bare `up` starts seven containers,
not thirteen. A second concurrent generation will swap. The fix is a bigger
instance, not a smaller `--concurrency`.
