---
title: Build from source
description: Build both images from a checkout with Docker or Podman, run the test suite, and work on the panel.
---

# Build from source

You only need this to change the code or to build images for an architecture
Docker Hub does not carry. Everyone else should use the
[published images](/setup/).

## Build and run

```bash
git clone https://github.com/timothestoifl24/nomina.git
cd powerdns
docker compose -f compose.yml -f compose.build.yml up -d --build
```

`compose.build.yml` swaps the Docker Hub image for a local build of the same
Dockerfile CI publishes (`Dockerfile`, built from the repository root). It
builds for the machine you are on: `amd64` or `arm64`, natively.

The first build takes a few minutes: Debian packages for PowerDNS, PostgreSQL
19 from the PGDG repository, Python wheels for the panel, and the front-end
assets (Tabler, Font Awesome, Inter, JetBrains Mono, Swagger UI), which are downloaded once at build time and baked into the
image so the panel never loads anything from a CDN.

With Podman, the same works through `podman compose`, or build the image on
its own:

```bash
podman build -t localhost/powerdns:dev .
# the other architecture, under emulation (slow; CI builds both natively)
podman build --platform linux/amd64 -t localhost/powerdns:dev-amd64 .
```

Every `FROM` names its registry in full (`docker.io/library/...`) because
Podman has no implicit `docker.io`. Keep it that way if you swap a base image.

## What is in the image

```
Dockerfile                 three stages: assets + s6-overlay, Python deps, runtime
rootfs/
├── etc/s6-overlay/s6-rc.d init-secrets, postgres, db-ready, db-bootstrap,
│                          pdns, recursor, dnsdist, webui, panel-jobs, acme
└── usr/local/bin/         init-secrets, postgres-start, db-bootstrap, db-dump,
                           db-psql, healthcheck, dnsdist/ACME helpers
schema/powerdns.sql        the PowerDNS gpgsql schema, loaded by db-bootstrap
pdns/                      entrypoint and pdns.conf template (Authoritative, :5300)
recursor/                  entrypoint and recursor.yml template (Recursor, :5301)
webui/                     the Flask panel, its REST API and their tests
branding/                  logo, favicon and palette — the source of truth
```

[s6-overlay](https://github.com/just-containers/s6-overlay) supervises every
process in dependency order — secrets, then the database, then PowerDNS and
dnsdist, then the panel; [Architecture](/architecture#start-up-order) draws
it. If any of them exits it is restarted; if start-up itself fails the
container stops, so the failure is visible rather than a half-working stack.

## Run the tests

```bash
cd webui
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest ruff
pytest
ruff check app tests && ruff format --check app tests
```

The suite runs against SQLite and fake PowerDNS / Recursor APIs, so it needs
nothing else running. CI additionally runs the end-to-end smoke test in
`.github/workflows/ci.yml` against a real stack on amd64 and arm64, and the
database scenarios — external with and without admin credentials, and
restoring a dump — from `.github/scripts/smoke-db.sh`, which runs locally too:

```bash
.github/scripts/smoke-db.sh external-admin
COMPOSE="podman compose" ENGINE=podman .github/scripts/smoke-db.sh import
```
