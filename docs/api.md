# REST API

Everything the panel can do, you can also do over HTTP: zones and records,
DNSSEC, forwarding, the dnsdist Traffic settings, users and the audit trail.
It's the same code behind both. The API checks the same roles and zone
grants and the same validation as the forms, and it writes to the same
audit trail.

| | |
| --- | --- |
| Base URL | `https://<panel>/api/v1` |
| OpenAPI document | `/api/v1/openapi.json` (OpenAPI 3.1) |
| Interactive reference | `/api/docs` (Swagger UI, served from the image) |
| Authentication | `Authorization: Bearer pda_…` |
| Errors | `application/problem+json` ([RFC 9457](https://www.rfc-editor.org/rfc/rfc9457)) |

```mermaid
sequenceDiagram
  autonumber
  participant C as Your script
  participant A as Panel /api/v1
  participant S as Services (same as the UI)
  participant D as PowerDNS / recursor / dnsdist
  participant L as Audit log
  C->>A: Authorization: Bearer pda_…
  A->>A: token valid? owner active? write scope for changes?
  A->>S: call as the token's owner
  S->>S: role and zone grants, validation
  S->>D: apply the change
  S->>L: record it "[via api pda_…]"
  A-->>C: JSON, or problem+json
```

## Tokens

A token belongs to one user and acts as that user: the same role and the
same zones. Its scope limits it further:

- **read** tokens may only send `GET` requests.
- **write** tokens may do everything their owner's role allows.

Create one under **API tokens**: the button on *My profile*, or the entry in the user menu at the bottom of the sidebar. It's shown once, when you create
it. The panel stores only a SHA-256 hash of it, so a database dump doesn't
hand out API access. Every token expires: `API_TOKEN_MAX_DAYS` sets the
longest lifetime allowed, 365 days by default. On the same page you can
revoke a token and see when it was last used. Administrators can list and
revoke everyone's tokens through the API
(`GET /api/v1/tokens?all=true`, `DELETE /api/v1/tokens/{id}`).

Repeated requests with a bad token are throttled the same way failed
sign-ins are (`LOGIN_MAX_ATTEMPTS`, `LOGIN_LOCKOUT_SECONDS`), and the API
answers them with `429` and `Retry-After`.

The API never accepts the panel's session cookie. A browser can't be
tricked into sending a bearer token to another site, so the API doesn't
need a CSRF token.

### Unattended set-ups

For automation that runs before anyone signs in (CI, Terraform, Ansible),
set `API_BOOTSTRAP_TOKEN` (or `API_BOOTSTRAP_TOKEN_FILE`). The value must
start with `pda_` and be at least 36 characters long:

```bash
echo "API_BOOTSTRAP_TOKEN=pda_$(openssl rand -hex 24)" >> .env
```

When the first administrator exists (created by `BOOTSTRAP_ADMIN_PASSWORD`
or by the setup wizard), the panel creates a write token with that value for
them. Like the bootstrap password, it only acts while no token exists. Once
any token has been created the setting is ignored, so it can't bring back a
token you revoked. You can remove it from `.env` after the first start.

## Examples

```bash
PANEL=https://dns.example.com
TOKEN=pda_...   # from My profile
auth=(-H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json")
```

Create a zone, then add a record and its PTR in the paired reverse zone:

```bash
curl -fsS "${auth[@]}" -X POST "$PANEL/api/v1/zones" \
  -d '{"name": "example.com", "nameservers": ["ns1.example.com", "ns2.example.com"]}'

curl -fsS "${auth[@]}" -X PATCH "$PANEL/api/v1/zones/example.com/records" -d '{
  "rrsets": [
    {"name": "www", "type": "A", "changetype": "REPLACE", "ttl": 300,
     "records": ["192.0.2.10"], "reverse": true},
    {"name": "old", "type": "CNAME", "changetype": "DELETE"}
  ]}'
```

Make sure nobody changed the zone since you read it. `GET` returns an
`ETag`; send it back as `If-Match`, and a stale change is refused with
`412`:

```bash
etag=$(curl -fsS -D - -o /dev/null "${auth[@]}" "$PANEL/api/v1/zones/example.com" \
  | awk 'tolower($1) == "etag:" {print $2}' | tr -d '\r')
curl -fsS "${auth[@]}" -H "If-Match: $etag" -X PATCH \
  "$PANEL/api/v1/zones/example.com/records" -d '{"rrsets": [...]}'
```

Forward a domain to internal servers, and add a backend to a dnsdist pool:

```bash
curl -fsS "${auth[@]}" -X PUT "$PANEL/api/v1/forwarding/zones/corp.example" \
  -d '{"servers": ["10.0.0.53", "10.0.1.53"]}'

curl -fsS "${auth[@]}" -X POST "$PANEL/api/v1/traffic/backends" \
  -d '{"pool": "recursor", "address": "192.0.2.53:53", "name": "upstream-2"}'
```

Sign a zone and read its DS records for the registrar:

```bash
curl -fsS "${auth[@]}" -X POST "$PANEL/api/v1/zones/example.com/dnssec" | jq '.keys[].ds'
```

Deleting a zone takes its name a second time, so a wrong id can't delete
the wrong zone:

```bash
curl -fsS "${auth[@]}" -X DELETE "$PANEL/api/v1/zones/example.com?confirm=example.com"
```

## Errors

Every error has the same shape. `errors` lists every problem found, not
just the first one:

```json
{
  "type": "about:blank",
  "title": "Invalid request",
  "status": 400,
  "detail": "rrsets[1] (b A): 'not-an-ip' is not valid A content: Text input is malformed.",
  "errors": ["rrsets[1] (b A): 'not-an-ip' is not valid A content: Text input is malformed."]
}
```

| Status | Meaning |
| --- | --- |
| `400` | The panel's own checks refused the input (record content, names, TTLs). |
| `401` | No token, or the token is unknown, expired or revoked, or its owner is disabled. |
| `403` | The token's owner lacks the role or the zone grant, or a read token tried to change something. |
| `404` | No such zone, record, user or object. |
| `409` | It already exists, or it is built in. |
| `412` | `If-Match` named an older version of the zone. |
| `422` | The request body didn't match the schema, or PowerDNS or dnsdist refused the change. |
| `429` | Too many bad tokens from this address. |
| `502` | PowerDNS, the recursor or dnsdist couldn't be reached. |
| `503` | Forwarding was asked for, but the recursor isn't configured. |

A `PATCH` to `/records` applies its changes in order. If one fails, the
request stops there, and the changes before it stay applied. The error says
which change failed (`rrsets[1]`).

## Lists

Lists take `page` and `per_page` (up to 500) and return the total in
`X-Total-Count`.

## Settings

| Variable | Default | |
| --- | --- | --- |
| `API_ENABLED` | `true` | Turn the API (and the token UI) off completely. |
| `API_DOCS_ENABLED` | `true` | Serve `/api/docs` and `/api/v1/openapi.json`. Off keeps the API itself working. |
| `API_TOKEN_MAX_DAYS` | `365` | Longest lifetime of a new token. `0` allows tokens that never expire. |
| `API_BOOTSTRAP_TOKEN(_FILE)` | – | An admin token created on the first start, for automation. |

## Reference

Generated from the code of this release. Your panel serves the same
reference at `/api/docs`, where **Authorize** and **Try it out** work
against your own server.

<ClientOnly>
  <ApiReference />
</ClientOnly>
