---
layout: home
title: Self-hosted authoritative DNS with a friendly admin panel

hero:
  name: Nomina
  text: Your own nameservers, without the ceremony
  tagline: Authoritative DNS, forwarding and DNSSEC with an admin panel people actually like using — PowerDNS, dnsdist and PostgreSQL in one container for amd64 and arm64, started with one command and set up in a browser.
  image:
    src: /brand/hero.svg
    alt: Nomina
  actions:
    - theme: brand
      text: Set it up
      link: /setup/
    - theme: alt
      text: Read the guide
      link: /guide
    - theme: alt
      text: See it
      link: /screenshots

features:
  - icon: 🚀
    title: One command, no build
    details: docker compose up -d pulls one image — amd64 or arm64 — with PostgreSQL inside, or points at yours. Passwords and API keys are generated on the first start, and a setup wizard creates your administrator.
    link: /setup/
    linkText: Quick start
  - icon: 🌐
    title: Zones and records
    details: Native, primary and secondary zones, every common record type, comments and bulk-friendly editing — always through the PowerDNS API, so serials and validation stay where they belong.
    link: /guide
    linkText: How zones work
  - icon: 🧭
    title: Forwarding, from the same panel
    details: Global forwarders and per-zone forward rules on the bundled PowerDNS Recursor. Your own zones stay answerable automatically, and the resolver is not open to the internet.
    link: /guide#forwarding
    linkText: Set up forwarding
  - icon: 🔏
    title: DNSSEC without the ceremony
    details: Enable signing on a zone and a key is created for you. The DS records to hand your registrar are shown ready to copy.
    link: /guide#dnssec
    linkText: Signing a zone
  - icon: 🔑
    title: Sign in the way you already do
    details: Local accounts, LDAP / Active Directory, OAuth 2.0 and OpenID Connect, and SAML 2.0 — added in the panel at runtime or declared in .env, with group-to-role mapping.
    link: /guide#sign-in-providers
    linkText: Add a provider
  - icon: 🔁
    title: Reverse DNS that keeps itself honest
    details: Give an A or AAAA record a linked PTR and it follows — repointed, renamed, disabled or deleted, the reverse side keeps up.
    link: /guide#linked-ptr-records
    linkText: Linking a PTR
  - icon: 🚦
    title: dnsdist in front
    details: Load balancing and failover across resolvers, rules, blocklists, dynamic blocks and live statistics — managed in the panel, applied without a restart.
    link: /dnsdist
    linkText: Traffic management
  - icon: 🔐
    title: Encrypted DNS, every flavour
    details: DNS over TLS, HTTPS, QUIC and HTTP/3, and DNSCrypt — with a self-signed certificate out of the box, your own, or Let's Encrypt via this server's own DNS.
    link: /dnsdist#encrypted-dns
    linkText: Turn it on
  - icon: 🛡️
    title: Separated by schema and by role
    details: No application role is a superuser and neither can read the other's tables. Both PowerDNS APIs listen on loopback only — CI asserts all of it.
    link: /guide#the-security-model
    linkText: The security model
  - icon: 📋
    title: Every change is on the record
    details: An append-only audit log records who changed what, from which address — and entries survive the deletion of the user who made them.
    link: /guide#the-audit-log
    linkText: What gets logged
  - icon: 🧩
    title: amd64 and arm64
    details: Every image is published for x86-64 servers and 64-bit ARM alike — a Raspberry Pi 4 or 5 runs the whole stack.
    link: /upgrading#architectures
    linkText: Architectures
---

<script setup>
// Raw HTML is not rewritten for the /dev/ build the way Markdown links are.
import { withBase } from 'vitepress'
</script>

## See it before you install it

<div class="shots">
  <figure>
    <img :src="withBase('/screenshots/dashboard.png')" alt="The dashboard: zone counts, DNSSEC status and the health of every service" />
    <figcaption>The dashboard: zones, DNSSEC and the health of every part at a glance.</figcaption>
  </figure>
  <figure>
    <img :src="withBase('/screenshots/zone-detail.png')" alt="A zone's records, with colour-coded record types" />
    <figcaption>A zone's records, colour-coded by type, with long values one click from the clipboard.</figcaption>
  </figure>
</div>

[More screenshots →](/screenshots)

## Try it in two minutes

You need Docker (or Podman) with the Compose plugin.

```bash
mkdir nomina && cd nomina
curl -fsSLO https://raw.githubusercontent.com/timothestoifl24/nomina/main/compose.yml
docker compose up -d
```

Open <http://localhost:9191>. The setup wizard asks for a setup token, which
the container printed when it started:

```bash
docker compose logs app | grep -A2 "setup token"
```

Create your administrator, name your instance, add a zone — and check that
DNS is answering:

```bash
dig @127.0.0.1 www.example.com A
```

That is the whole install. [Setup](/setup/) covers ports, TLS behind a reverse
proxy, and what to do when something already owns port 53.

## What this is, and what it is not

This is a small, self-contained DNS stack for people who would rather run their
own nameservers than click through a registrar's control panel — a homelab, an
internal network, a handful of public zones.

It is **not** a public resolver: the bundled recursor answers your own networks
only. It is also not a fork of the PowerDNS project's own admin tool; the panel
here is a purpose-built Flask application that speaks the same public HTTP API.
