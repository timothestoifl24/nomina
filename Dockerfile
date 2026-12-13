# Nomina -- the application image.
#
# One container runs the parts that make up the DNS service, supervised by
# s6-overlay:
#
#   dnsdist    dnsdist on :53, the front door. Sends recursive queries from
#              allowed networks to the recursor and everything else to the
#              authoritative server, rate limited per client.
#   recursor   PowerDNS Recursor on 127.0.0.1:5301. Answers for the zones this
#              stack hosts by forwarding them to the authoritative server, and
#              sends everything else to the configured forwarders.
#   pdns       PowerDNS Authoritative Server on :5300, backed by PostgreSQL.
#   webui      The admin panel on :8080 (Flask + gunicorn, unprivileged), with
#              its REST API under /api/v1 and Swagger UI at /api/docs.
#   postgres   PostgreSQL 19 on 127.0.0.1:5432, for DB_MODE=internal (the
#              default). With DB_MODE=external it stays idle and everything
#              connects to DB_HOST instead -- a sidecar container or an
#              existing platform.
#
# Everything above is in this one image, built for linux/amd64 and
# linux/arm64.
#
# Build from the repository root:
#   podman build -t powerdns .          (or docker build)

# The registry is spelled out because Podman has no implicit docker.io.
ARG PYTHON_IMAGE=docker.io/library/python:3.14-slim-trixie

# ---------------------------------------------------------------------------
# Stage 1: front-end assets and s6-overlay.
#
# Vendored at build time rather than loaded from a CDN: an internal DNS admin
# panel should not make requests to the public internet from the operator's
# browser, and it must keep working on an isolated network.
# ---------------------------------------------------------------------------
FROM docker.io/library/debian:trixie-slim AS assets

