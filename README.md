<p align="center">
  <a href="https://nomina.timothestoifl24.dev">
    <img src="https://raw.githubusercontent.com/timothestoifl24/nomina/main/branding/icon.svg" alt="" width="96" height="96">
  </a>
</p>

<h1 align="center">Nomina</h1>

<p align="center">
  Authoritative DNS, forwarding and DNSSEC with a friendly admin panel —<br>
  PowerDNS, dnsdist and PostgreSQL in one container for amd64 and arm64,<br>
  started with one command — or pointed at the PostgreSQL you already run.
</p>

<p align="center">
  <a href="https://github.com/timothestoifl24/nomina/releases"><img alt="Release" src="https://img.shields.io/github/v/release/timothestoifl24/nomina?color=2F5BEA&label=release"></a>
  <a href="https://hub.docker.com/r/timothestoifl24/nomina"><img alt="Docker pulls" src="https://img.shields.io/docker/pulls/timothestoifl24/nomina?color=14B8A6&logo=docker&logoColor=white"></a>
  <a href="https://github.com/timothestoifl24/nomina/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/timothestoifl24/nomina/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="amd64 | arm64" src="https://img.shields.io/badge/arch-amd64%20%7C%20arm64-0F172A">
  <a href="LICENSE"><img alt="GPL-3.0" src="https://img.shields.io/badge/license-GPL--3.0-0F172A"></a>
</p>

<p align="center">
  <b><a href="https://nomina.timothestoifl24.dev">Documentation</a></b> ·
  <a href="https://nomina.timothestoifl24.dev/screenshots">Screenshots</a> ·
  <a href="https://nomina.timothestoifl24.dev/setup/">Setup</a> ·
  <a href="https://nomina.timothestoifl24.dev/upgrading">Upgrading</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

![The Nomina dashboard](docs/public/screenshots/dashboard.png)

## Quick start

You need Docker (or Podman) with the Compose plugin. Nothing to build, nothing
to prepare:

```bash
mkdir nomina && cd nomina
curl -fsSLO https://raw.githubusercontent.com/timothestoifl24/nomina/main/compose.yml
docker compose up -d
```

Open <http://localhost:9191> and follow the **setup wizard**. It asks for a
one-time setup token, which the container printed when it started:

```bash
docker compose logs app | grep -A2 "setup token"
```

Create your administrator, name your instance, add your first zone, and check
that DNS is answering:

```bash
dig @127.0.0.1 www.example.com A
```

