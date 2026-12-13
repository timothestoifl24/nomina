---
title: dnsdist
description: The front door on port 53 — routing, load balancing and failover, encrypted DNS with certificates and ACME, rules, blocklists, dynamic blocks, logging and metrics.
---

# dnsdist, the front door

Every query reaches the stack through [dnsdist](https://dnsdist.org) 2.1, which
decides who answers it, protects the servers behind it and speaks every DNS
transport there is. Most of it is managed in the panel under **Traffic**;
what has to be decided before the container starts — which ports to listen
on, which certificate to use — comes from environment variables.

```mermaid
flowchart TB
  in(["UDP/TCP 53 · DoT 853 · DoQ 853/udp<br/>DoH 443 · DoH3 443/udp · DNSCrypt 8443"])
  dd["<b>dnsdist</b><br/>ACL · rules · blocklists · dynamic blocks<br/>cache · logging"]
  subgraph rpool["pool “recursor”"]
    rec["Recursor"]
    rx["extra resolvers"]
  end
  subgraph apool["pool “auth”"]
    auth["Authoritative"]
    ax["extra servers"]
  end
  fail["failover pool<br/>(optional)"]
  in --> dd
  dd -->|"recursion from your networks"| rpool
  dd -->|"everything else"| apool
  rpool -.->|"all down"| fail
```

Operators can look at every Traffic page; changing anything needs an
administrator. Every change is checked by dnsdist itself
(`--check-config`) before it is saved, then loaded into the running dnsdist
without a restart — so a typo can never take DNS down.

## Routing

| Query | Goes to |
| --- | --- |
| Recursion desired, from a network in `RECURSOR_ALLOW_FROM` | pool **recursor** |
| Anything else that `DNSDIST_ACL` lets in | pool **auth** — your zones only |

`DNSDIST_ACL` defaults to the recursion list, so nothing outside your own
networks can query at all. To serve your zones to the internet, open it:

```bash
DNSDIST_ACL=0.0.0.0/0,::/0
```

Outsiders then get authoritative answers for your zones and nothing else;
recursion stays limited to `RECURSOR_ALLOW_FROM`. Both servers behind dnsdist
see the real client address through the PROXY protocol.

## Load balancing and failover

**Traffic → Load balancing.** Each pool has servers, a policy and a packet
cache:

| Policy | Picks |
| --- | --- |
| `leastOutstanding` | the server with the fewest queries in flight (default) |
| `firstAvailable` | the first healthy server by *order* — primary/backup |
| `wrandom` | at random, by *weight* |
| `whashed` / `chashed` | by query name, so each name sticks to one server and its cache |
| `roundrobin` | in turn |

Add servers to **recursor** (more resolvers) or **auth** (more authoritative
servers — they can share the same PostgreSQL), or create pools of your own.
A server can be reached over plain DNS, DNS over TLS or DNS over HTTPS, with
its own health check, weight, order, in-flight limit and EDNS Client Subnet.

As soon as a pool has more than one server, every server in it is
health-checked, including the built-in one. Give a pool a **failover pool**
and queries move there when none of its servers is up — for example a pool of
public resolvers behind your own recursor:

1. New pool `upstream`, policy `firstAvailable`.
2. Add `1.1.1.1:853` (DoT, TLS name `cloudflare-dns.com`) and
   `9.9.9.9:853` (DoT, `dns.quad9.net`) to it.
3. On the **recursor** pool, set the failover pool to `upstream`.

## Encrypted DNS

Switched on with environment variables, because they bind ports when the
container starts. `compose.encrypted-dns.yml` turns them all on and publishes
the ports:

```bash
docker compose -f compose.yml -f compose.encrypted-dns.yml up -d
```

| Transport | Variable | Inside the container | Host port variable |
| --- | --- | --- | --- |
| DNS over TLS | `DNSDIST_DOT` | `853/tcp` | `DOT_PORT` |
| DNS over QUIC | `DNSDIST_DOQ` | `853/udp` | `DOQ_PORT` |
| DNS over HTTPS (HTTP/2) | `DNSDIST_DOH` | `443/tcp`, path `/dns-query` | `DOH_PORT` |
| DNS over HTTP/3 | `DNSDIST_DOH3` | `443/udp` | `DOH3_PORT` |
| DNSCrypt | `DNSDIST_DNSCRYPT` | `8443` | `DNSCRYPT_PORT` |

`*_LISTEN` changes the address inside the container, `DNSDIST_DOH_PATHS` the
DoH paths. If a reverse proxy already owns 443, move `DOH_PORT` or let the
proxy forward `/dns-query`.

**Traffic → Encrypted DNS** shows which are on, the certificate in use and when
it expires, and the DNSCrypt `sdns://` stamp to import into clients.

### Certificates

In this order of preference:

1. **Your own**: mount the files and set `DNSDIST_TLS_CERT_FILE` and
   `DNSDIST_TLS_KEY_FILE` — for example the certificate your reverse proxy
   already renews.
2. **Let's Encrypt (ACME)**: set `ACME_DOMAINS` and `ACME_EMAIL`. The
   certificate is obtained by [lego](https://go-acme.github.io/lego/) and
   renewed automatically; dnsdist reloads it without a restart.
3. **Self-signed**: generated on the first start, so encrypted DNS works
   straight away. Clients have to trust or pin it.

ACME challenges:

| `ACME_CHALLENGE` | How | Needs |
| --- | --- | --- |
| `dns` (default) with `ACME_DNS_PROVIDER=pdns` | lego writes the `_acme-challenge` TXT record through **this stack's own PowerDNS** | the zone hosted here and its nameservers reachable from Let's Encrypt |
| `dns` with another provider, e.g. `ACME_DNS_PROVIDER=cloudflare` | any [lego DNS provider](https://go-acme.github.io/lego/dns/), configured with its own variables | that provider's API credentials |
| `http` | lego answers on port 80 | `compose.acme-http.yml`, port 80 reachable |

`ACME_STAGING=true` uses the Let's Encrypt staging CA while you test.
**Renew now** on the Encrypted DNS page forces a renewal, and the page shows
lego's log.

### Post-quantum key exchange

DoT and DoH use the image's OpenSSL (3.5 on Debian trixie), which offers the
hybrid post-quantum group `X25519MLKEM768` and prefers it by default, with
`X25519` and the NIST curves as fallbacks for older clients. Clients that
support it are protected against traffic recorded now and decrypted later
with a quantum computer. The image build fails if the group is missing.

`DNSDIST_TLS_GROUPS` overrides the list, in OpenSSL's format (see
`openssl list -tls-groups` inside the container), for example
`X25519MLKEM768:X25519:secp256r1` to pin it, or `X25519:secp256r1:secp384r1`
if a middlebox breaks on the larger handshake. An invalid value stops dnsdist
from starting.

DoQ and DoH3 do not use OpenSSL: they run on the BoringSSL built into
dnsdist's quiche library, which `DNSDIST_TLS_GROUPS` does not reach. In the
dnsdist 2.1 packages that BoringSSL predates ML-KEM, so these two listeners
negotiate `X25519` or a NIST curve. Newer quiche releases bring a BoringSSL
that prefers `X25519MLKEM768`; the image build log says which one you have
(`DoQ/DoH3: ...`). Use DoT or DoH where post-quantum key exchange matters.

What is not post-quantum yet, because the rest of the ecosystem is not:

- **Certificates** are ECDSA P-256 (the self-signed one, and `ACME_KEY_TYPE`
  `EC256` for Let's Encrypt). Public CAs do not issue post-quantum
  certificates and clients would not accept them. Switching later is a
  certificate change, not a code change: `ACME_KEY_TYPE` or your own files.
- **DNSCrypt** uses X25519 and Ed25519, fixed by the protocol.
- **DNSSEC** keys are ECDSA P-256 (algorithm 13) by default; no post-quantum
  DNSSEC algorithm is standardised. See [DNSSEC](/guide#dnssec) for choosing
  the algorithm.
- **SAML** signatures are RSA with SHA-256, the strongest python3-saml and
  xmlsec offer; SHA-1 signed responses from the IdP are refused.

## Rules

**Traffic → Rules.** Query rules run in order before blocklists and routing;
response rules run on answers on their way back. A rule matches when all of
its conditions do:

*Name or any name below it, exact name, regular expression (RE2), query type,
client network (or not), recursion desired (or not), TCP or UDP, opcode, EDNS
option, payload size, DoH path, overall rate, a random fraction, a pool with
no server up, a tag set by an earlier rule* — and for responses, the
*response code*.

Query actions: *send to pool, drop, REFUSED, NXDOMAIN, SERVFAIL, truncate,
delay, answer with addresses or a CNAME, bypass the cache, set ECS, clear RD,
copy to another server, tag, exempt from blocklists, log*. Response actions:
*drop, delay, cap or raise TTLs, remove record types, tag, log*.

## Blocklists

**Traffic → Blocklists.** A name on a blocklist — or anything below it — gets
the list's answer (NXDOMAIN, REFUSED, drop or a sinkhole address).
Allow-lists win over blocklists. A list can be typed in or fetched from a URL
in plain-domain, hosts-file or Adblock format and refreshed on a schedule. Lists
are compiled to CDB files, so millions of names cost one hash lookup per query.

## Protection

**Traffic → Protection.**

- **Dynamic blocks** block a client for a while when it goes over a limit:
  queries per second, SERVFAIL or NXDOMAIN answers per second
  (random-subdomain attacks and scanners), or response bytes per second
  (amplification). Your own networks are exempt by default. The Overview
  page lists who is blocked and can block an address by hand.
- **Hardening**: ANY queries over UDP are sent back to TCP, and anything but
  queries and NOTIFY is answered NOTIMP.
- **EDNS Client Subnet**: how much of the client address servers with ECS on
  receive.
- **eBPF**: `DNSDIST_EBPF=true` filters in the kernel. The container then needs
  `cap_add: [BPF, SYS_ADMIN]` (or `privileged`) and a kernel with eBPF —
  off by default for that reason.

## Logging and metrics

**Traffic → Logging & metrics.**

- **dnstap** (frame streams over TCP) and **protobuf** collectors, for every
  query or a sample, with or without responses.
- **Prometheus**: `/metrics/dnsdist`, `/metrics/recursor` and
  `/metrics/authoritative` on the panel's port, with the bearer token from
  `/var/lib/powerdns/secrets/metrics_token` (or your `METRICS_TOKEN`):

  ```yaml
  - job_name: powerdns-dnsdist
    metrics_path: /metrics/dnsdist
    authorization:
      credentials_file: /etc/prometheus/powerdns_token
    static_configs:
      - targets: ['dns.example.com:9191']
  ```

- **Carbon/Graphite**: `DNSDIST_CARBON_SERVER`, `DNSDIST_CARBON_NAME`,
  `DNSDIST_CARBON_INTERVAL`.
- **SNMP**: `DNSDIST_SNMP=true`, with an AgentX master at
  `DNSDIST_SNMP_MASTER_SOCKET` (mount the host's).
- The **Overview** shows live top clients, names, NXDOMAIN and SERVFAIL
  answers, the slowest queries and bandwidth, and searches recent queries.

## Advanced: custom Lua

**Traffic → Advanced** appends your own Lua to the managed configuration, for
anything dnsdist can do that the other pages do not cover. It is validated
before it applies, every save is a revision you can roll back to, and the page
shows the complete generated configuration. `DNSDIST_EXTRA_LUA` still works
for Lua that must run at start-up.

The console is available inside the container:

```bash
docker compose exec app dnsdist -c -C /etc/dnsdist/dnsdist.conf
```

## Settings

| Variable | Default | |
| --- | --- | --- |
| `DNSDIST_ACL` | `RECURSOR_ALLOW_FROM` | Who may query at all |
| `DNSDIST_LISTEN` | `0.0.0.0:53` | Plain DNS listeners, comma separated |
| `DNSDIST_MAX_QPS_PER_IP` | `50` | Seeds the dynamic-block query rate on first start |
| `DNSDIST_PACKET_CACHE_SIZE` | `100000` | Seeds the auth pool's cache on first start |
| `DNSDIST_DOT` / `DOQ` / `DOH` / `DOH3` / `DNSCRYPT` | `false` | Encrypted transports |
| `DNSDIST_*_LISTEN` | see above | Their addresses inside the container |
| `DNSDIST_DOH_PATHS` | `/dns-query` | DoH paths |
| `DNSDIST_TLS_HOSTNAME` | first `ACME_DOMAINS` entry | Name in the self-signed certificate |
| `DNSDIST_TLS_GROUPS` | OpenSSL's default | DoT/DoH key-exchange groups, see [Post-quantum key exchange](#post-quantum-key-exchange) |
| `DNSDIST_TLS_CERT_FILE` / `_KEY_FILE` | — | Your own certificate |
| `DNSDIST_DNSCRYPT_PROVIDER` | `2.dnscrypt-cert.<hostname>` | DNSCrypt provider name |
| `ACME_DOMAINS`, `ACME_EMAIL` | — | Let's Encrypt |
| `ACME_CHALLENGE` | `dns` | `dns` or `http` |
| `ACME_DNS_PROVIDER` | `pdns` | Any lego DNS provider |
| `ACME_STAGING` | `false` | Use the staging CA |
| `ACME_SERVER` | `letsencrypt` | Another ACME CA (lego shortcode or URL) |
| `ACME_KEY_TYPE` | `EC256` | Certificate key type (lego `--key-type`, e.g. `EC384`, `RSA4096`) |
| `DNSDIST_EBPF` | `false` | Kernel filtering (needs capabilities) |
| `DNSDIST_SNMP`, `DNSDIST_SNMP_MASTER_SOCKET` | `false`, `/var/agentx/master` | SNMP agent |
| `DNSDIST_CARBON_SERVER`, `_NAME`, `_INTERVAL` | —, `powerdns`, `30` | Carbon export |
| `BLOCKLIST_ALLOW_PRIVATE_URLS` | `false` | Allow blocklist URLs on private, loopback or link-local addresses |
| `METRICS_TOKEN` | generated | Bearer token for `/metrics/*` |
| `DNSDIST_EXTRA_LUA` | — | Lua run at start-up |