ARG TARGETARCH
ARG TABLER_VERSION=1.4.0
ARG FONTAWESOME_VERSION=7.3.1
ARG INTER_VERSION=5.3.0
ARG JETBRAINS_MONO_VERSION=5.3.0
ARG S6_OVERLAY_VERSION=3.2.3.2
ARG LEGO_VERSION=5.6.0
ARG SWAGGER_UI_VERSION=5.36.0
# repo.powerdns.com release signing key (0xFD380FBB). Pinned by fingerprint:
# a key served by the repository is only trusted if it is this one.
ARG PDNS_REPO_KEY_FINGERPRINT=9FAAA5577E8FCF62093D036C1B0C6205FD380FBB
# apt.postgresql.org (PGDG) signing key, pinned the same way.
ARG PGDG_KEY_FINGERPRINT=B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates xz-utils gnupg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /assets
RUN set -eux; \
    npm() { curl -fsSL "https://registry.npmjs.org/$1/-/$2-$3.tgz" -o "$2.tgz"; }; \
    mkdir -p vendor/tabler vendor/fontawesome/css vendor/fontawesome/webfonts vendor/fonts; \
    npm @tabler/core core "${TABLER_VERSION}"; \
    tar -xzf core.tgz --strip-components=3 -C vendor/tabler \
        package/dist/css/tabler.min.css \
        package/dist/js/tabler.min.js \
        package/dist/js/tabler-theme.min.js; \
    npm @fortawesome/fontawesome-free fontawesome-free "${FONTAWESOME_VERSION}"; \
    tar -xzf fontawesome-free.tgz --strip-components=2 -C vendor/fontawesome/css package/css/all.min.css; \
    tar -xzf fontawesome-free.tgz --strip-components=2 -C vendor/fontawesome/webfonts \
        package/webfonts/fa-solid-900.woff2 \
        package/webfonts/fa-regular-400.woff2 \
        package/webfonts/fa-brands-400.woff2 \
        package/webfonts/fa-v4compatibility.woff2; \
    tar -xzf fontawesome-free.tgz --strip-components=1 -C vendor/fontawesome package/LICENSE.txt; \
    npm @fontsource-variable/inter inter "${INTER_VERSION}"; \
    tar -xzf inter.tgz --strip-components=2 -C vendor/fonts \
        package/files/inter-latin-wght-normal.woff2 \
        package/files/inter-latin-ext-wght-normal.woff2; \
    npm @fontsource-variable/jetbrains-mono jetbrains-mono "${JETBRAINS_MONO_VERSION}"; \
    tar -xzf jetbrains-mono.tgz --strip-components=2 -C vendor/fonts \
        package/files/jetbrains-mono-latin-wght-normal.woff2 \
        package/files/jetbrains-mono-latin-ext-wght-normal.woff2; \
    # Swagger UI for /api/docs: the bundle, its stylesheet and the standalone
    # preset, nothing else. Served from our own origin like everything above.
    mkdir -p vendor/swagger-ui; \
    npm swagger-ui-dist swagger-ui-dist "${SWAGGER_UI_VERSION}"; \
    tar -xzf swagger-ui-dist.tgz --strip-components=1 -C vendor/swagger-ui \
        package/swagger-ui-bundle.js \
        package/swagger-ui-standalone-preset.js \
        package/swagger-ui.css \
        package/LICENSE; \
    rm -f ./*.tgz; \
    printf '%s\n' \
        "@tabler/core ${TABLER_VERSION}" \
        "@fortawesome/fontawesome-free ${FONTAWESOME_VERSION}" \
        "@fontsource-variable/inter ${INTER_VERSION}" \
        "@fontsource-variable/jetbrains-mono ${JETBRAINS_MONO_VERSION}" \
        "swagger-ui-dist ${SWAGGER_UI_VERSION}" > vendor/VERSIONS; \
    # Fail loudly here rather than shipping an image with a broken stylesheet.
    test -s vendor/tabler/tabler.min.css; \
    test -s vendor/fontawesome/css/all.min.css; \
    test -s vendor/fontawesome/webfonts/fa-solid-900.woff2; \
    test -s vendor/fonts/inter-latin-wght-normal.woff2; \
    test -s vendor/fonts/jetbrains-mono-latin-wght-normal.woff2; \
    test -s vendor/swagger-ui/swagger-ui-bundle.js; \
    test -s vendor/swagger-ui/swagger-ui.css

# s6-overlay, checksum-verified. arm64 is aarch64 under another name.
RUN set -eux; \
    case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
      amd64) s6_arch=x86_64 ;; \
      arm64) s6_arch=aarch64 ;; \
      *) echo "unsupported architecture ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    base="https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}"; \
    mkdir -p /s6; \
    for part in noarch "${s6_arch}"; do \
      curl -fsSL "${base}/s6-overlay-${part}.tar.xz" -o "/tmp/s6-${part}.tar.xz"; \
      curl -fsSL "${base}/s6-overlay-${part}.tar.xz.sha256" -o "/tmp/s6-${part}.sha256"; \
      echo "$(cut -d' ' -f1 "/tmp/s6-${part}.sha256")  /tmp/s6-${part}.tar.xz" | sha256sum -c -; \
      tar -C /s6 -Jxpf "/tmp/s6-${part}.tar.xz"; \
    done

# The PowerDNS repository key (dnsdist 2.x) and the PGDG key (PostgreSQL).
# Fetched here, checked against the pinned fingerprints, and handed to the
# runtime stage as files.
RUN set -eux; \
    install -d /keys; \
    curl -fsSL https://repo.powerdns.com/FD380FBB-pub.asc -o /keys/pdns.asc; \
    got="$(gpg --show-keys --with-colons /keys/pdns.asc | awk -F: '$1 == "fpr" {print $10; exit}')"; \
    test "$got" = "${PDNS_REPO_KEY_FINGERPRINT}" \
      || { echo "repo.powerdns.com key fingerprint is $got, expected ${PDNS_REPO_KEY_FINGERPRINT}" >&2; exit 1; }; \
    curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc -o /keys/pgdg.asc; \
    got="$(gpg --show-keys --with-colons /keys/pgdg.asc | awk -F: '$1 == "fpr" {print $10; exit}')"; \
    test "$got" = "${PGDG_KEY_FINGERPRINT}" \
      || { echo "apt.postgresql.org key fingerprint is $got, expected ${PGDG_KEY_FINGERPRINT}" >&2; exit 1; }

# lego, the ACME client that obtains certificates for DoT/DoH/DoQ/DoH3.
RUN set -eux; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    base="https://github.com/go-acme/lego/releases/download/v${LEGO_VERSION}"; \
    file="lego_v${LEGO_VERSION}_linux_${arch}.tar.gz"; \
    curl -fsSL "${base}/${file}" -o "/tmp/${file}"; \
    curl -fsSL "${base}/lego_${LEGO_VERSION}_checksums.txt" -o /tmp/lego.sha256; \
    (cd /tmp && grep " ${file}\$" lego.sha256 | sha256sum -c -); \
    install -d /lego; \
    tar -xzf "/tmp/${file}" -C /lego lego; \
    /lego/lego --version

# ---------------------------------------------------------------------------
# Stage 2: Python dependencies for the panel.
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS deps

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /wheels
COPY webui/requirements.txt .
# psycopg, lxml and xmlsec all publish manylinux wheels, so no compiler is
# needed. --only-binary keeps it that way: if a wheel ever disappears the
# build fails here instead of silently pulling in a toolchain.
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install --only-binary=:all: -r requirements.txt

# ---------------------------------------------------------------------------
# Stage 3: runtime.
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE}

ARG VERSION=1.0.0
LABEL org.opencontainers.image.title="Nomina" \
      org.opencontainers.image.description="PowerDNS Authoritative Server, Recursor and a friendly admin panel in one container" \
      org.opencontainers.image.url="https://nomina.timothestoifl24.dev" \
      org.opencontainers.image.source="https://github.com/timothestoifl24/nomina" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

# Debian trixie carries PowerDNS Authoritative 4.9 and Recursor 5.2. dnsdist
# comes from repo.powerdns.com instead (the 2.1 stable series): Debian's 1.9
# has no DNS-over-QUIC or DNS-over-HTTP/3. PostgreSQL comes from PGDG, which
# builds every major for trixie on amd64 and arm64; Debian itself has 17.
# Apt pinning lets each extra repository supply its own packages and nothing
# else. The packages' own sample configuration is removed: the entrypoints
# write the only config.
ARG DNSDIST_SERIES=21
ARG POSTGRES_MAJOR=19
COPY --from=assets /keys/pdns.asc /etc/apt/keyrings/pdns.asc
COPY --from=assets /keys/pgdg.asc /etc/apt/keyrings/pgdg.asc
RUN set -eux; \
    # A fixed uid/gid, so the data volume has the same owner on every
    # architecture and after every rebuild. 999 is what the official
    # Debian-based postgres image uses as well.
    groupadd --system --gid 999 postgres; \
    useradd --system --uid 999 --gid 999 --home-dir /var/lib/postgresql --shell /bin/bash postgres; \
    printf 'deb [signed-by=/etc/apt/keyrings/pdns.asc] http://repo.powerdns.com/debian trixie-dnsdist-%s main\n' \
        "${DNSDIST_SERIES}" > /etc/apt/sources.list.d/pdns-dnsdist.list; \
    printf 'Package: *\nPin: origin repo.powerdns.com\nPin-Priority: 100\n\nPackage: dnsdist*\nPin: origin repo.powerdns.com\nPin-Priority: 600\n' \
        > /etc/apt/preferences.d/pdns-dnsdist; \
    printf 'deb [signed-by=/etc/apt/keyrings/pgdg.asc] http://apt.postgresql.org/pub/repos/apt trixie-pgdg main\n' \
        > /etc/apt/sources.list.d/pgdg.list; \
    printf 'Package: *\nPin: origin apt.postgresql.org\nPin-Priority: 100\n\nPackage: postgresql* libpq*\nPin: origin apt.postgresql.org\nPin-Priority: 600\n' \
        > /etc/apt/preferences.d/pgdg; \
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; \
    chmod +x /usr/sbin/policy-rc.d; \
    # The package would otherwise create and start a "main" cluster of its own.
    install -d /etc/postgresql-common/createcluster.d; \
    echo 'create_main_cluster = false' > /etc/postgresql-common/createcluster.d/no-main.conf; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        pdns-server \
        pdns-backend-pgsql \
        pdns-recursor \
        dnsdist \
        "postgresql-${POSTGRES_MAJOR}" \
        "postgresql-client-${POSTGRES_MAJOR}" \
        libxml2 \
        xz-utils \
        openssl \
        procps \
        ca-certificates; \
    # The whole point of this image: fail the build rather than ship
    # an image without the encrypted transports.
    dnsdist --version | tee /dev/stderr | grep -q 'dns-over-quic'; \
    dnsdist --version | grep -q 'dns-over-http3'; \
    dnsdist --version | grep -q 'dnscrypt'; \
    # Post-quantum key exchange on DoT and DoH: dnsdist uses the system
    # OpenSSL, which from 3.5 offers the hybrid X25519MLKEM768 group and
    # prefers it by default. Log the version and fail without the group.
    openssl version | tee /dev/stderr; \
    openssl list -tls1_3 -tls-groups | tee /dev/stderr | grep -qw 'X25519MLKEM768'; \
    # DoQ and DoH3 use the BoringSSL inside dnsdist's quiche library instead.
    # Logged, not enforced: the 2.1 packages have no ML-KEM there yet (only
    # the withdrawn Kyber draft); this line shows when a dnsdist update adds it.
    if grep -qa 'X25519MLKEM768' /usr/lib/*/libdnsdist-quiche.so; then \
        echo 'DoQ/DoH3: X25519MLKEM768 available in quiche'; \
    else \
        echo 'DoQ/DoH3: no X25519MLKEM768 in quiche, classical key exchange only'; \
    fi; \
    # And never ship another PostgreSQL major than the one asked for.
    "/usr/lib/postgresql/${POSTGRES_MAJOR}/bin/postgres" --version | tee /dev/stderr | grep -q " ${POSTGRES_MAJOR}\."; \
    rm -rf /var/lib/apt/lists/*; \
    rm -f /usr/sbin/policy-rc.d; \
    rm -f /etc/powerdns/pdns.d/* /etc/powerdns/pdns.conf; \
    rm -f /etc/powerdns/recursor.conf /etc/powerdns/recursor.yml; \
    rm -rf /etc/powerdns/recursor.d; \
    rm -f /etc/dnsdist/dnsdist.conf; \
    install -d -m 0755 /var/run/pdns; \
    install -d -m 0755 -o pdns -g pdns /var/run/pdns-recursor /var/lib/powerdns-recursor/api; \
    install -d -m 0755 -o postgres -g postgres /var/lib/postgresql; \
    install -d -m 2775 -o postgres -g postgres /var/run/postgresql; \
    useradd --system --create-home --uid 10001 --shell /usr/sbin/nologin webui; \
    install -d -m 0755 /var/lib/powerdns; \
    install -d -m 0750 -o root -g webui /var/lib/powerdns/secrets; \
    install -d -m 0750 -o root -g root /var/lib/powerdns/import; \
    install -d -m 0770 -o root -g webui /var/lib/powerdns/dnsdist; \
    install -d -m 0750 -o root -g webui /var/lib/powerdns/tls

COPY --from=assets /s6/ /
COPY --from=assets /lego/lego /usr/local/bin/lego
COPY --from=deps /opt/venv /opt/venv

# The authoritative server and the recursor: the 1.x entrypoints, unchanged.
COPY pdns/pdns.conf.template /usr/share/powerdns/pdns.conf.template
COPY pdns/entrypoint.sh /usr/local/bin/pdns-start
COPY recursor/recursor.yml.template /usr/share/pdns-recursor/recursor.yml.template
COPY recursor/entrypoint.sh /usr/local/bin/recursor-start
# The PowerDNS gpgsql schema, loaded by db-bootstrap as the pdns role.
COPY schema/powerdns.sql /usr/local/share/powerdns/schema.sql

# The panel.
WORKDIR /app
COPY webui/app/ ./app/
COPY webui/wsgi.py webui/gunicorn.conf.py webui/entrypoint.sh ./
COPY --from=assets /assets/vendor ./app/static/vendor

# s6 service definitions, init-secrets and the healthcheck.
COPY rootfs/ /
RUN chmod 0755 /usr/local/bin/pdns-start /usr/local/bin/recursor-start \
        /usr/local/bin/dnsdist-start /usr/local/bin/tls-select \
        /usr/local/bin/acme-loop /usr/local/bin/acme-deploy /usr/local/bin/init-secrets /usr/local/bin/healthcheck /app/entrypoint.sh \
        /usr/local/bin/postgres-start /usr/local/bin/db-ready /usr/local/bin/db-bootstrap \
        /usr/local/bin/db-dump /usr/local/bin/db-psql /usr/local/bin/db-env \
        /etc/s6-overlay/s6-rc.d/*/run

