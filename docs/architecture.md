---
title: Architecture
description: How the one container is put together — the processes inside it, the order they start in, how a DNS query and an API call travel through it, and where the data lives with an embedded or an external PostgreSQL.
---

# Architecture

Everything runs in **one container**, built for `linux/amd64` and
`linux/arm64`: dnsdist, the PowerDNS Recursor, the PowerDNS Authoritative
Server, the admin panel with its REST API, and PostgreSQL 19. Only dnsdist
(port 53, plus the encrypted ports when enabled) and the panel (port 8080,
published as 9191) face the network. Every API and the database listen on the
container's loopback.

## The container

```mermaid
flowchart TB
  clients(["DNS clients<br/>53 udp/tcp · 853 · 443"])
  people(["browser · API clients<br/>9191 → 8080"])
  prom(["Prometheus"])

  subgraph box["powerdns container · s6-overlay"]
    direction TB
    dnsdist["<b>dnsdist</b><br/>0.0.0.0:53<br/>ACL · rate limits · rules<br/>DoT · DoH · DoQ · DoH3 · DNSCrypt"]
    recursor["<b>Recursor</b><br/>127.0.0.1:5301"]
    auth["<b>Authoritative</b><br/>:5300"]
    panel["<b>Admin panel</b><br/>Flask + gunicorn :8080<br/>REST API /api/v1 · Swagger UI /api/docs"]
    jobs["panel-jobs<br/>blocklist refresh"]
    acme["acme<br/>lego, certificates"]
    pg[("<b>PostgreSQL 19</b><br/>127.0.0.1:5432")]
  end

  upstream(["upstream forwarders<br/>or the root servers"])

  clients --> dnsdist
  dnsdist -->|"recursion from your networks<br/>PROXY protocol"| recursor
  dnsdist -->|"everything else<br/>PROXY protocol"| auth
  recursor -->|"your own zones"| auth
  recursor --> upstream
  people --> panel
  prom -->|"/metrics/*"| panel
  panel -->|"HTTP API :8081"| auth
  panel -->|"HTTP API :8082"| recursor
  panel -->|"HTTP API :8083 · console"| dnsdist
  jobs --> dnsdist
  acme --> dnsdist
  auth -->|"role pdns · schema public"| pg
  panel -->|"role pdnsadmin · schema pdnsadmin"| pg
```

| Process | Listens on | Job |
| --- | --- | --- |
| dnsdist | `:53`, `:853`, `:443`, `:8443`; API `127.0.0.1:8083` | The front door. Recursive queries from `RECURSOR_ALLOW_FROM` go to the recursor, everything else to the authoritative server. |
| Recursor | `127.0.0.1:5301`; API `127.0.0.1:8082` | Resolves and forwards for your own networks; answers your zones by asking the authoritative server. |
| Authoritative | `:5300`; API `127.0.0.1:8081` | Holds your zones, signs them, answers only for them. |
| Admin panel | `:8080` | The UI and the REST API. Never writes DNS data itself: every change is a call to the PowerDNS API. |
| PostgreSQL 19 | `127.0.0.1:5432`, unix socket | Both halves of the data. Idle with `DB_MODE=external`. |

## Embedded or external PostgreSQL

`DB_MODE` decides where the data lives. Nothing else about the container
changes: the same two roles, the same two schemas, the same start-up checks.

```mermaid
flowchart LR
  subgraph internal["DB_MODE=internal · default"]
    direction TB
    i_auth["Authoritative"] --> i_pg
    i_panel["Panel"] --> i_pg
    i_pg[("PostgreSQL 19<br/>in the container<br/>volume: postgres")]
  end
  subgraph external["DB_MODE=external"]
    direction TB
    e_auth["Authoritative"] -->|"DB_HOST:DB_PORT<br/>DB_SSLMODE"| e_pg
    e_panel["Panel"] -->|"DB_HOST:DB_PORT<br/>DB_SSLMODE"| e_pg
    e_pg[("your PostgreSQL<br/>RDS · Cloud SQL · cluster<br/>or compose.postgres.yml")]
    e_idle["embedded server<br/>idle"]
  end
```

