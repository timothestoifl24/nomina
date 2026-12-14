<p align="center">
  <a href="https://nomina.timothestoifl24.dev">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="branding/logo-wordmark-dark.svg">
      <img src="branding/logo-wordmark-light.svg" alt="Nomina" height="72">
    </picture>
  </a>
  <br><br>
  <strong>Authoritative DNS, forwarding and DNSSEC with a web admin panel, from one container.</strong>
  <br><br>
  <a href="https://github.com/timothestoifl24/nomina/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/timothestoifl24/nomina?style=for-the-badge&label=version&color=3D348B&logo=github&logoColor=white"></a>
  <a href="https://hub.docker.com/r/timothestoifl24/nomina"><img alt="Docker pulls" src="https://img.shields.io/docker/pulls/timothestoifl24/nomina?style=for-the-badge&color=3D348B&logo=docker&logoColor=white"></a>
  <img alt="Architectures: amd64 | arm64" src="https://img.shields.io/badge/arch-amd64%20%7C%20arm64-1B1B3A?style=for-the-badge">
  <a href="LICENSE"><img alt="License: GPL-3.0" src="https://img.shields.io/badge/license-GPL--3.0-1B1B3A?style=for-the-badge"></a>
  <br><br>
  <a href="https://nomina.timothestoifl24.dev/setup/"><strong>Set it up</strong></a> &nbsp;·&nbsp;
  <a href="https://nomina.timothestoifl24.dev/guide">Guide</a> &nbsp;·&nbsp;
  <a href="https://nomina.timothestoifl24.dev/screenshots">Screenshots</a> &nbsp;·&nbsp;
  <a href="CHANGELOG.md">Changelog</a> &nbsp;·&nbsp;
  <a href="https://nomina.timothestoifl24.dev/dev/">Development docs</a>
</p>

Nomina runs PowerDNS, dnsdist and PostgreSQL in one container for amd64 and arm64, with a web admin
panel for zones, records, forwarding and DNSSEC. It starts with one command, or points at the
PostgreSQL you already run.

<p align="center">
  <img src="docs/public/screenshots/dashboard.png" alt="The Nomina dashboard" width="820">
</p>

<a href="https://ko-fi.com/Z4F028KJ68"><img src="https://img.shields.io/badge/Buy_me_a_coffee-3D348B?style=for-the-badge&logo=ko-fi&logoColor=white" alt="Buy me a coffee on Ko-fi"></a>

## <img src=".github/readme/star.svg" alt="" height="20" align="top"> Features

- **Zones and records** — native, primary and secondary zones, every common record type, comments,
  zone settings (NS, SOA timers), and linked reverse DNS that keeps itself in step with its A/AAAA record
- **Forwarding** — global forwarders and per-zone forward rules on the bundled PowerDNS Recursor,
  without making it an open resolver
- **dnsdist in front** — recursion only for your own networks, load balancing and failover across
  resolvers, rules, blocklists, dynamic blocks and live statistics, applied without a restart
- **Encrypted DNS** — DNS over TLS, HTTPS, QUIC and HTTP/3, and DNSCrypt, with a self-signed
  certificate, your own, or Let's Encrypt (ACME)
- **Metrics** — Prometheus for dnsdist, the recursor and the authoritative server; dnstap and
  protobuf query logging
- **DNSSEC** — sign a zone with one click and copy the DS records for your registrar
- **Sign-in your way** — local accounts, LDAP / Active Directory, OAuth 2.0 / OpenID Connect and
  SAML 2.0, with group-to-role mapping
- **Roles and an audit log** — admin, operator and user, per-zone grants, and an append-only record
  of every change
- **Built to be left running** — health-checked start-up, amd64 and arm64 images, no CDN, no telemetry

<a id="quick-setup"></a>

## <img src=".github/readme/rocket.svg" alt="" height="20" align="top"> Quick Setup