ENV PATH="/opt/venv/bin:/usr/lib/postgresql/${POSTGRES_MAJOR}/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # s6-overlay: hand the container environment to every service, stop the
    # container if start-up fails, do not time out while an external database
    # is still coming up, and give PostgreSQL (a service) time to checkpoint
    # on stop.
    S6_KEEP_ENV=1 \
    S6_BEHAVIOUR_IF_STAGE2_FAILS=2 \
    S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0 \
    S6_SERVICES_GRACETIME=30000 \
    S6_VERBOSITY=1 \
    \
    # Secrets. Paths under /var/lib/powerdns/secrets are generated on first
    # start -- the two database role passwords too, unless DB_MODE=external
    # without admin credentials. Point any *_FILE elsewhere to bring your own.
    PDNS_API_KEY_FILE=/var/lib/powerdns/secrets/pdns_api_key \
    RECURSOR_API_KEY_FILE=/var/lib/powerdns/secrets/recursor_api_key \
    SECRET_KEY_FILE=/var/lib/powerdns/secrets/webui_secret_key \
    DNSDIST_API_KEY_FILE=/var/lib/powerdns/secrets/dnsdist_api_key \
    DNSDIST_CONSOLE_KEY_FILE=/var/lib/powerdns/secrets/dnsdist_console_key \
    METRICS_TOKEN_FILE=/var/lib/powerdns/secrets/metrics_token \
    PDNS_GPGSQL_PASSWORD_FILE=/var/lib/powerdns/secrets/pdns_db_password \
    DB_PASSWORD_FILE=/var/lib/powerdns/secrets/webui_db_password \
    \
    # Database: the embedded PostgreSQL by default. DB_MODE=external plus
    # DB_HOST (and friends) to use another one; see docs, "External PostgreSQL".
    DB_MODE=internal \
    POSTGRES_MAJOR=${POSTGRES_MAJOR} \
    PGDATA=/var/lib/postgresql/${POSTGRES_MAJOR}/data \
    DB_HOST=127.0.0.1 \
    DB_PORT=5432 \
    DB_NAME=pdns \
    PDNS_GPGSQL_USER=pdns \
    DB_USER=pdnsadmin \
    DB_SCHEMA=pdnsadmin \
    \
    # Authoritative server: internal port 5300, API on loopback only.
    PDNS_LOCAL_PORT=5300 \
    PDNS_WEBSERVER_ADDRESS=127.0.0.1 \
    PDNS_WEBSERVER_ALLOW_FROM=127.0.0.1,::1 \
    # Recursor: behind dnsdist on loopback, API on loopback only.
    RECURSOR_WEBSERVER_ADDRESS=127.0.0.1 \
    RECURSOR_WEBSERVER_ALLOW_FROM=127.0.0.1,::1 \
    # Panel: both APIs and the authoritative server are on this host.
    PDNS_API_URL=http://127.0.0.1:8081 \
    RECURSOR_API_URL=http://127.0.0.1:8082 \
    DNSDIST_API_URL=http://127.0.0.1:8083 \
    PDNS_DNS_ADDRESS=127.0.0.1 \
    PDNS_DNS_PORT=5300

# /var/lib/powerdns holds the generated secrets; the recursor's API directory
# holds forward zones, which are lost without a volume; /var/lib/postgresql
# holds the embedded database, one subdirectory per major version so a future
# pg_upgrade can see the old and new clusters side by side.
VOLUME ["/var/lib/powerdns", "/var/lib/powerdns-recursor/api", "/var/lib/postgresql"]

# 53 DNS (dnsdist), 8080 the panel; 853 DoT/DoQ, 443 DoH/DoH3 and 8443
# DNSCrypt when enabled. 5300 is the authoritative server, for
# debugging a zone without the recursor in between; publishing it is optional.
EXPOSE 53/tcp 53/udp 8080/tcp 5300/tcp 5300/udp 853/tcp 853/udp 443/tcp 443/udp 8443/tcp 8443/udp

HEALTHCHECK --interval=15s --timeout=10s --start-period=60s --retries=5 \
    CMD ["/usr/local/bin/healthcheck"]

ENTRYPOINT ["/init"]
