# Changelog

Notable changes to this stack, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[semantic versioning](https://semver.org/spec/v2.0.0.html).

Each released version is also a
[GitHub release](https://github.com/timothestoifl24/nomina/releases), where
the entry below is followed by the full list of merged pull requests, generated
from their labels. Upgrade instructions live in
[Upgrading](https://nomina.timothestoifl24.dev/upgrading).

## [Unreleased]

## [1.0.1] — 2026-12-22

Security release. Upgrade with `docker compose pull && docker compose up -d`;
there are no schema changes.

### Security

- **CVE-2026-140097** (GHSA-p4f5-76q4-ffq7): the documentation site's build
  tooling used vite 6.4.5, whose dev server could be made to run arbitrary
  code when it was exposed to the network. Updated to vite 6.4.6. The panel
  and the container image are not affected; this only concerned running the
  docs dev server.
- **LDAP with StartTLS** no longer sends the service account password before
  TLS is up: the connection is upgraded first and bound afterwards. If you
  used StartTLS, consider rotating that password.
- **Request bodies are limited** to 16 MiB (`MAX_CONTENT_LENGTH`, in bytes),
  since forms are parsed before sign-in.
- **Open redirect fixed:** a `next` or SAML `RelayState` value on the panel's
  own host can no longer turn into a link to another site.
- **API tokens are revoked when a user's password is changed or reset**, so a
  reset locks out whoever held the old password. Automation using those
  tokens needs new ones.

## [1.0.0] — 2026-12-13

First release of Nomina, the successor to PowerDNS Admin 1.x (that project is
archived; its history stays in the old repository). Same data and features,
packaged so that installing it is one command and a browser. Coming from
PowerDNS Admin 1.x? Read
[Migrating from PowerDNS Admin 1.x](https://nomina.timothestoifl24.dev/upgrading#migrating-from-powerdns-admin-1-x)
first — it is a short procedure (a dump, then an import on the first start),
but it is not `docker compose pull`.

### Differences from PowerDNS Admin 1.x

- **dnsdist is the front door on port 53.** It sends recursive queries from
  `RECURSOR_ALLOW_FROM` networks to the recursor and everything else to the
  authoritative server, rate limited per client (`DNSDIST_MAX_QPS_PER_IP`,
  default 50/s). `DNSDIST_ACL` (default: the recursion list, so nothing opens
  up) is who may query at all; set it to `0.0.0.0/0,::/0` to serve your zones
  publicly without becoming an open resolver. Both servers still see the real
  client address through the PROXY protocol. The recursor moves to
  `127.0.0.1:5301`.
- **One container instead of four.** dnsdist, the authoritative server, the
  recursor, the panel and **PostgreSQL 19** now run in one image,
  `docker.io/timothestoifl24/nomina`, for `linux/amd64` and `linux/arm64`,
  supervised by s6-overlay. The compose service is `app`. PostgreSQL, the
  authoritative server's API and the recursor's listen on loopback only; the
  authoritative server is on `127.0.0.1:5300` (published on the host's
  loopback as before).
- **The database moves as a dump.** Nomina never mounts 1.x's `pgdata` volume:
  it ran PostgreSQL on Alpine, whose C library sorts text differently, so its
  data files cannot be reused safely. Dump 1.x, drop the dump into the new
  `import/` directory and start Nomina; the old volume stays as your rollback.
- `DB_SUPERUSER`, the `db_superuser_password` secret, the `db-secrets` volume
  and the separate `powerdns-db` image are gone. The embedded database has no
  superuser password; it is administered over its own socket.
- **Images move to Docker Hub.** Nothing new is published to `ghcr.io`; the
  1.x images stay there. Releases are tagged `1.0.0`, `1.0` and `1`, and
  `compose.yml` follows `1` by default (`NOMINA_VERSION` pins it).
- **`compose.yml` no longer builds.** It pulls the published images;
  `compose.build.yml` builds them from a checkout instead.
- **Secrets are generated on the first start.** A 1.x stack must start Nomina
  with `compose.secrets.yml` so the existing database passwords are used.
- `BACKEND_SUBNET` and `PDNS_STATIC_IP` are gone; there is no fixed-address
  network any more.
- `SITE_NAME` is gone, and the setup wizard no longer asks for an instance
  name: the panel always shows the Nomina logo and name.

### Added

- **REST API with OpenAPI 3.1 and Swagger UI.** Everything the panel does,
  over HTTP at `/api/v1`: zones and records (with `If-Match` against lost
  updates), DNSSEC, forwarding, dnsdist pools, backends, rules, blocklists and
  settings, users, zone grants, the audit trail and tokens. Personal API
  tokens (`pda_…`, read or write, expiring, hashed at rest) are created on the
  Profile page and act as their owner, with the same roles, zone grants,
  validation and audit trail as the forms; `API_BOOTSTRAP_TOKEN` creates one
  for unattended set-ups. Errors are RFC 9457 problem details. Swagger UI is
  served from the image at `/api/docs`, and the document is at
  `/api/v1/openapi.json` and in the docs. `API_ENABLED`, `API_DOCS_ENABLED`,
  `API_TOKEN_MAX_DAYS`.
- **External PostgreSQL** (`DB_MODE=external`, `compose.external-db.yml`,
  `compose.postgres.yml`): use a managed platform, a cluster or a container of
  its own instead of the embedded database. With `DB_ADMIN_USER` the container
  creates the database and both unprivileged roles itself; without it, it
  uses ones you created and never holds admin credentials. TLS through
  `DB_SSLMODE` and `DB_SSLROOTCERT_FILE`, for PowerDNS and the panel alike.
- **`db-dump`, `db-psql` and dump import**: one backup command for either
  mode, and restoring a dump is dropping it in `import/` before the first
  start. A new PostgreSQL major in a future image refuses to start next to the
  old cluster unless a dump is waiting, so it can never come up empty.
- `POSTGRES_SETTING_<name>` passes any setting to the embedded PostgreSQL.
- **Traffic management with dnsdist 2.1** (from repo.powerdns.com, so DoQ and
  DoH3 are available). A new **Traffic** section manages it, every change
  validated by dnsdist and applied live: load balancing with pools,
  policies, health checks and failover pools; extra plain/DoT/DoH servers;
  ordered query and response rules; CDB-backed blocklists and allow-lists
  from text or URLs; dynamic blocks; ECS; dnstap and protobuf logging;
  custom Lua with revisions; live top clients, names and query search.
- **Encrypted DNS**: DNS over TLS, HTTPS, QUIC and HTTP/3, and DNSCrypt
  (`compose.encrypted-dns.yml`). Certificates are your own, Let's Encrypt
  through lego (`ACME_DOMAINS`, DNS-01 against this stack's own PowerDNS by
  default), or self-signed until you choose.
- **Prometheus metrics** for dnsdist, the recursor and the authoritative
  server at `/metrics/*`, behind a generated token.
- **Setup wizard.** A fresh install opens `/setup`, which creates the first
  administrator, names the instance and sets the default nameservers. It is
  guarded by a one-time setup token printed in the container log, so whoever
  reaches the page first cannot claim the instance, and answers 404 once any
  user exists. `BOOTSTRAP_ADMIN_PASSWORD` still creates the administrator
  headlessly; `SETUP_TOKEN` and `SETUP_WIZARD` tune the rest.
- **Zero-configuration install.** `docker compose up -d` is the whole install:
  the container generates the database role passwords, the API keys and the
  session key into its volume, and sets the roles' passwords from those files
  on every start. Anything set
  through `FOO` / `FOO_FILE` is used as is and never overwritten.
- **New look.** A new logo and favicon, a blue-and-teal palette, Inter for text
  and JetBrains Mono for record data, and Font Awesome icons throughout. The
  dashboard has a *Services* card with the health of every part, record types
  are colour-coded, and long record values have a copy button.
- **Automatic forward-rule migration.** Local-zone forward rules still pointing
  at a previous authoritative address (`PDNS_DNS_PREVIOUS_ADDRESSES`, default
  the 1.x `172.29.0.10`) are moved to the new one, and the sync now also runs
  once at start-up.
- A redesigned documentation site at
  [nomina.timothestoifl24.dev](https://nomina.timothestoifl24.dev), in line
  with the other timothestoifl24.dev projects.

### Changed

- Sign-in provider icons are Font Awesome names (`fa-brands fa-github`). Stored
  1.x Tabler names (`ti-brand-github`) are mapped and keep working.

### Removed

- **Kubernetes support**, added in 1.3.0. `deploy/kubernetes`,
  `scripts/k8s-secrets.sh`, the Kubernetes page of the documentation and the
  CI job that validated the manifests are gone; compose is again the one
  supported way to run the stack. Nothing changes for a compose deployment.
  A cluster running the 1.3.0 manifests keeps running, but nothing here
  maintains them any more. Moving it to compose takes more than the database:
  the panel's `SECRET_KEY` has to come along, or every sign-in provider secret
  stored through the web UI becomes unreadable, and the recursor keeps your own
  forward rules and the global forwarders in its volume rather than in
  PostgreSQL, so they have to be noted and entered again. The steps are in
  [Upgrading](https://nomina.timothestoifl24.dev/upgrading#moving-from-the-kubernetes-manifests-to-compose).

### Fixed

- Two administrators saving Traffic settings at the same moment can no longer
  lose one of the changes: every change that rewrites `managed.lua` now runs
  one at a time across workers. A blocklist is downloaded before that lock is
  taken, so a slow list server cannot hold up other changes.
- A restore from a dump is a single transaction. A container stopped halfway
  through an import used to leave a partly loaded database that the next start
  treated as finished; now nothing is kept and the import runs again.
- Renaming a forward zone saves the new rule before removing the old one, so a
  rejected rename no longer leaves the name without a rule.
- Saving a zone's settings no longer rewrites the NS and SOA records when they
  have not changed, and when it does, disabled records and comments are kept.
- Renaming a pool through the API now renames it, and moves its backends,
  failover chains and the rules that name it. Built-in pools cannot be renamed.

### Security

- Signing in through a second identity provider with an existing account's
  username no longer takes that account over.
- `DNS_NAT_SOURCE`: name the address a container runtime rewrites clients to
  (Docker Desktop, Podman machine, rootless port forwarders) so it never gets
  recursion or a rate-limit exemption. See "Source NAT" in the setup guide.
- dnsdist no longer runs the panel-written `managed.lua` as root.
- Renaming a record can no longer lose it when PowerDNS rejects the new set.
- Signing out, changing your password, or an administrator resetting it now
  ends every other session of that account, including copied cookies.
  **Everyone is signed out once after upgrading.**
- The sign-in and API-token throttles now keep their counts in the database,
  so the limits are exact across gunicorn workers (they were per worker), and
  a new per-address budget, `LOGIN_MAX_ATTEMPTS_PER_IP` (default 50), stops
  password spraying across many usernames.
- **The panel now listens on `127.0.0.1` by default** (`WEBUI_BIND_ADDRESS`):
  it speaks plain HTTP, so the old `0.0.0.0` default sent passwords and
  session cookies across the network in clear text. Use a TLS reverse proxy
  or an SSH tunnel, or set `WEBUI_BIND_ADDRESS` deliberately. See Upgrading.
- ACME renewals no longer fail after the first deploy: the fallback no longer
  picks up its own `live.crt` and copies it onto itself.
- Racing session invalidations (a password change against an admin reset)
  can no longer reuse a version and leave a session alive.
- The panel can no longer read the PowerDNS database password, and no longer
  receives the database superuser credentials (`DB_ADMIN_PASSWORD`,
  `POSTGRES_PASSWORD`) or, after start-up, `BOOTSTRAP_ADMIN_PASSWORD`.

[Unreleased]: https://github.com/timothestoifl24/nomina/compare/v1.0.1...HEAD
[1.0.1]: https://github.com/timothestoifl24/nomina/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/timothestoifl24/nomina/releases/tag/v1.0.0