1. [Install Docker](https://docs.docker.com/get-docker/) with the Compose plugin, or Podman with
   `podman compose`. On Windows, run the commands below in [WSL](https://learn.microsoft.com/windows/wsl/install).
2. Create a folder, get the Compose file, generate the secrets and start the stack:

```bash
mkdir -p nomina && cd nomina
curl -fsSLO https://raw.githubusercontent.com/timothestoifl24/nomina/main/compose.yml
# Nothing to generate: Nomina creates every password and API key on its first start.
docker compose up -d
```

3. Open [http://localhost:9191](http://localhost:9191) and create the first administrator. The panel
   only listens on loopback: on a remote server, open it through `ssh -L 9191:127.0.0.1:9191 you@server`.
   The setup page asks for a one-time token, which the container printed when it started:

```bash
docker compose logs app | grep -A2 "setup token"
```

To update later, run `docker compose pull && docker compose up -d` in the same folder.

This is the bare minimum. See the [documentation](https://nomina.timothestoifl24.dev/setup/) for port 53
already being taken, a reverse proxy, TLS and your own secrets.

<a id="development"></a>

## <img src=".github/readme/code.svg" alt="" height="20" align="top"> Development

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

CI runs the unit tests, ShellCheck and an end-to-end smoke test that starts the real compose stack on
amd64 and arm64, completes the setup wizard and resolves records over DNS, plus the database
scenarios: an external PostgreSQL with and without admin credentials, and restoring a dump. Details
are in [Build from source](https://nomina.timothestoifl24.dev/setup/source).

## <img src=".github/readme/sitemap.svg" alt="" height="20" align="top"> Architecture

```mermaid
flowchart TB
  clients(["DNS clients :53"])
  browser(["browser / API client :9191"])
  subgraph box["nomina — one container, amd64 + arm64, supervised by s6-overlay"]
    dnsdist["dnsdist :53<br/>ACL, rate limits, encrypted DNS"]
    recursor["Recursor<br/>127.0.0.1:5301"]
    auth["Authoritative<br/>:5300"]
    panel["Admin panel + REST API<br/>/api/v1, Swagger UI at /api/docs"]
    pg[("PostgreSQL 19<br/>127.0.0.1:5432")]
  end
  ext[("your PostgreSQL<br/>DB_MODE=external")]
  idp(["LDAP / Active Directory<br/>OAuth 2.0 / OIDC, SAML 2.0"])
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
  panel -->|"sign-in"| idp
```

| Image | Runs |
| --- | --- |
| [`timothestoifl24/nomina`](https://hub.docker.com/r/timothestoifl24/nomina) (`linux/amd64`, `linux/arm64`) | dnsdist 2.1, PowerDNS Recursor, PowerDNS Authoritative 4.9, the admin panel with its REST API, and PostgreSQL 19 — supervised by s6-overlay |

PostgreSQL is embedded by default and listens on the container's loopback only. To use your own — a
managed platform, a cluster or a container of its own — set `DB_MODE=external`; the container can
create the database and roles itself, or use ones you created
([External PostgreSQL](https://nomina.timothestoifl24.dev/setup/#external-postgresql)).

The panel never writes DNS data itself: every zone and record change goes through the PowerDNS HTTP
API, so serial bumping, DNSSEC signing and record validation stay where they belong. All three APIs
and the database listen on the container's loopback only, and the panel's database role cannot read
the PowerDNS tables (nor the other way round) — CI proves it on every push. The full picture,
including the [security model](https://nomina.timothestoifl24.dev/guide#the-security-model), is in
[Architecture](https://nomina.timothestoifl24.dev/architecture).

## <img src=".github/readme/code-pull-request.svg" alt="" height="20" align="top"> Contributing

Pull requests are welcome against the `develop` branch; official releases are made from `main`.
Please read [CONTRIBUTING.md](CONTRIBUTING.md) first.

Documentation for `develop` is available for preview at
[nomina.timothestoifl24.dev/dev](https://nomina.timothestoifl24.dev/dev/).

## <img src=".github/readme/life-ring.svg" alt="" height="20" align="top"> Getting Support

1. [Found a bug?](https://github.com/timothestoifl24/nomina/issues)
2. [Have a question?](https://github.com/timothestoifl24/nomina/discussions)
3. [Found a vulnerability?](https://github.com/timothestoifl24/nomina/security/advisories/new) See [SECURITY.md](.github/SECURITY.md).

## <img src=".github/readme/scale-balanced.svg" alt="" height="20" align="top"> License

Nomina is released under the [GNU General Public License v3.0](LICENSE).
