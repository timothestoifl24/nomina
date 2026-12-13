#!/usr/bin/env bash
# The database scenarios of the smoke test, one per run:
#
#   external-admin       compose.postgres.yml: a separate stock postgres
#                        container, and the app bootstraps database, roles and
#                        schema with the admin credentials it is given.
#   external-precreated  The same container, but the database and both roles
#                        are created beforehand (the SQL from the docs) and
#                        the app gets no admin credentials at all.
#   import               The embedded database: dump it, throw the volumes
#                        away, put the dump in import/ and start again. The
#                        zones must come back.
#
# Usable locally as well, with Docker or Podman (COMPOSE="podman compose"):
#
#   .github/scripts/smoke-db.sh external-admin
#
# Every scenario builds from this checkout and tears its stack down at the end.
set -euo pipefail

scenario="${1:?usage: smoke-db.sh external-admin|external-precreated|import}"
cd "$(dirname "$0")/../.."

COMPOSE="${COMPOSE:-docker compose}"
ENGINE="${ENGINE:-docker}"
export COMPOSE_PROJECT_NAME="powerdns-smoke-${scenario}"
work="$(mktemp -d)"
cleanup() {
  local status=$?
  if [ "$status" -ne 0 ]; then $COMPOSE logs --tail 150 || true; fi
  $COMPOSE down -v >/dev/null 2>&1 || true
  rm -rf "$work"
  exit "$status"
}
trap cleanup EXIT

log() { printf '\n== %s\n' "$*"; }
# Logs to a file first, never `compose logs | grep -q`: grep -q exits at its
# first match, compose takes SIGPIPE, and pipefail reports the pipe failed.
logs_contain() { $COMPOSE logs app > "$work/app.log" 2>&1; grep -q "$1" "$work/app.log"; }
fail() { echo "::error::$*" >&2; exit 1; }

# Off :53 (systemd-resolved owns it on runners) and off the main smoke test's
# ports, in case both run on one machine.
{
  echo 'DNS_BIND_ADDRESS=127.0.0.1'
  echo 'DNS_PORT=5354'
  echo 'AUTH_DNS_BIND_ADDRESS=127.0.0.1'
  echo 'AUTH_DNS_PORT=5310'
  echo 'WEBUI_BIND_ADDRESS=127.0.0.1'
  echo 'WEBUI_PORT=9192'
  echo 'POSTGRES_PASSWORD=smoke-superuser-password-1234'
} > "$work/env"
export COMPOSE_ENV_FILES="$work/env"

files="compose.yml:compose.build.yml:compose.ci.yml"
case "$scenario" in
  external-admin) files="$files:compose.postgres.yml" ;;
  external-precreated)
    files="$files:compose.postgres.yml:$work/precreated.yml"
    # No admin credentials: only the two roles, whose passwords we choose.
    cat > "$work/precreated.yml" <<'EOF'
services:
  app:
    environment:
      DB_ADMIN_USER: ""
      DB_ADMIN_PASSWORD: ""
      PDNS_GPGSQL_PASSWORD: smoke-pdns-role-password
      DB_PASSWORD: smoke-panel-role-password
EOF
    ;;
  import) ;;
  *) fail "unknown scenario $scenario" ;;
esac
export COMPOSE_FILE="$files"

wait_healthy() {
  local service="$1" id state
  for _ in $(seq 1 60); do
    id="$($COMPOSE ps -q "$service")"
    if [ -n "$id" ]; then
      state="$($ENGINE inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")"
      [ "$state" = healthy ] && { echo "$service is healthy"; return 0; }
      echo "waiting for $service ($state)"
    fi
    sleep 5
  done
  fail "$service did not become healthy"
}

