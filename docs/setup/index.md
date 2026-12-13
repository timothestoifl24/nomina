---
title: Set it up with Docker or Podman
description: From a clean host to a working nameserver in one command — no build, no secrets to prepare, a setup wizard for the first administrator.
---

# Docker / Podman

## Requirements

- Docker Engine 24+ with the Compose plugin (`docker compose`), or Podman 5
  with `podman compose`.
- About 1 GB of RAM and 2 GB of disk for the image and the database.
- Ports **9191** (the panel) and **53** (DNS) free on the host. Port 53 is the
  one that usually is not — see [below](#something-already-owns-port-53).
- `linux/amd64` or `linux/arm64` (a Raspberry Pi 4/5 on a 64-bit OS works).

Nothing else: no Node, Python or PowerDNS on the host, and nothing to build.

## Install

```bash
mkdir nomina && cd nomina
curl -fsSLO https://raw.githubusercontent.com/timothestoifl24/nomina/main/compose.yml
docker compose up -d
```

That pulls one image from Docker Hub — the right one for `amd64` or `arm64` —
and starts it:

| Container | Image | What runs in it |
| --- | --- | --- |
| `powerdns` | `timothestoifl24/nomina` | dnsdist (port 53), PowerDNS Recursor, PowerDNS Authoritative, the admin panel and its REST API (port 9191), and PostgreSQL 19 |

PostgreSQL listens on the container's loopback only. To use a database you
already run instead — a managed platform or a container of its own — see
[External PostgreSQL](#external-postgresql).

Every password and API key is generated on the first start and kept on the
stack's volumes. There is no `secrets/` directory to create and no `.env` to
write unless you want to change a setting.

## The setup wizard

Open <http://localhost:9191>. A fresh install has no users yet, so every page
leads to the **setup wizard**.

The panel only listens on the host's loopback address: it speaks plain HTTP,
and a password typed into it should not cross the network in clear text. On a
remote server, tunnel to it:

```bash
ssh -L 9191:127.0.0.1:9191 you@your-server   # then open http://localhost:9191
```

For everyday remote use, put it [behind a reverse proxy](#behind-a-reverse-proxy)
with TLS. On a private network you trust, `WEBUI_BIND_ADDRESS` in `.env` can
name the host's LAN address instead.

The wizard:

1. **Create your administrator.** The wizard asks for a *setup token* first.
   It is printed in the container log when the container starts:

   ```bash
   docker compose logs app | grep -A2 "setup token"
   ```

   The token proves you are the person running the container, so nobody who
   reaches the page before you can claim the instance. It changes on every
   restart until setup is done, and is gone afterwards.
2. **Set the default nameservers** that pre-fill the *New zone* form. You can
   change them later; *Skip* is fine.
3. **Create your first zone** — or go to the dashboard and look around first.

Once the administrator exists, `/setup` answers *404* for good.

::: tip Unattended installs
Set `BOOTSTRAP_ADMIN_PASSWORD` (or `BOOTSTRAP_ADMIN_PASSWORD_FILE`) to create
the administrator without the wizard, or `SETUP_TOKEN` to choose the token in
advance. Both only matter while the user table is empty.
:::

## Check that it actually works

**The panel is up and can reach everything it needs:**

```bash
curl -s http://localhost:9191/readyz
```

You want `{"status": "ok", "database": true, "powerdns": true}`. The dashboard's
*Services* card shows the same, per part.

**DNS answers on port 53:**

```bash
dig @127.0.0.1 example.com SOA
```

**A zone you create is really served.** Create one in the panel (**Zones → New
zone**), add an `A` record for `www`, then:

```bash
dig @127.0.0.1 www.example.com A +short
```

That round trip — panel → HTTP API → PostgreSQL → DNS answer — is the whole
system working.

## Forwarding, if you need it

Out of the box the recursor answers for your zones and resolves everything else
from the root servers. Two things are worth setting under **Forwarding**:

- **Global forwarders** — your upstream resolvers, if you would rather not
  resolve from the root yourself.
- **Forward zones** — an internal domain or reverse zone that another server
  owns, such as an Active Directory domain.

Forwarders must be IP addresses. See [the guide](/guide#forwarding).

## Configuration you will want on day one

Everything lives in an optional `.env` next to `compose.yml`;
[`.env.example`](https://github.com/timothestoifl24/nomina/blob/main/.env.example)
documents every key. The values most people change first:

```bash
WEBUI_PORT=9191
# Pre-fills the "new zone" form.
DEFAULT_NAMESERVERS=ns1.example.com,ns2.example.com
# The SOA used for new zones that do not override it.
PDNS_DEFAULT_SOA_CONTENT=ns1.example.com hostmaster.example.com 0 10800 3600 604800 3600
```

After editing `.env`:

```bash
docker compose up -d
```

Compose recreates only the containers whose configuration changed. The database
volume is untouched, so no zones are lost.

Single sign-on does not need `.env` at all: LDAP, OAuth/OIDC and SAML providers
can be added under **Administration → Sign-in providers** while the stack is
running. See [the guide](/guide#sign-in-providers) for how the two sources
interact, and [advanced configuration](/advanced-config#authentication) for the
settings themselves.

## Something already owns port 53

`failed to bind host port for 0.0.0.0:53: address already in use` means a local
resolver has it. On most Ubuntu and Fedora systems that is `systemd-resolved`,
which binds `127.0.0.53:53`.

Either publish DNS on a different host port:

```bash
echo 'DNS_PORT=5353' >> .env
docker compose up -d
dig @127.0.0.1 -p 5353 example.com SOA
```

…or free port 53 by turning off the stub listener — set `DNSStubListener=no` in
`/etc/systemd/resolved.conf` and restart `systemd-resolved`.

The container always serves on 53 internally; `DNS_PORT` only affects the host
side. For a nameserver that the outside world will query, 53 is not optional —
free it properly rather than remapping.

### Podman: bind an address, never `0.0.0.0`

On Podman there is a second listener on port 53, and it is not optional: it is
how your containers resolve each other. Podman's network stack runs
**aardvark-dns**, which is what makes container names such as `postgres` (with
`compose.postgres.yml`) resolvable, and it binds port 53 **on the bridge's own address** — the `.1`
address of this stack's network (`podman network inspect nomina_default`). The port is netavark's `dns_bind_port`,
which defaults to 53.

`DNS_BIND_ADDRESS=0.0.0.0` claims port 53 on *every* address the host has,
including that one. So the two cannot both start, and which one loses depends
on the order:

- **With `systemd-resolved` running**, `127.0.0.53:53` is already taken and the
  recursor simply fails to publish — the error above.
- **With `systemd-resolved` stopped**, the recursor binds `0.0.0.0:53`
  successfully, takes the bridge's port 53 along with everything else, and
  aardvark-dns cannot start. The stack comes up and then containers can no
  longer resolve each other — fatal with a separate database container.

That second failure is the confusing one, because stopping the resolver looks
like it fixed the first problem when it has really traded it for a worse one.

Name the address instead:

```bash
# .env — the host address clients will query, not 0.0.0.0
DNS_BIND_ADDRESS=192.168.1.50
DNS_PORT=53
```

`systemd-resolved` can stay exactly as it is: `127.0.0.53:53` is a different
address, and so is the bridge. Check who holds what:

```bash
sudo ss -tulpn | grep ':53'
```

A healthy Podman host shows aardvark-dns on the bridge address, the recursor on
the address you named, and `systemd-resolved` on `127.0.0.53:53`.

If you genuinely need every interface, move aardvark-dns instead — in
`/etc/containers/containers.conf`:

```toml
[network]
dns_bind_port = 5533
```

then recreate the network so it takes effect. That is the more invasive
option, and it still leaves you needing `DNSStubListener=no`.

Docker is unaffected: its embedded DNS answers on `127.0.0.11` *inside* each
container's network namespace, so it never competes for a host address.

`DNS_PORT` publishes **dnsdist**, which is the front door: it sends your own
networks' recursive queries to the recursor and everything else to the
authoritative server. The authoritative server sits behind
it on port 5300 and is published on `127.0.0.1` only; set
`AUTH_DNS_BIND_ADDRESS` to reach it from elsewhere, which
is useful when a zone answers wrongly and you want to know which half is at
fault.

To keep DNS on the loopback interface while you are still testing:

```bash
DNS_BIND_ADDRESS=127.0.0.1
```

## Behind a reverse proxy

This is the normal way to run it in production: TLS terminates at the proxy, the
panel stays on an internal network.

```bash
BASE_URL=https://dns.example.com
SESSION_COOKIE_SECURE=true
TRUSTED_PROXY_COUNT=1
```

Three settings, three reasons:

- **`BASE_URL`** is the public URL, without a trailing slash. OAuth and SAML have
  to hand the identity provider an absolute redirect URL; without this the panel
  derives it from the request it sees, which behind a proxy is the internal
  hostname, and the provider's exact-match check fails.
- **`SESSION_COOKIE_SECURE=true`** is required over HTTPS and *breaks login over
  plain HTTP* — a secure cookie is never sent back, so sign-in appears to succeed
  and then bounces you to the login page.
- **`TRUSTED_PROXY_COUNT`** is the number of proxies in front of the panel. It
  defaults to `0`, meaning `X-Forwarded-For` is ignored entirely: any client can
  set that header, and trusting it blindly would let them forge the address in
  the audit log. Set it to the real number — not higher.

A minimal nginx server block:

```nginx
server {
    listen 443 ssl http2;
    server_name dns.example.com;

    ssl_certificate     /etc/letsencrypt/live/dns.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dns.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:9191;
        proxy_set_header Host              $host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

The panel already listens on the loopback interface only
(`WEBUI_BIND_ADDRESS=127.0.0.1`, the default), so it is reachable through the
proxy and nowhere else. Leave it that way.

## Exposing it to the internet

If these nameservers are going to be public, a few things change:

- **Port 53 must be reachable over both UDP and TCP.** TCP is not optional: it is
  how large answers and zone transfers work, and DNSSEC answers are large.
- **Publish the panel on a private address or behind a VPN** where you can. It is
  an administrative interface; there is no reason for it to face the internet.
- **Register the nameservers as glue records** at your registrar, and point the
  zone's `NS` set at the names you actually run.
- **Keep `PDNS_VERSION_STRING=anonymous`** (the default) so `version.bind` does
  not advertise your exact build.
- **Open dnsdist to the world, not the recursor.** Set
  `DNSDIST_ACL=0.0.0.0/0,::/0`: outsiders then get authoritative answers for
  your zones and nothing else, while `RECURSOR_ALLOW_FROM` keeps recursion to
  your own networks.
- **Rate limiting is on.** dnsdist drops queries above
  `DNSDIST_MAX_QPS_PER_IP` (50/s per client) on that public path, which is
  what keeps the server from being useful for amplification. Raise it if a
  large resolver legitimately queries you harder.
- **Check that the container sees real client addresses** — see below.

### Source NAT: when every client looks private

`RECURSOR_ALLOW_FROM` and the rate limit's exemptions both trust the client's
address. Some runtimes rewrite that address on published ports, so every
outside client arrives from one internal address, usually inside
`192.168.0.0/16` or `10.0.0.0/8`. These include Docker Desktop, Podman machine
on macOS and Windows, and rootless Docker or Podman with the default port
forwarder. With the default settings that makes the server an **open resolver
with no rate limit**.

To check, query the published port from another machine and look at the
address PowerDNS logged:

```bash
dig @your-server example.com +norecurse     # from another host
docker compose logs app | grep -i client     # which address did it see?
```

If it shows an internal address rather than the other machine's, name that
address in `DNS_NAT_SOURCE` (comma separated):

```bash
DNS_NAT_SOURCE=192.168.127.1
```

That address then never gets recursion and is never exempt from the rate
limit. It cannot recover the real client addresses, though: behind this kind of
NAT all clients share one limit. For a public nameserver, prefer a runtime that
preserves source addresses (rootful Docker or Podman with netavark).

## Where things live

Everything is in three named volumes, not in the directory you ran compose from:

| Volume | Mounted at | Holds |
| --- | --- | --- |
| `postgres` | `/var/lib/postgresql` | The embedded PostgreSQL 19 cluster: zones, records, users, the audit log |
| `app-data` | `/var/lib/powerdns` | Generated passwords and API keys, the session signing key, dnsdist state; `import/` for a dump to restore on first start |
| `recursor-api` | `/var/lib/powerdns-recursor/api` | Forward zones created on the Forwarding page |

`docker compose down` keeps them; `docker compose down -v` deletes them, and
with them every zone.

### Backups

`db-dump` writes a complete, restorable SQL dump to stdout, whichever database
the stack uses:

```bash
docker compose exec -T app db-dump | gzip > pdns-$(date +%F).sql.gz
```

To restore into a fresh stack, put the dump in the `import/` directory before
its first start; it is imported once and renamed `*.imported`:

```bash
docker compose down -v      # only if you really mean to start over
docker compose run --rm --no-deps -T --entrypoint sh app \
  -c 'cat > /var/lib/powerdns/import/pdns.sql.gz' < pdns-2026-12-12.sql.gz
docker compose up -d
```

`db-psql` opens `psql` on the same database (`--as pdns` or `--as pdnsadmin`
to use an application role instead of the administrator).

## External PostgreSQL

The embedded database is the default and needs nothing. To use another
PostgreSQL — RDS, Cloud SQL, Azure Database, a corporate cluster, or simply a
container of its own — set `DB_MODE=external`. The embedded server then stays
idle and every part of the stack connects to `DB_HOST`.

```mermaid
flowchart LR
  subgraph internal["DB_MODE=internal (default)"]
    direction TB
    a1["pdns + panel"] -->|"127.0.0.1:5432"| p1[("PostgreSQL 19<br/>in the container")]
  end
  subgraph external["DB_MODE=external"]
    direction TB
    a2["pdns + panel"] -->|"DB_HOST:DB_PORT<br/>TLS per DB_SSLMODE"| p2[("your PostgreSQL")]
  end
```

### A separate container

`compose.postgres.yml` adds the stock `postgres:19` image next to the app and
wires it up. The only setting it needs is the new cluster's superuser
password:

```bash
echo 'POSTGRES_PASSWORD=<a long random password>' >> .env
docker compose -f compose.yml -f compose.postgres.yml up -d
```

### A server you already run

Fill in the connection in `.env` and start with `compose.external-db.yml`:

```bash
# .env
DB_HOST=pg.example.internal
DB_PORT=5432
DB_NAME=pdns
DB_SSLMODE=verify-full
DB_SSLROOTCERT_FILE=/certs/db-ca.pem    # mount it into the container
```

```bash
docker compose -f compose.yml -f compose.external-db.yml up -d
```

Then pick one of two ways to set it up.

**Let the container do it.** Give it an administrator — a superuser, or on a
managed platform `rds_superuser`, `cloudsqlsuperuser` or `azure_pg_admin`:

```bash
DB_ADMIN_USER=postgres
DB_ADMIN_PASSWORD=...          # or DB_ADMIN_PASSWORD_FILE
```

On every start it creates the database if it is missing, creates the two
unprivileged roles `pdns` and `pdnsadmin` (passwords generated into
`app-data`, or yours via `PDNS_GPGSQL_PASSWORD_FILE` / `DB_PASSWORD_FILE`),
sets their passwords, and loads the schema. The administrator is used for
nothing else.

**Create it yourself.** Without `DB_ADMIN_USER` the container never holds
administrative credentials; it only creates tables, as the two roles. Run this
once as an administrator:

```sql
CREATE ROLE pdns      LOGIN PASSWORD '<pdns password>';
CREATE ROLE pdnsadmin LOGIN PASSWORD '<panel password>';
CREATE DATABASE pdns;
\c pdns
ALTER SCHEMA public OWNER TO pdns;                    -- PowerDNS's tables
CREATE SCHEMA pdnsadmin AUTHORIZATION pdnsadmin;      -- the panel's tables
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO pdnsadmin;
```

and give the container the two passwords:

```bash
PDNS_GPGSQL_PASSWORD=<pdns password>    # or PDNS_GPGSQL_PASSWORD_FILE
DB_PASSWORD=<panel password>            # or DB_PASSWORD_FILE
```

If a step is missing, start-up stops with the exact statement to run.

::: tip One role only?
Some platforms hand out a single user. Setting `PDNS_DB_USER` and
`WEBUI_DB_USER` to the same name works, but PowerDNS and the panel can then
read each other's tables.
:::

::: warning Use TLS across any network you do not control
`DB_SSLMODE` defaults to `prefer`, which encrypts when the server offers it but
does not check who the server is. For a database across a network, use
`verify-full` and `DB_SSLROOTCERT_FILE`.
:::

Every database setting is in [Advanced configuration](/advanced-config#database).

## Bring your own secrets

Prefer to manage the secrets yourself — a password manager, Docker Swarm
secrets, an existing 1.x `secrets/` directory? Every secret accepts `FOO` or
`FOO_FILE`, and anything you point at is used as is, never overwritten. The
repository has a ready-made override for files from
`./scripts/generate-secrets.sh`:

```bash
./scripts/generate-secrets.sh
docker compose -f compose.yml -f compose.secrets.yml up -d
```

## Next

- [Build from source](/setup/source) — run your own images from a checkout.
- [Advanced configuration](/advanced-config) — LDAP, OAuth, SAML, PowerDNS
  settings passthrough.
- [Guide](/guide) — how zones, records, DNSSEC and the audit log behave.
- [FAQ](/faq) — the things that go wrong first.
