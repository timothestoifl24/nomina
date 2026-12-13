---
title: Upgrading
description: Pulling new images, what happens to each schema, backups and restores, and moving to a new PowerDNS major version.
---

# Upgrading

Three things in this stack version independently: the image (the panel,
dnsdist and PowerDNS), PowerDNS's database schema, and PostgreSQL's major
version. They upgrade differently, and only the last two are genuinely
delicate.

## Back up first

The whole system lives in one database. A dump of it is a complete backup —
zones, records, DNSSEC keys, users, grants and the audit log:

```bash
docker compose exec -T app db-dump | gzip > pdns-$(date +%F).sql.gz
```

`db-dump` runs as the database administrator, and it has to: `pdns` and
`pdnsadmin` each own one schema and cannot read the other's, so a dump taken as
either role would quietly contain half the system. (With an external database
and no `DB_ADMIN_USER`, back the database up with your platform's own tools.)

Restoring into a fresh stack: put the dump in the `import/` directory of the
`app-data` volume before the first start. It is imported once, into the
brand-new database, and renamed `*.imported`:

```bash
docker compose down -v
docker compose run --rm --no-deps -T --entrypoint sh app \
  -c 'cat > /var/lib/powerdns/import/pdns.sql.gz' < pdns-2026-12-12.sql.gz
docker compose up -d
docker compose logs app | grep db-bootstrap      # "import finished"
```

Keep the secrets with the dump. The DNSSEC private keys are inside the
database, but the session key is not, and it matters more than it looks: it is
what decrypts the sign-in provider secrets stored in `auth_providers`. With
generated secrets, copy them out of the volume:

```bash
docker compose exec -T app tar -C /var/lib/powerdns -c secrets > app-secrets.tar
```

With [your own](/setup/#bring-your-own-secrets), keep `secrets/`.

::: danger `down -v` deletes the volumes
`docker compose down` stops the container and keeps the data. `docker compose
down -v` deletes the `postgres` volume, and with it every zone. Dump first.
:::

## Migrating from PowerDNS Admin 1.x

Nomina is a new way to run the data of PowerDNS Admin 1.x (the archived predecessor). Zones, records, users, grants, DNSSEC
keys and the audit log carry over untouched; what changes is that everything —
PostgreSQL included — now runs in **one container**, and where the images come
from.

| | PowerDNS Admin 1.x | Nomina |
| --- | --- | --- |
| Containers | `db`, `pdns`, `recursor`, `webui` | `app` (container `nomina`) |
| Database | `postgres:*-alpine` container, `pgdata` volume | PostgreSQL 19 inside the container, `postgres` volume — or [your own](/setup/#external-postgresql) |
| Images | built locally, or `ghcr.io/timothestoifl24/pdns-*` | pulled from `docker.io/timothestoifl24/nomina`, amd64 and arm64 |
| Secrets | `./scripts/generate-secrets.sh` first | generated on the first start (your own still work) |
| First administrator | `secrets/webui_admin_password` | the setup wizard (the env variable still works) |
| Authoritative server | `172.29.0.10:53` on the compose network | `127.0.0.1:5300` inside the container |
| Kubernetes manifests | shipped in 1.3.0 | removed — see [below](#moving-from-the-kubernetes-manifests-to-compose) |

The data moves as a **dump**, not by reusing the old `pgdata` volume. 1.x ran
PostgreSQL on Alpine (musl); Nomina runs it on Debian, and the two C libraries
sort text differently — an index built by one is silently wrong under the
other. A dump crosses that, and any PostgreSQL major version, safely. 2.0 never
mounts `pgdata`, so it stays exactly as it was: your way back.

```mermaid
flowchart LR
  a["1.x running"] -->|"1. pg_dump"| d[/"pdns-before-nomina.sql"/]
  a -->|"2. compose down<br/>(keeps pgdata)"| b["1.x stopped"]
  d -->|"3. into import/"| v[("app-data volume")]
  v -->|"4. first start of Nomina:<br/>roles, import, schema check"| c["Nomina running"]
  b -.->|"rollback: start 1.x again"| a
```

### Step by step

```bash
# 1. Dump the 1.x database. Then stop 1.x, keeping its volumes.
docker compose exec -T db pg_dump -U postgres -d pdns --clean --if-exists > pdns-before-nomina.sql
docker compose down

# 2. Get the Nomina compose files.
git pull            # or download compose.yml and compose.secrets.yml

# 3. Hand the dump to the new stack. This creates its app-data volume and
#    writes the file into it without starting anything.
docker compose -f compose.yml -f compose.secrets.yml run --rm --no-deps -T \
  --entrypoint sh app -c 'cat > /var/lib/powerdns/import/pdns.sql' < pdns-before-nomina.sql

# 4. Start Nomina with the secrets you already have.
docker compose -f compose.yml -f compose.secrets.yml up -d
docker compose logs app | grep db-bootstrap      # "import finished"
```

Step 4 uses `compose.secrets.yml` so the session key stays the same — it is
what decrypts the sign-in provider secrets in the database — and the two
database roles get the passwords from your `secrets/` directory. Keep using it,
or set the same `*_FILE` variables in your own override.

On the first start the container creates the database and the two
unprivileged roles, imports the dump (which brings both schemas and their
ownership), and moves every forward rule that pointed at the old authoritative
address (`172.29.0.10`) to `127.0.0.1:5300` — the log says `forwarding:
repointed … at the authoritative server`. Rules you created for other servers
are left exactly as they are. If you had changed `PDNS_STATIC_IP`, set
`PDNS_DNS_PREVIOUS_ADDRESSES` to that address before starting.

A 1.x stack that still runs PowerDNS as the cluster's superuser (from before
the roles were split) needs no extra step: roles are not part of the dump, and
Nomina creates `pdns` and `pdnsadmin` unprivileged.

::: tip Rather keep your existing PostgreSQL?
Run it yourself and point Nomina at it as an
[external database](/setup/#external-postgresql): `DB_MODE=external`,
`DB_HOST`, and the two role passwords from `secrets/` as
`PDNS_GPGSQL_PASSWORD_FILE` / `DB_PASSWORD_FILE`. Nothing is moved — but the
Alpine container keeps running, and its upgrades stay yours.
:::

### Settings that went away

- `BACKEND_SUBNET` and `PDNS_STATIC_IP` — there is no fixed-address network any
  more. Remove them from `.env`; they are ignored.
- `DB_SUPERUSER` and `secrets/db_superuser_password` — the embedded database
  has no superuser password at all; it is administered over its own socket.
- The `db` service, the `powerdns-db` image and the `db-secrets` volume.
- `ghcr.io` images — 1.x images stay there, but nothing new is published to it.
- Sign-in provider icons — the panel now uses Font Awesome. Existing Tabler
  names (`ti-brand-github`) keep working; new ones look like
  `fa-brands fa-github`.

### Checking it

```bash
docker compose ps                       # app, healthy
dig @127.0.0.1 <one-of-your-zones> SOA  # answered through dnsdist
```

Then sign in with your existing account. There is no setup wizard on an
upgraded install: it only appears while there are no users. Once you are
satisfied, the old volume can go:

```bash
docker volume rm powerdns_pgdata
```

## Upgrading to the next release (security fixes)

Two changes can lock you out of the panel if you miss them.

- **The panel listens on loopback only.** `WEBUI_BIND_ADDRESS` now defaults to
  `127.0.0.1`, because the panel speaks plain HTTP. Behind a reverse proxy on
  the same host, nothing changes. If you opened `http://your-server:9191`
  directly, either put a TLS proxy in front
  ([Behind a reverse proxy](setup/index.md#behind-a-reverse-proxy)), use
  `ssh -L 9191:127.0.0.1:9191 you@your-server`, or — on a network you trust —
  set `WEBUI_BIND_ADDRESS` in `.env` to the host's LAN address.
- **Everyone is signed out once.** Sessions now carry a version that signing
  out and password changes bump; sessions from before the upgrade have none.
  The panel adds `users.session_version` and a `login_failures` table at
  start-up.

Also new: `DNS_NAT_SOURCE` (see
[Source NAT](setup/index.md#source-nat-when-every-client-looks-private)) and
`LOGIN_MAX_ATTEMPTS_PER_IP`.

## Upgrading to v1.0.1

This one changes which server answers on port 53, so read it before pulling.

A PowerDNS Recursor is now the front door. It answers for your zones by
forwarding them to the authoritative server, and handles everything else
according to the panel's Forwarding page. The authoritative server moves behind
it and is no longer published on `DNS_PORT`.

```bash
git pull
./scripts/generate-secrets.sh     # creates secrets/recursor_api_key; existing files are untouched
docker compose up -d --build
```

Then check that your zones still answer:

```bash
dig @127.0.0.1 www.example.com A
```

What to expect:

- **The compose network is recreated.** The authoritative server needs a fixed
  address, because forward targets in PowerDNS are IP addresses and never names.
  That means the `backend` network gains a subnet (`172.29.0.0/24` by default)
  and is rebuilt, so every container restarts. Set `BACKEND_SUBNET` and
  `PDNS_STATIC_IP` together if that subnet collides with one your host uses.
- **`DNS_PORT` is now the recursor.** Add `AUTH_DNS_PORT=5300` if you want to
  keep querying the authoritative server directly.
- **A forward rule per zone appears.** The panel creates one for each
  authoritative zone, pointing at the authoritative server, so your zones stay
  answerable through the new front door. They are marked *local zone* on the
  Forwarding page and maintained for you.
- **The resolver is not open.** `RECURSOR_ALLOW_FROM` defaults to private
  networks and loopback. If clients on other networks query this server, widen
  it — to those networks, never to `0.0.0.0/0`.

### Staying authoritative-only

If you do not want a resolver at all, remove the `recursor` service from
`compose.yml`, unset `RECURSOR_API_URL` in the webui service, and publish the
authoritative server on `DNS_PORT` again. The Forwarding page then says it is
unavailable and the nav entry disappears; nothing else changes.

### One new column

The panel adds `role_locked` and `last_groups` to its `users` table, so a role
an administrator sets by hand is no longer overwritten by the directory's group
mapping at the next sign-in. Both are added automatically at start-up — watch
for `added missing column users.role_locked` in the log. Existing rows get the
defaults, so nothing changes for accounts you have not touched.

## Upgrading the app

The ordinary case, and the safe one:

```bash
docker compose pull
docker compose up -d
```

The panel creates and migrates its own tables at start-up, in the `pdnsadmin`
schema, so there is nothing to run by hand. Watch it come up:

```bash
docker compose logs -f app
```

You want `database schema is up to date` followed by gunicorn booting its
workers. Sessions survive the restart: the session key is on the `app-data`
volume.

One image is published to Docker Hub, `timothestoifl24/nomina`. Every merge
to `main` publishes `latest` and a commit SHA tag; every release additionally
publishes the version, so `1.0.0` names a build whose contents will never
change, `1.0` follows that series' patch releases and `1` follows the major
version — which is what `compose.yml` uses by default. A new image never
changes the PostgreSQL major version within a 1.x series.

Pin a version in production and move it deliberately, in `.env`:

```bash
NOMINA_VERSION=1.0.0
```

`latest` is fine for a lab and a poor idea in production, where an unattended
`docker compose pull` should never be able to change what you are running.

### Architectures

Every published tag is a manifest list covering **`linux/amd64`** and
**`linux/arm64`**, so `docker pull` and `docker compose pull` select the right
build for the machine with nothing to configure. That covers x86-64 servers,
AWS Graviton, Ampere, a Raspberry Pi 4 or 5 running a 64-bit OS, and Apple
silicon under Docker Desktop.

`arm64` and `aarch64` are two names for one architecture — `aarch64` is what
ARM calls the 64-bit ISA and what `uname -m` prints, `arm64` is what Docker and
the Linux kernel call it. If your machine reports `aarch64`, the `linux/arm64`
image is the one it will pull. There is no separate `aarch64` image to look for.

Check what a tag actually contains:

```bash
docker buildx imagetools inspect docker.io/timothestoifl24/nomina:2.0.0
```

32-bit ARM (`armv7`/`armhf`) is not published. Nothing in the stack rules it
out, but nothing tests it either, and PowerDNS with PostgreSQL is a poor fit
for the memory those boards have.

What changed between two versions is in the
[changelog](https://github.com/timothestoifl24/nomina/blob/main/CHANGELOG.md),
and each [release](https://github.com/timothestoifl24/nomina/releases) repeats
it with the full list of merged pull requests.

## Upgrading PowerDNS

PowerDNS comes with the image: a new image brings whatever Debian trixie
currently ships, which stays within PowerDNS Authoritative 4.9.x. DNS is
unavailable for the second or two the container takes to restart. If that
matters, run a second nameserver — which is what the `NS` set on every zone is
promising anyway.

### Moving to a new major version

This is the one that needs care. **The gpgsql schema changes between major
versions, and nothing migrates it automatically.** `db-bootstrap` loads
`schema/powerdns.sql` only into a database that has no PowerDNS tables yet;
it never alters an existing one.

1. Read the [upstream upgrade notes](https://doc.powerdns.com/authoritative/upgrading.html)
   for every version you are stepping over — they list the exact SQL.
2. Take a dump (above).
3. Apply the schema changes as the role that owns the tables:
   ```bash
   docker compose exec -T app db-psql --as pdns < 4.9-to-4.10.sql
   ```
4. Move to the image that carries the new PowerDNS, and restart.
5. Verify: `dig @127.0.0.1 example.com SOA` and, for a signed zone,
   `dig @127.0.0.1 example.com DNSKEY +dnssec`.

## Upgrading PostgreSQL

Minor releases (19.0 → 19.1) arrive with a new image and need nothing.

A **major** version cannot be taken by swapping binaries: PostgreSQL will not
start against a data directory written by another major. Each major keeps its
cluster in its own subdirectory of the `postgres` volume
(`/var/lib/postgresql/19/data`), and an image with a new major refuses to
start next to the old cluster unless a dump is waiting to be imported — so the
stack can never come up empty by accident. The upgrade is a dump and import:

```bash
# On the old image:
docker compose exec -T app db-dump > pdns-before-pg-upgrade.sql
docker compose run --rm --no-deps -T --entrypoint sh app \
  -c 'cat > /var/lib/powerdns/import/pdns.sql' < pdns-before-pg-upgrade.sql

# Then move to the new image and start it:
docker compose pull && docker compose up -d
docker compose logs app | grep db-bootstrap      # "import finished"
```

The old cluster stays where it was, untouched, until you remove it:

```bash
docker compose exec app rm -rf /var/lib/postgresql/19
```

With an external database, its major version is yours to manage; the stack
works with any supported PostgreSQL release.

## Moving from the Kubernetes manifests to compose

v1.3.0 shipped Kubernetes manifests; they were removed again after it, and
compose is the one supported way to run the stack. A cluster still running
them moves over with its data, but two things live outside the database and
need carrying across by hand:

- **The panel's `SECRET_KEY`.** Sign-in provider secrets stored through the
  web UI are encrypted with a key derived from it (see
  [Rotating secrets](#rotating-secrets)). Starting compose with a newly
  generated key leaves every one of them unreadable after the restore.
- **Your own forward rules and the global forwarders.** The recursor keeps
  them in its own volume, not in PostgreSQL. The panel re-creates only the
  rules for the zones it is authoritative for — pointed at compose's address
  for the authoritative server — so anything else you added has to be entered
  again. Copying the recursor's `apizones` file across is not a shortcut: it
  would carry the old rules for your zones too, pointing at the cluster's
  address, and the panel never overwrites a rule that points somewhere else.

Run this from a fresh clone, on a machine whose `kubectl` reaches the
cluster:

```bash
# 1. The panel's key, so the restored provider secrets stay readable.
#    generate-secrets.sh keeps an existing file and creates the others.
mkdir -p secrets && chmod 0700 secrets
kubectl -n powerdns get secret powerdns-secrets \
  -o jsonpath='{.data.webui_secret_key}' | base64 -d > secrets/webui_secret_key
chmod 0644 secrets/webui_secret_key
./scripts/generate-secrets.sh

# 2. The forward rules the panel does not manage itself, and the global
#    forwarders. Rules for your own zones are left out: the panel rebuilds them.
kubectl -n powerdns exec deploy/webui -- python -c '
from app import create_app
from app.recursor import client_from_config, local_zone_target
app = create_app()
ours = local_zone_target(app.config)
for z in client_from_config(app.config).forward_zones():
    if tuple(z.servers) != (ours,):
        recurse = "yes" if z.recursion_desired else "no"
        print(f"{z.display_name}: {z.servers_text}  (ask the forwarder to recurse: {recurse})")
' | tee forward-rules.txt

# 3. The database: zones, records, DNSSEC keys, users, grants, audit log.
kubectl -n powerdns exec db-0 -- pg_dump -U postgres -d pdns --clean --if-exists > pdns-k8s.sql

# 4. Hand the dump to compose, then start it. It is imported into the new
#    database on the first start, before the panel runs.
docker compose -f compose.yml -f compose.secrets.yml run --rm --no-deps -T \
  --entrypoint sh app -c 'cat > /var/lib/powerdns/import/pdns.sql' < pdns-k8s.sql
docker compose -f compose.yml -f compose.secrets.yml up -d
docker compose logs app | grep db-bootstrap      # "import finished"
```

The import stops at the first error, and start-up stops with it rather than
running the panel against a half-loaded database. If it fails, fix the cause —
usually an incomplete `pdns-k8s.sql` from step 3 — then `docker compose down
-v` and repeat step 4.

Then open **Forwarding** in the panel. Opening it re-creates the rules for
your own zones against compose's address. Add each line of
`forward-rules.txt` back: the zones under **Forward zones**, with the same
servers and the same *Ask the forwarder to recurse* setting, and the
**Global forwarders** line in that form.

Sign in with your existing account: the restore brings the cluster's users
back, so the password `generate-secrets.sh` printed is not used. Check the
result as in [Checking the result](#checking-the-result), then remove the
cluster.

## Rotating secrets

Generated secrets live in the `app-data` volume, in
`/var/lib/powerdns/secrets`. To rotate a generated one, delete the file and
restart; a new one is created. With your own files, replace the file and
restart.

| Secret | How |
| --- | --- |
| `pdns_api_key` / `recursor_api_key` | Delete or replace, then `docker compose restart app`. Both sides of each API read the same file, so they always agree. |
| `webui_secret_key` | Delete or replace, then restart `app`. Every session is invalidated — and so is every stored provider secret, see below. |
| `webui_admin_password` | Only used while the user table is empty. After that, change the password in the panel under **My profile**. |
| `pdns_db_password` / `webui_db_password` | Delete or replace, then restart. The container sets the role's password from the file on every start — with the embedded database, and with an external one when `DB_ADMIN_USER` is set. Without admin credentials, change it in PostgreSQL first (`ALTER ROLE … PASSWORD …`), then the file. |

::: danger Rotating `SECRET_KEY` invalidates stored provider secrets
Sign-in provider secrets — OAuth client secrets, LDAP bind passwords, SAML
private keys — are encrypted with a key derived from `SECRET_KEY`. Replacing
the session key makes them unreadable. The panel says so plainly on
the provider page rather than failing at sign-in, and re-entering each secret
fixes it, but plan the rotation for a moment when you have those values to hand.

Providers configured in `.env` are unaffected: they are never encrypted, because
they are never stored.
:::

## Rolling back

Since the panel migrates its own schema forward, a rollback to an older panel
image can meet tables it does not expect. The reliable route is the dump:

```bash
docker compose down -v
NOMINA_VERSION=<previous-version> docker compose run --rm --no-deps -T \
  --entrypoint sh app -c 'cat > /var/lib/powerdns/import/pdns.sql' < pdns-before-upgrade.sql
NOMINA_VERSION=<previous-version> docker compose up -d
```

Which is the real argument for taking the dump before you upgrade, not after
something goes wrong.

## Checking the result

```bash
curl -s http://localhost:9191/readyz
dig @127.0.0.1 example.com SOA +short
```

`readyz` returning `{"database": true, "powerdns": true}` and a zone answering
its SOA means both halves came back. The panel's version is in the footer of
every page and in `/healthz`.