# create_zone <zone> <host> <address>, through the PowerDNS API on loopback.
create_zone() {
  # shellcheck disable=SC2016 # the single quotes are deliberate: the shell inside the container expands these
  $COMPOSE exec -T app sh -c 'python - "$(cat "$PDNS_API_KEY_FILE")" "$0" "$1" "$2"' "$@" <<'PY'
import json, sys, urllib.request
key, zone, host, address = sys.argv[1:5]
def call(method, path, body):
    request = urllib.request.Request(
        "http://127.0.0.1:8081/api/v1" + path, method=method,
        data=json.dumps(body).encode(),
        headers={"X-API-Key": key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        print(method, path, "->", response.status)
call("POST", "/servers/localhost/zones", {"name": zone, "kind": "Native", "nameservers": ["ns1." + zone]})
call("PATCH", "/servers/localhost/zones/" + zone, {"rrsets": [{
    "name": host, "type": "A", "ttl": 60, "changetype": "REPLACE",
    "records": [{"content": address, "disabled": False}]}]})
PY
}

# expect_answer <name> <address>: from the authoritative server's own port.
expect_answer() {
  local answer=""
  for _ in $(seq 1 12); do
    answer="$(dig +short @127.0.0.1 -p 5310 "$1" A || true)"
    [ "$answer" = "$2" ] && { echo "$1 -> $answer"; return 0; }
    sleep 5
  done
  fail "$1 answered '${answer:-<empty>}', expected $2"
}

log "building"
$COMPOSE build app

case "$scenario" in
  external-precreated)
    log "creating the database and roles by hand, as an operator would"
    $COMPOSE up -d postgres
    wait_healthy postgres
    $COMPOSE exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres <<'SQL'
CREATE ROLE pdns LOGIN PASSWORD 'smoke-pdns-role-password';
CREATE ROLE pdnsadmin LOGIN PASSWORD 'smoke-panel-role-password';
CREATE DATABASE pdns;
\c pdns
ALTER SCHEMA public OWNER TO pdns;
CREATE SCHEMA pdnsadmin AUTHORIZATION pdnsadmin;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO pdnsadmin;
SQL
    ;;
esac

log "starting"
$COMPOSE up -d
wait_healthy app

case "$scenario" in
  external-*)
    log "the embedded PostgreSQL is not running"
    if $COMPOSE exec -T app pgrep -x postgres >/dev/null; then
      fail "a postgres process runs inside the app container in external mode"
    fi
    $COMPOSE exec -T app db-env

    log "schema and isolation in the external server"
    $COMPOSE exec -T postgres psql -U postgres -d pdns -c '\dt' | tee "$work/tables"
    grep -q ' records ' "$work/tables" || fail "PowerDNS tables missing"
    owner="$($COMPOSE exec -T postgres psql -U postgres -d pdns -tAc \
      "SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='records'")"
    [ "$owner" = pdns ] || fail "records owned by '$owner', expected pdns"
    panel_tables="$($COMPOSE exec -T postgres psql -U postgres -d pdns -tAc \
      "SELECT count(*) FROM pg_tables WHERE schemaname='pdnsadmin' AND tablename='users'")"
    [ "$panel_tables" = 1 ] || fail "the panel's tables are missing"
    for role in pdns pdnsadmin; do
      super="$($COMPOSE exec -T postgres psql -U postgres -tAc \
        "SELECT rolsuper OR rolcreaterole OR rolcreatedb FROM pg_roles WHERE rolname='$role'")"
      [ "$super" = f ] || fail "$role is privileged"
    done
    if $COMPOSE exec -T app db-psql --as pdnsadmin -tAc 'SELECT 1 FROM public.domains' 2>/dev/null; then
      fail "pdnsadmin can read the PowerDNS tables"
    fi

    log "DNS works end to end"
    create_zone ext.test. www.ext.test. 192.0.2.61
    expect_answer www.ext.test 192.0.2.61

    log "a restart bootstraps again without complaint"
    $COMPOSE restart app
    wait_healthy app
    logs_contain 'db-bootstrap: database ready' || fail "no 'database ready' after restart"
    expect_answer www.ext.test 192.0.2.61
    ;;

  import)
    log "a zone in the embedded database, then a dump"
    create_zone imported.test. www.imported.test. 192.0.2.62
    expect_answer www.imported.test 192.0.2.62
    $COMPOSE exec -T app db-dump > "$work/dump.sql"
    grep -q 'imported.test' "$work/dump.sql" || fail "the dump does not contain the zone"

    log "throwing every volume away"
    $COMPOSE down -v

    log "putting the dump where a new container imports it"
    # The same command the upgrade guide gives: it creates the app-data volume
    # and drops the file into it without starting any service.
    $COMPOSE run --rm --no-deps -T --entrypoint sh app \
      -c 'cat > /var/lib/powerdns/import/pdns.sql' < "$work/dump.sql"

    log "starting from scratch"
    $COMPOSE up -d
    wait_healthy app
    logs_contain 'import finished' || fail "the import did not run"
    $COMPOSE exec -T app test -e /var/lib/powerdns/import/pdns.sql.imported \
      || fail "the dump was not renamed .imported"
    expect_answer www.imported.test 192.0.2.62
    owner="$($COMPOSE exec -T app db-psql -tAc \
      "SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='records'")"
    [ "$owner" = pdns ] || fail "imported records owned by '$owner', expected pdns"
    ;;
esac

log "scenario ${scenario} passed"