With an external server, `DB_ADMIN_USER` decides who sets it up: the
container (it creates the database and roles) or you (it only creates tables).
[External PostgreSQL](/setup/#external-postgresql) has both walkthroughs.

### Roles and schemas

```mermaid
flowchart LR
  pdns(["role <b>pdns</b><br/>NOSUPERUSER"]) -->|owns| public["schema <b>public</b><br/>domains · records · cryptokeys<br/>domainmetadata · tsigkeys · comments"]
  admin(["role <b>pdnsadmin</b><br/>NOSUPERUSER"]) -->|owns| panelschema["schema <b>pdnsadmin</b><br/>users · zone_access · audit_log<br/>app_settings · api_tokens · dnsdist_*"]
  pdns -. "permission denied" .-x panelschema
  admin -. "permission denied" .-x public
  su(["postgres / DB_ADMIN_USER<br/>bootstrap and dumps only"]) -->|creates| pdns
  su -->|creates| admin
```

Neither application role can read the other's tables, and CI proves it on
every push. The panel never needs PowerDNS's tables: it changes DNS data only
through the PowerDNS API.

## Start-up order

s6-overlay starts the services in dependency order and stops the container if
a one-shot step fails, so a half-working stack never looks healthy.

```mermaid
flowchart TD
  secrets["<b>init-secrets</b> · oneshot<br/>generate missing passwords and keys"]
  pg["<b>postgres</b><br/>internal: initdb on first start, then run<br/>external: idle"]
  ready["<b>db-ready</b> · oneshot<br/>wait until the database accepts connections"]
  boot["<b>db-bootstrap</b> · oneshot<br/>database, roles, passwords, grants<br/>import a dump into a new database<br/>load the PowerDNS schema if missing"]
  pdns["<b>pdns</b> · authoritative"]
  rec["<b>recursor</b>"]
  dd["<b>dnsdist</b>"]
  web["<b>webui</b><br/>panel tables, first-run admin, gunicorn"]
  jobs["<b>panel-jobs</b>"]
  acme["<b>acme</b>"]

  secrets --> pg --> ready --> boot
  boot --> pdns
  secrets --> rec
  secrets --> dd
  boot --> web
  pdns --> web
  rec --> web
  dd --> web
  web --> jobs
  pdns --> acme
  dd --> acme
```

`db-bootstrap` runs on every start and is idempotent: it is also how a rotated
role password reaches the database, and how drift in ownership or grants is
put right.

## A DNS query

```mermaid
sequenceDiagram
  autonumber
  participant C as Client
  participant D as dnsdist :53
  participant R as Recursor :5301
  participant A as Authoritative :5300
  participant U as Upstream

  C->>D: www.example.com A (RD=1, from 192.168.1.20)
  Note over D: ACL, rate limit, rules, blocklists
  alt recursion requested by one of your networks
    D->>R: PROXY header + query
    alt a zone this stack hosts
      R->>A: forwarded query
      A-->>R: authoritative answer
    else anything else
      R->>U: resolve or forward
      U-->>R: answer
    end
    R-->>D: answer
  else no recursion, or not one of your networks
    D->>A: PROXY header + query
    A-->>D: answer for your zones, REFUSED otherwise
  end
  D-->>C: answer
```

The PROXY protocol header carries the real client address, so both servers'
own access lists and logs see who actually asked.

## An API call

The REST API acts with the permissions of the user who owns the token, and
writes the same audit log as the UI.

```mermaid
sequenceDiagram
  autonumber
  participant X as API client
  participant P as Panel /api/v1
  participant DB as PostgreSQL (pdnsadmin)
  participant A as Authoritative API :8081

  X->>P: PATCH /api/v1/zones/example.com./records<br/>Authorization: Bearer pda_…
  P->>DB: look up the token hash, its user, role and zone grants
  alt unknown, expired or revoked token
    P-->>X: 401 problem+json
  else role or grant missing
    P-->>X: 403 problem+json
  else allowed
    P->>A: PATCH rrsets (validated)
    A-->>P: 204
    P->>DB: audit_log (via=api, token prefix)
    P-->>X: 200 the zone's new records
  end
```

[REST API](/api) has the endpoints, tokens and examples.

## Volumes

| Volume | Path | Holds |
| --- | --- | --- |
| `postgres` | `/var/lib/postgresql` | The embedded cluster, one subdirectory per major version (`19/data`). Not used with `DB_MODE=external`. |
| `app-data` | `/var/lib/powerdns` | Generated secrets, dnsdist state, TLS material, `import/` for a dump to restore. |
| `recursor-api` | `/var/lib/powerdns-recursor/api` | Forward zones, written by the recursor itself. |
