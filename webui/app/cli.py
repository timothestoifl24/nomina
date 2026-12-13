"""Start-up tasks: create the schema and the first administrator.

Run by the container entrypoint before gunicorn forks, so workers never race
each other to CREATE TABLE.

    python -m app.cli init
    python -m app.cli openapi > openapi.json
"""

from __future__ import annotations

import logging
import sys
import time

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from . import create_app, firstrun
from .config import AUTH_LOCAL, ROLE_ADMIN
from .database import create_all, get_session
from .models import User
from .security import hash_password

log = logging.getLogger("app.cli")


def wait_for_database(app, attempts: int = 30, delay: float = 2.0) -> None:
    """Block until the database accepts a connection.

    compose's healthcheck already gates start-up, but a database that is
    restarting under us should produce a retry, not a crash loop.
    """
    from sqlalchemy import text

    engine = app.extensions["pdnsadmin.engine"]
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return
        except OperationalError as exc:
            last_error = exc
            if attempt % 5 == 0 or attempt == 1:
                log.info("waiting for the database (attempt %d/%d)", attempt, attempts)
            time.sleep(delay)
    raise SystemExit(f"database never became available: {last_error}")


def bootstrap_admin(app) -> None:
    """Create the initial administrator, but only while there are no users.

    Once anyone exists this is a no-op, so the bootstrap password cannot be
    used to resurrect access after the account is renamed or removed.
    """
    with app.app_context():
        db = get_session()
        existing = db.scalar(select(func.count()).select_from(User))
        if existing:
            log.info("%d user(s) already exist; skipping bootstrap", existing)
            return

        username = (app.config["BOOTSTRAP_ADMIN_USERNAME"] or "admin").strip().lower()
        password = app.config["BOOTSTRAP_ADMIN_PASSWORD"]
        if not password:
            # The normal 2.0 path: the setup wizard creates the administrator.
            token = firstrun.issue_setup_token()
            firstrun.announce_setup_token(token, app.config.get("BASE_URL", ""))
            return

        db.add(
            User(
                username=username,
                email=app.config["BOOTSTRAP_ADMIN_EMAIL"] or "",
                display_name="Administrator",
                auth_source=AUTH_LOCAL,
                password_hash=hash_password(password),
                role=ROLE_ADMIN,
                is_active=True,
            )
        )
        db.commit()
        log.info("created the initial administrator %r", username)


def bootstrap_api_token(app) -> None:
    """Create API_BOOTSTRAP_TOKEN for the first administrator, if asked to."""
    if not app.config.get("API_ENABLED", True) or not app.config.get("API_BOOTSTRAP_TOKEN"):
        return
    from .services import tokens

    with app.app_context():
        tokens.bootstrap(app.config)


def sync_forwarding(app, attempts: int = 20, delay: float = 2.0) -> None:
    """Bring the recursor's local-zone rules up to date once at start-up.

    The Forwarding page does this whenever it is opened; doing it here as well
    means an upgrade from 1.x resolves its own zones straight away instead of
    after an administrator happens to visit that page. Best effort: the
    authoritative server and recursor start alongside the panel and may need
    a few seconds, and a failure here must never stop the panel.
    """
    from . import audit
    from .pdns import PdnsError
    from .pdns import client_from_config as pdns_client
    from .recursor import (
        RecursorNotConfigured,
        client_from_config,
        is_configured,
        local_zone_target,
        previous_targets,
        sync_local_zones,
    )

    if not is_configured(app.config):
        return
    for attempt in range(1, attempts + 1):
        try:
            with app.app_context():
                names = [z.get("name", "") for z in pdns_client(app.config).list_zones()]
                result = sync_local_zones(
                    names,
                    client_from_config(app.config),
                    local_zone_target(app.config),
                    previous_targets(app.config),
                )
                if result.changed:
                    audit.record("forwarding.sync", target="local zones", detail=result.summary())
                    log.info("forwarding: %s", result.summary())
            return
        except RecursorNotConfigured as exc:
            log.info("forwarding sync skipped: %s", exc)
            return
        except (PdnsError, OSError) as exc:
            if attempt == attempts:
                log.warning("forwarding sync gave up: %s", exc)
                return
            time.sleep(delay)


def sync_dnsdist(app, attempts: int = 15, delay: float = 2.0) -> None:
    """Seed the dnsdist tables, rebuild blocklists and apply managed.lua.

    Runs at every start so the running dnsdist always matches the database,
    including after an upgrade that changed how the config is rendered.
    Best effort, like the forwarding sync: dnsdist starts alongside the
    panel and may need a moment, and DNS keeps working on the bootstrap
    routing until this succeeds.
    """
    import os

    from . import dnsdist_managed
    from .models import DnsdistBlocklist

    if not app.config.get("DNSDIST_CONSOLE_KEY"):
        return
    with app.app_context():
        dnsdist_managed.seed_defaults(app.config)
        directory = os.path.join(app.config["DNSDIST_STATE_DIR"], "blocklists")
        db = get_session()
        for item in db.scalars(select(DnsdistBlocklist)):
            path = os.path.join(directory, f"{item.id}.cdb")
            try:
                if item.source == "inline":
                    item.entry_count = dnsdist_managed.compile_blocklist(item, directory)
                elif not os.path.exists(path):
                    dnsdist_managed.fetch_blocklist(
                        item,
                        directory,
                        allow_private=bool(app.config.get("BLOCKLIST_ALLOW_PRIVATE_URLS")),
                    )
            except Exception as exc:  # noqa: BLE001 - one bad list must not stop start-up
                log.warning("blocklist %s: %s", item.name, exc)
                if not os.path.exists(path):
                    os.makedirs(directory, exist_ok=True)
                    from .cdb import write_cdb

                    write_cdb(path, [])
        db.commit()
        for attempt in range(1, attempts + 1):
            result = dnsdist_managed.apply(app.config)
            if result.live or not result.ok:
                log.info("dnsdist managed config: %s", result.message)
                return
            if attempt == attempts:
                log.warning("dnsdist managed config: %s", result.message)
                return
            time.sleep(delay)


def run_jobs(app, interval: float = 60.0) -> None:
    """Background work for the panel: refresh URL blocklists on schedule."""
    from . import dnsdist_managed

    log.info("panel jobs started")
    # The panel's own start-up creates the tables; give it the head start.
    time.sleep(interval)
    while True:
        try:
            with app.app_context():
                refreshed = dnsdist_managed.refresh_due_blocklists(app.config)
            if refreshed:
                log.info("refreshed blocklists: %s", ", ".join(refreshed))
        except Exception:  # noqa: BLE001 - keep the loop alive
            log.exception("panel job failed")
        time.sleep(interval)


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    command = argv[0] if argv else "init"

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    if command not in ("init", "jobs", "openapi"):
        print(f"unknown command {command!r}; use 'init', 'jobs' or 'openapi'", file=sys.stderr)
        return 2

    if command == "openapi":
        # Prints the API's OpenAPI document; needs no database or PowerDNS.
        import json

        from .api import openapi_document

        logging.getLogger().setLevel(logging.WARNING)
        app = create_app({"API_ENABLED": True, "API_DOCS_ENABLED": True})
        print(json.dumps(openapi_document(app), indent=2, sort_keys=False))
        return 0

    app = create_app()
    if command == "jobs":
        wait_for_database(app)
        run_jobs(app)
        return 0
    wait_for_database(app)
    create_all(app)
    bootstrap_admin(app)
    bootstrap_api_token(app)
    sync_forwarding(app)
    sync_dnsdist(app)
    log.info("initialisation complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