Every password and API key is generated on the first start and kept on the
stack's volumes. Port 53 already taken, a reverse proxy, TLS, your own secrets:
see [Setup](https://nomina.timothestoifl24.dev/setup/).

## What you get

- **Zones and records** — native, primary and secondary zones, every common
  record type, comments, zone settings (NS, SOA timers), and linked reverse
  DNS that keeps itself in step with the A/AAAA record it belongs to.
- **Forwarding** — global forwarders and per-zone forward rules on the bundled
  PowerDNS Recursor, without making it an open resolver.
- **dnsdist in front** — recursion only for your own networks, authoritative
  answers for everyone you allow; load balancing and failover across
  resolvers, rules, blocklists, dynamic blocks and live statistics, all
  managed in the panel's **Traffic** section and applied without a restart.
- **Encrypted DNS** — DNS over TLS, HTTPS, QUIC and HTTP/3, and DNSCrypt, with
  a self-signed certificate, your own, or Let's Encrypt (ACME).
- **Metrics** — Prometheus for dnsdist, the recursor and the authoritative
  server; dnstap and protobuf query logging.
- **DNSSEC** — sign a zone with one click and copy the DS records for your
  registrar.
- **Sign-in your way** — local accounts, LDAP / Active Directory, OAuth 2.0 /
  OpenID Connect and SAML 2.0, with group-to-role mapping. Add providers in the
  panel or declare them in `.env`.
- **Roles and an audit log** — admin, operator and user, per-zone grants, and an
  append-only record of every change.
- **Built to be left running** — health-checked start-up, amd64 and arm64
  images, no CDN, no telemetry.

## How it fits together

```mermaid
flowchart TB
  clients(["DNS clients :53"])
  browser(["browser / API client :9191"])
  subgraph box["powerdns — one container, amd64 + arm64, supervised by s6-overlay"]
    dnsdist["dnsdist :53<br/>ACL, rate limits, encrypted DNS"]
    recursor["Recursor<br/>127.0.0.1:5301"]
    auth["Authoritative<br/>:5300"]
    panel["Admin panel + REST API<br/>/api/v1, Swagger UI at /api/docs"]
    pg[("PostgreSQL 19<br/>127.0.0.1:5432")]
  end
  ext[("your PostgreSQL<br/>DB_MODE=external")]
  clients --> dnsdist
  dnsdist -->|"recursion, your networks"| recursor
  dnsdist -->|"everything else"| auth
  recursor -->|"your zones"| auth
  browser --> panel
  panel -->|"HTTP APIs on loopback"| auth & recursor & dnsdist
  auth -->|"schema public"| pg
  panel -->|"schema pdnsadmin"| pg
  auth -.-> ext
  panel -.-> ext
```

| Image | Runs |
| --- | --- |
| [`timothestoifl24/nomina`](https://hub.docker.com/r/timothestoifl24/nomina) (`linux/amd64`, `linux/arm64`) | dnsdist 2.1, PowerDNS Recursor, PowerDNS Authoritative 4.9, the admin panel with its REST API, and PostgreSQL 19 — supervised by s6-overlay |

PostgreSQL is embedded by default and listens on the container's loopback
only. To use your own — a managed platform, a cluster or a container of its
own — set `DB_MODE=external`; the container can create the database and roles
itself, or use ones you created
([External PostgreSQL](https://nomina.timothestoifl24.dev/setup/#external-postgresql)).

The panel never writes DNS data itself: every zone and record change goes
through the PowerDNS HTTP API, so serial bumping, DNSSEC signing and record
validation stay where they belong. All three APIs and the database listen on
the container's loopback only, and the panel's database role cannot read the PowerDNS tables
(nor the other way round) — CI proves it on every push.

## Migrating from PowerDNS Admin 1.x

Your data carries over as a dump: Nomina imports it into its embedded
PostgreSQL on the first start, and leaves the 1.x volume untouched as your way
back.

```bash
docker compose exec -T db pg_dump -U postgres -d pdns --clean --if-exists > pdns-before-nomina.sql
docker compose down
git pull
docker compose -f compose.yml -f compose.secrets.yml run --rm --no-deps -T \
  --entrypoint sh app -c 'cat > /var/lib/powerdns/import/pdns.sql' < pdns-before-nomina.sql
docker compose -f compose.yml -f compose.secrets.yml up -d
```

Forward rules for your own zones are moved to the new internal address
automatically. Read [Migrating from PowerDNS Admin 1.x](https://nomina.timothestoifl24.dev/upgrading#migrating-from-powerdns-admin-1-x)
first — it has the backup command and the full list of what changed.

## Development

```bash
# Build the image from this checkout (your machine's architecture) and run it.
docker compose -f compose.yml -f compose.build.yml up -d --build     # or: podman compose

# The panel's tests: in-memory SQLite and fake PowerDNS/Recursor APIs.
cd webui
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest ruff
pytest && ruff check app tests && ruff format --check app tests
```

| Path | What it is |
| --- | --- |
| `Dockerfile`, `rootfs/` | The image: s6-overlay services, the embedded PostgreSQL (`postgres-start`, `db-bootstrap`, `db-dump`, `db-psql`), `init-secrets`, the healthcheck |
| `schema/` | The PowerDNS gpgsql schema |
| `pdns/`, `recursor/` | Entrypoints and config templates for the two PowerDNS servers |
| `webui/` | The Flask panel, its REST API and their tests |
| `compose.*.yml` | Overrides: local build, your own secrets, an external or separate PostgreSQL, encrypted DNS |
| `branding/` | Logo, favicon and palette — the source of truth for every copy |
| `docs/` | The documentation site (VitePress), published to nomina.timothestoifl24.dev |

CI runs the unit tests, ShellCheck and an end-to-end smoke test that starts the
real compose stack on amd64 and arm64, completes the setup wizard and resolves
records over DNS — plus the database scenarios: an external PostgreSQL with
and without admin credentials, and restoring a dump. Merges to `main` publish `latest`; a `v*` tag publishes the
version, `major.minor` and `major` tags to Docker Hub and creates the GitHub
release from the matching [CHANGELOG](CHANGELOG.md) section. Details are in
[Build from source](https://nomina.timothestoifl24.dev/setup/source).

## Security

Report vulnerabilities as described in [SECURITY.md](.github/SECURITY.md). The
security model — roles, CSRF, rate limiting, encrypted provider secrets, the
database role split — is described in the
[guide](https://nomina.timothestoifl24.dev/guide#the-security-model).

## Licence

GPL-3.0. See [LICENSE](LICENSE).
