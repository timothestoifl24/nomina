"""Traffic: everything dnsdist does, managed from the panel.

Operators can look; changes need an administrator. Every change follows the
same path: modify the rows, flush, render and validate the managed config,
and only then commit and load it into the running dnsdist. A change dnsdist
would reject is rolled back, never reaches the database, and is reported as a
:class:`ConfigError` whose text starts with "Not saved:".

Audit entries here carry no actor, as they always have; ``user`` is checked
for its role, and is named where dnsdist or the revision history records who
made a change.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import ssl
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime

from flask import current_app
from sqlalchemy import func, select, text

from .. import audit, dnsdist
from .. import dnsdist_managed as dm
from ..database import get_session
from ..dnsdist_console import ConsoleError
from ..models import (
    AppSetting,
    DnsdistBackend,
    DnsdistBlocklist,
    DnsdistLuaRevision,
    DnsdistPool,
    DnsdistRule,
    User,
)
from ._common import Notice, Outcome, require_admin, require_operator
from .errors import ConfigError, Conflict, NotFound, UpstreamError, ValidationError

log = logging.getLogger(__name__)

#: Read-only console commands behind the overview's live panels.
CONSOLE_VIEWS = {
    "clients": "topClients(20)",
    "queries": "topQueries(20)",
    "responses": "topResponses(20, DNSRCode.NXDOMAIN)",
    "servfail": "topResponses(20, DNSRCode.SERVFAIL)",
    "slow": "topSlow(20, 500)",
    "bandwidth": "topBandwidth(20)",
}

_SEARCH_RE = re.compile(r"^[A-Za-z0-9_.:/\-]{1,253}$")

DYNBLOCK_ACTIONS = ("drop", "refused", "truncate", "nxdomain")
DYNBLOCK_LIMITS = (
    "query_rate",
    "window",
    "duration",
    "servfail_rate",
    "nxdomain_rate",
    "response_bytes",
)
LIST_FORMATS = ("domains", "hosts", "adblock")
#: Operations on one row, by kind.
BACKEND_OPS = ("delete", "toggle")
RULE_OPS = ("delete", "toggle", "up", "down")
BLOCKLIST_OPS = ("delete", "toggle", "refresh")


#: Arbitrary application-wide key of the advisory lock taken by ``_serialize``.
_CONFIG_LOCK_KEY = 0x4E4F4D54


def _config():
    return current_app.config


def _serialize() -> None:
    """Take the cross-worker lock for a change that rewrites ``managed.lua``.

    Every change reads all of the configuration back, renders it and loads the
    result, so two changes in flight at once can each render without the
    other's pending rows and the later load silently drops one of them. A
    transaction-scoped advisory lock makes the whole read, change, apply and
    commit path one at a time across workers; it is released by the commit or
    rollback that ends the change. Call it before reading or touching any
    configuration row. SQLite (the tests) has one writer already.
    """
    db = get_session()
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _CONFIG_LOCK_KEY})


def _commit_and_apply(what: str, target: str = "", detail: str = "", via: str = audit.VIA_UI):
    """Validate and apply the pending changes; commit only if dnsdist accepts them."""
    db = get_session()
    db.flush()
    result = dm.apply(_config())
    if not result.ok:
        db.rollback()
        raise ConfigError(f"Not saved: {result.message}")
    db.commit()
    audit.record(f"traffic.{what}", target=target, detail=detail, via=via)
    if result.live:
        return Outcome(notices=[("Saved and applied to dnsdist.", "success")])
    return Outcome(notices=[(f"Saved. {result.message}", "warning")])


def _console(command: str) -> str:
    try:
        return dm.console_command(_config(), command)
    except ConsoleError as exc:
        raise UpstreamError(str(exc), cause=exc) from exc


# ---------------------------------------------------------------------------
# Overview and the console
# ---------------------------------------------------------------------------


@dataclass
class TrafficOverview:
    error: str = ""
    stats: dict = field(default_factory=dict)
    #: Cache hit rate in percent, or None before the first query.
    cache_rate: float | None = None
    servers: list = field(default_factory=list)
    frontends: list = field(default_factory=list)
    rules: list = field(default_factory=list)
    dynblocks: dict = field(default_factory=dict)


def overview(user: User) -> TrafficOverview:
    """Live state from dnsdist's API. A failure is reported in ``error``."""
    require_operator(user, "traffic.view")
    config = _config()
    server, error, dynblocks = {}, "", {}
    try:
        server = dnsdist.api_get(config, "/api/v1/servers/localhost")
        statistics = dnsdist.api_get(config, "/api/v1/servers/localhost/statistics")
        dynblocks = dnsdist.api_get(config, "/jsonstat?command=dynblocklist") or {}
    except Exception as exc:  # noqa: BLE001 - shown on the page
        error = str(exc)
        statistics = []
    stats = {
        item.get("name"): item.get("value") for item in statistics or [] if isinstance(item, dict)
    }
    hits, misses = stats.get("cache-hits") or 0, stats.get("cache-misses") or 0
    return TrafficOverview(
        error=error,
        stats=stats,
        cache_rate=round(100 * hits / (hits + misses), 1) if (hits + misses) else None,
        servers=server.get("servers", []) if server else [],
        frontends=server.get("frontends", []) if server else [],
        rules=server.get("rules", []) if server else [],
        dynblocks=dynblocks,
    )


def console_view(user: User, view: str, query: str = "") -> str:
    """Output of one read-only console view; ``search`` greps the ring buffers."""
    require_operator(user, "traffic.view")
    if view == "search":
        query = (query or "").strip()
        if not query or not _SEARCH_RE.match(query):
            raise ValidationError("Enter a name, an address or a network.")
        command = f"grepq({dm.lua_str(query)}, 100)"
    elif view in CONSOLE_VIEWS:
        command = CONSOLE_VIEWS[view]
    else:
        raise NotFound(f"There is no console view called {view}.")
    return _console(command)


def clear_dynblocks(user: User, *, via: str = audit.VIA_UI) -> Outcome:
    require_admin(user, "traffic.dynblocks_clear")
    _console("clearDynBlocks()")
    audit.record("traffic.dynblocks_clear", via=via)
    return Outcome(notices=[("All dynamic blocks cleared.", "success")])


def add_dynblock(
    user: User, network: str, seconds: str | int = 3600, *, via: str = audit.VIA_UI
) -> Outcome:
    """Drop everything from ``network`` for ``seconds`` (up to a week)."""
    require_admin(user, "traffic.dynblocks_add")
    try:
        network = dm.check_network(network or "")
        seconds = dm.check_int(seconds, 1, 7 * 86400, "duration")
    except dm.ManagedConfigError as exc:
        raise ConfigError.from_managed(exc) from exc
    reason = dm.lua_str(f"Blocked from the panel by {user.username}")
    _console(f"addDynamicBlock({dm.lua_str(network)}, {reason}, DNSAction.Drop, {seconds})")
    audit.record("traffic.dynblocks_add", target=network, detail=f"{seconds}s", via=via)
    return Outcome(notices=[(f"{network} is blocked for {seconds} seconds.", "success")])


# ---------------------------------------------------------------------------
# Pools and backends
# ---------------------------------------------------------------------------


@dataclass
class PoolsPage:
    pools: list[DnsdistPool]
    backends: list[DnsdistBackend]
    #: dnsdist's live view of each backend, by name.
    live: dict
    notices: list[Notice] = field(default_factory=list)


def pools(user: User) -> PoolsPage:
    require_operator(user, "traffic.view")
    db = get_session()
    live, notices = {}, []
    try:
        for server in dnsdist.api_get(_config(), "/api/v1/servers/localhost").get("servers", []):
            live[server.get("name")] = server
    except Exception as exc:  # noqa: BLE001
        notices.append((f"Live state unavailable: {exc}", "warning"))
    return PoolsPage(
        pools=list(
            db.scalars(select(DnsdistPool).order_by(DnsdistPool.builtin.desc(), DnsdistPool.name))
        ),
        backends=list(
            db.scalars(select(DnsdistBackend).order_by(DnsdistBackend.pool, DnsdistBackend.order))
        ),
        live=live,
        notices=notices,
    )


def _rename_pool(db, pool: DnsdistPool, name: str) -> DnsdistPool:
    """Give ``pool`` a new name and repoint everything that named the old one.

    The name is the primary key and what backends, failover chains and rules
    refer to, so the row is replaced rather than edited, and the references
    follow it. Nothing is written until the caller commits.
    """
    old = pool.name
    if pool.builtin:
        raise Conflict("The built-in pools cannot be renamed.")
    if db.get(DnsdistPool, name) is not None:
        raise Conflict(f"A pool called {name} already exists.")

    renamed = DnsdistPool(
        name=name,
        description=pool.description,
        policy=pool.policy,
        cache_size=pool.cache_size,
        cache_max_ttl=pool.cache_max_ttl,
        cache_min_ttl=pool.cache_min_ttl,
        failover_pool=pool.failover_pool,
        builtin=False,
    )
    db.add(renamed)
    db.flush()  # the new key has to exist before anything can point at it
    for backend in db.scalars(select(DnsdistBackend).where(DnsdistBackend.pool == old)):
        backend.pool = name
    for other in db.scalars(select(DnsdistPool).where(DnsdistPool.failover_pool == old)):
        other.failover_pool = name
    for rule in db.scalars(select(DnsdistRule)):
        if rule.action == "pool" and (rule.action_value or "").strip() == old:
            rule.action_value = name
        matches = rule.matches
        touched = False
        for match in matches:
            if match.get("type") == "pool_down" and str(match.get("value", "")).strip() == old:
                match["value"] = name
                touched = True
        if touched:
            rule.matches_json = json.dumps(matches)
    db.flush()
    db.delete(pool)
    return renamed


def save_pool(
    user: User,
    *,
    name: str,
    original: str = "",
    description: str = "",
    policy: str = "",
    cache_size: int = 0,
    cache_max_ttl: int = 86400,
    cache_min_ttl: int = 0,
    failover_pool: str = "",
    via: str = audit.VIA_UI,
) -> Outcome:
    """Create a pool, or update the one called ``original``.

    A ``name`` different from ``original`` renames the pool, and the backends,
    failover chains and rules that name it follow.
    """
    require_admin(user, "traffic.pool_save")
    _serialize()
    db = get_session()
    name = (name or "").strip()
    try:
        dm.check_ident(name, "pool name")
    except dm.ManagedConfigError as exc:
        raise ConfigError.from_managed(exc) from exc
    pool = db.get(DnsdistPool, original) if original else None
    if pool is None:
        if db.get(DnsdistPool, name) is not None:
            raise Conflict(f"A pool called {name} already exists.")
        pool = DnsdistPool(name=name)
        db.add(pool)
    elif name != pool.name:
        pool = _rename_pool(db, pool, name)
    pool.description = (description or "")[:255]
    pool.policy = policy if policy in dm.POLICIES else "leastOutstanding"
    pool.cache_size = max(0, cache_size)
    pool.cache_max_ttl = max(1, cache_max_ttl)
    pool.cache_min_ttl = max(0, cache_min_ttl)
    failover = (failover_pool or "").strip()
    pool.failover_pool = failover if failover != pool.name else ""
    return _commit_and_apply("pool_save", target=pool.name, detail=f"policy={pool.policy}", via=via)


def delete_pool(user: User, name: str, *, via: str = audit.VIA_UI) -> Outcome:
    """Delete a pool with its backends; pools failing over to it stop doing so."""
    require_admin(user, "traffic.pool_delete")
    _serialize()
    db = get_session()
    pool = db.get(DnsdistPool, name)
    if pool is None:
        raise NotFound(f"There is no pool called {name}.")
    if pool.builtin:
        raise Conflict("The built-in pools cannot be deleted.")
    for backend in db.scalars(select(DnsdistBackend).where(DnsdistBackend.pool == name)):
        db.delete(backend)
    for other in db.scalars(select(DnsdistPool).where(DnsdistPool.failover_pool == name)):
        other.failover_pool = ""
    db.delete(pool)
    return _commit_and_apply("pool_delete", target=name, via=via)


def save_backend(
    user: User,
    *,
    backend_id: int = 0,
    pool: str,
    address: str,
    name: str = "",
    enabled: bool = True,
    weight: int = 1,
    order: int = 1,
    transport: str = "plain",
    tls_subject: str = "",
    doh_path: str = "",
    tls_verify: bool = False,
    health_mode: str = "auto",
    check_name: str = "",
    check_interval: int = 1,
    max_in_flight: int = 0,
    use_client_subnet: bool = False,
    via: str = audit.VIA_UI,
) -> Outcome:
    """Create a backend (``backend_id`` 0) or update one. New ones start enabled."""
    require_admin(user, "traffic.backend_save")
    _serialize()
    db = get_session()
    backend = db.get(DnsdistBackend, backend_id) if backend_id else DnsdistBackend()
    if backend is None:
        raise NotFound("There is no such backend.")
    pool = pool or ""
    if db.get(DnsdistPool, pool) is None:
        raise ValidationError("Choose a pool.")
    try:
        backend.address = dm.check_address(address or "")
    except dm.ManagedConfigError as exc:
        raise ConfigError.from_managed(exc) from exc
    backend.pool = pool
    backend.name = (name or backend.address)[:64]
    backend.enabled = enabled if backend_id else True
    backend.weight = weight or 1
    backend.order = order or 1
    backend.transport = transport if transport in dm.TRANSPORTS else "plain"
    backend.tls_subject = (tls_subject or "").strip()
    backend.doh_path = (doh_path or "/dns-query").strip()
    backend.tls_verify = tls_verify
    backend.health_mode = health_mode if health_mode in dm.HEALTH_MODES else "auto"
    backend.check_name = (check_name or "").strip()
    backend.check_interval = check_interval or 1
    backend.max_in_flight = max(0, max_in_flight)
    backend.use_client_subnet = use_client_subnet
    if not backend_id:
        db.add(backend)
    return _commit_and_apply("backend_save", target=backend.address, detail=f"pool={pool}", via=via)


def backend_op(user: User, backend_id: int, op: str, *, via: str = audit.VIA_UI) -> Outcome:
    """``op`` is ``delete`` or ``toggle`` (enabled on/off)."""
    require_admin(user, "traffic.backend_op")
    _serialize()
    db = get_session()
    backend = db.get(DnsdistBackend, backend_id)
    if backend is None:
        raise NotFound("There is no such backend.")
    if op == "delete":
        db.delete(backend)
    elif op == "toggle":
        backend.enabled = not backend.enabled
    else:
        raise NotFound(f"Unknown operation {op}.")
    return _commit_and_apply(f"backend_{op}", target=backend.address, via=via)


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


@dataclass
class RulesPage:
    query_rules: list[DnsdistRule]
    response_rules: list[DnsdistRule]
    #: The rule being edited, if any.
    edit: DnsdistRule | None
    pools: list[str]


def rules(user: User, edit_id: int | None = None) -> RulesPage:
    require_operator(user, "traffic.view")
    db = get_session()
    items = list(
        db.scalars(
            select(DnsdistRule).order_by(
                DnsdistRule.direction, DnsdistRule.position, DnsdistRule.id
            )
        )
    )
    return RulesPage(
        query_rules=[r for r in items if r.direction == "query"],
        response_rules=[r for r in items if r.direction == "response"],
        edit=db.get(DnsdistRule, edit_id or 0),
        pools=[p.name for p in db.scalars(select(DnsdistPool).order_by(DnsdistPool.name))],
    )


def save_rule(
    user: User,
    *,
    rule_id: int = 0,
    direction: str = "query",
    matches: list[dict],
    action: str,
    action_value: str = "",
    description: str = "",
    enabled: bool = True,
    via: str = audit.VIA_UI,
) -> Outcome:
    """Create a rule (``rule_id`` 0, appended last) or update one.

    ``matches`` are ``{"type": ..., "value": ...}`` dicts, all of which must
    match; ``direction`` is ``query`` or ``response``.
    """
    require_admin(user, "traffic.rule_save")
    _serialize()
    db = get_session()
    rule = db.get(DnsdistRule, rule_id) if rule_id else DnsdistRule()
    if rule is None:
        raise NotFound("There is no such rule.")
    direction = "response" if direction == "response" else "query"
    actions = dm.RESPONSE_ACTIONS if direction == "response" else dm.QUERY_ACTIONS
    if (action or "") not in actions:
        raise ValidationError("Choose an action.")
    rule.direction = direction
    rule.description = (description or "")[:255]
    rule.matches_json = json.dumps(matches)
    rule.action = action
    rule.action_value = (action_value or "")[:512]
    rule.enabled = enabled if rule_id else True
    if not rule_id:
        last = db.scalar(
            select(func.max(DnsdistRule.position)).where(DnsdistRule.direction == direction)
        )
        rule.position = (last or 0) + 10
        db.add(rule)
    return _commit_and_apply(
        "rule_save", target=rule.description or action, detail=rule.matches_json, via=via
    )


def rule_op(user: User, rule_id: int, op: str, *, via: str = audit.VIA_UI) -> Outcome:
    """``op`` is ``delete``, ``toggle``, ``up`` or ``down`` (one place in its list)."""
    require_admin(user, "traffic.rule_op")
    _serialize()
    db = get_session()
    rule = db.get(DnsdistRule, rule_id)
    if rule is None:
        raise NotFound("There is no such rule.")
    if op == "delete":
        db.delete(rule)
    elif op == "toggle":
        rule.enabled = not rule.enabled
    elif op in ("up", "down"):
        siblings = list(
            db.scalars(
                select(DnsdistRule)
                .where(DnsdistRule.direction == rule.direction)
                .order_by(DnsdistRule.position, DnsdistRule.id)
            )
        )
        for index, item in enumerate(siblings):
            item.position = index * 10
        index = siblings.index(rule)
        other = index - 1 if op == "up" else index + 1
        if 0 <= other < len(siblings):
            rule.position, siblings[other].position = siblings[other].position, rule.position
    else:
        raise NotFound(f"Unknown operation {op}.")
    return _commit_and_apply(f"rule_{op}", target=rule.description or rule.action, via=via)


# ---------------------------------------------------------------------------
# Blocklists
# ---------------------------------------------------------------------------


def _blocklist_dir() -> str:
    return os.path.join(_config()["DNSDIST_STATE_DIR"], "blocklists")


def _blocklist_path(item_id: int) -> str:
    """The CDB file of list ``item_id``, always inside the blocklist folder."""
    directory = os.path.realpath(_blocklist_dir())
    path = os.path.realpath(os.path.join(directory, f"{int(item_id)}.cdb"))
    if os.path.dirname(path) != directory:
        raise ValidationError("That is not a blocklist file.")
    return path


def _fetch_blocklist(item: DnsdistBlocklist) -> int:
    return dm.fetch_blocklist(
        item,
        _blocklist_dir(),
        allow_private=bool(_config().get("BLOCKLIST_ALLOW_PRIVATE_URLS")),
    )


def _download_blocklist(url: str) -> str:
    return dm.download_blocklist(
        url, allow_private=bool(_config().get("BLOCKLIST_ALLOW_PRIVATE_URLS"))
    )


@dataclass
class BlocklistsPage:
    items: list[DnsdistBlocklist]
    edit: DnsdistBlocklist | None


def blocklists(user: User, edit_id: int | None = None) -> BlocklistsPage:
    require_operator(user, "traffic.view")
    db = get_session()
    return BlocklistsPage(
        items=list(
            db.scalars(
                select(DnsdistBlocklist).order_by(DnsdistBlocklist.kind, DnsdistBlocklist.name)
            )
        ),
        edit=db.get(DnsdistBlocklist, edit_id or 0),
    )


def save_blocklist(
    user: User,
    *,
    item_id: int = 0,
    name: str,
    kind: str = "block",
    source: str = "inline",
    url: str = "",
    entries: str = "",
    list_format: str = "domains",
    action: str = "nxdomain",
    action_value: str = "",
    refresh_hours: int = 24,
    enabled: bool = True,
    via: str = audit.VIA_UI,
) -> Outcome:
    """Create (``item_id`` 0) or update a block or allow list, and load it.

    ``source`` is ``inline`` (``entries`` holds the names) or ``url`` (fetched
    now and every ``refresh_hours``). A list that cannot be loaded is not saved.
    """
    require_admin(user, "traffic.blocklist_save")
    db = get_session()
    name = (name or "").strip()
    if not name or len(name) > 64:
        raise ValidationError("Give the list a name.")
    source = "url" if source == "url" else "inline"
    url = (url or "").strip()
    if source == "url" and not url.startswith(("https://", "http://")):
        raise ValidationError("The list URL must start with https:// or http://.")

    # Download before anything is locked or written. A remote server that
    # stalls must neither hold the lock every other configuration change waits
    # on nor sit on a row lock another change then waits for.
    downloaded = ""
    if source == "url":
        try:
            downloaded = _download_blocklist(url)
        except Exception as exc:  # noqa: BLE001
            raise UpstreamError(f"The list could not be loaded: {exc}", cause=exc) from exc

    _serialize()
    item = db.get(DnsdistBlocklist, item_id) if item_id else DnsdistBlocklist()
    if item is None:
        raise NotFound("There is no such list.")
    item.name = name
    item.kind = "allow" if kind == "allow" else "block"
    item.source = source
    item.url = url
    item.entries = entries or ""
    item.list_format = list_format if list_format in LIST_FORMATS else "domains"
    item.action = action if action in dm.BLOCK_ACTIONS else "nxdomain"
    item.action_value = (action_value or "").strip()
    item.refresh_hours = max(1, refresh_hours)
    item.enabled = enabled if item_id else True
    if not item_id:
        db.add(item)
    db.flush()
    try:
        if source == "inline":
            item.entry_count = dm.compile_blocklist(item, _blocklist_dir())
        else:
            dm.record_fetch(item, dm.compile_blocklist(item, _blocklist_dir(), downloaded))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise UpstreamError(f"The list could not be loaded: {exc}", cause=exc) from exc
    return _commit_and_apply(
        "blocklist_save", target=item.name, detail=f"{item.entry_count} names", via=via
    )


def blocklist_op(user: User, item_id: int, op: str, *, via: str = audit.VIA_UI) -> Outcome:
    """``op`` is ``delete``, ``toggle`` or ``refresh`` (reload the names now)."""
    require_admin(user, "traffic.blocklist_op")
    if op in ("delete", "toggle"):
        # A refresh downloads and then records the outcome without rendering
        # anything, so it neither needs the lock nor may hold it while it waits
        # on a remote server.
        _serialize()
    db = get_session()
    item = db.get(DnsdistBlocklist, item_id)
    if item is None:
        raise NotFound("There is no such list.")
    path = ""
    if op == "delete":
        db.delete(item)
        path = _blocklist_path(item.id)
    elif op == "toggle":
        item.enabled = not item.enabled
    elif op == "refresh":
        try:
            if item.source == "url":
                _fetch_blocklist(item)
            else:
                item.entry_count = dm.compile_blocklist(item, _blocklist_dir())
        except Exception as exc:  # noqa: BLE001
            # Keeps what fetch_blocklist recorded about the failure.
            db.commit()
            raise UpstreamError(f"Refresh failed: {exc}", cause=exc) from exc
        db.commit()
        audit.record(
            "traffic.blocklist_refresh",
            target=item.name,
            detail=f"{item.entry_count} names",
            via=via,
        )
        return Outcome(
            notices=[
                (
                    f"{item.name}: {item.entry_count} names. "
                    "dnsdist picks the new file up within 30 seconds.",
                    "success",
                )
            ]
        )
    else:
        raise NotFound(f"Unknown operation {op}.")
    result = _commit_and_apply(f"blocklist_{op}", target=item.name, via=via)
    if op == "delete" and os.path.exists(path):
        os.unlink(path)
    return result


# ---------------------------------------------------------------------------
# Settings pages: protection and logging
# ---------------------------------------------------------------------------


def _stage_settings(settings: dict) -> None:
    db = get_session()
    row = db.get(AppSetting, dm.SETTINGS_KEY)
    value = json.dumps(settings, sort_keys=True)
    if row is None:
        db.add(AppSetting(key=dm.SETTINGS_KEY, value=value))
    else:
        row.value = value


def settings(user: User) -> dict:
    """The managed dnsdist settings, defaults filled in."""
    require_operator(user, "traffic.view")
    return dm.load_settings()


def save_protection(
    user: User,
    *,
    dyn_enabled: bool,
    limits: dict[str, int | None],
    dyn_action: str = "drop",
    exclude: str = "",
    truncate_any_udp: bool = False,
    refuse_unknown_opcodes: bool = False,
    ecs_v4: int = 24,
    ecs_v6: int = 56,
    via: str = audit.VIA_UI,
) -> Outcome:
    """Dynamic blocking thresholds, hardening switches and ECS prefix lengths.

    ``limits`` maps the names in :data:`DYNBLOCK_LIMITS` to new values; a
    missing or ``None`` value keeps the current one.
    """
    require_admin(user, "traffic.protection_save")
    _serialize()
    current = dm.load_settings()
    dyn = current["dynblocks"]
    dyn["enabled"] = dyn_enabled
    for key in DYNBLOCK_LIMITS:
        value = limits.get(key)
        dyn[key] = max(0, value if value is not None else dyn.get(key, 0))
    dyn["action"] = dyn_action if dyn_action in DYNBLOCK_ACTIONS else "drop"
    dyn["exclude"] = dm.split(exclude or "")
    current["hardening"]["truncate_any_udp"] = truncate_any_udp
    current["hardening"]["refuse_unknown_opcodes"] = refuse_unknown_opcodes
    current["ecs"]["v4"] = ecs_v4
    current["ecs"]["v6"] = ecs_v6
    _stage_settings(current)
    return _commit_and_apply("protection_save", detail=json.dumps(dyn, sort_keys=True), via=via)


def save_logging(
    user: User,
    *,
    dnstap: str = "",
    protobuf: str = "",
    sample: int = 100,
    responses: bool = False,
    identity: str = "powerdns",
    via: str = audit.VIA_UI,
) -> Outcome:
    """Where dnstap/protobuf logs go, how much is sampled (1-100 %), and as whom."""
    require_admin(user, "traffic.logging_save")
    _serialize()
    current = dm.load_settings()
    cfg = current["logging"]
    cfg["dnstap"] = (dnstap or "").strip()
    cfg["protobuf"] = (protobuf or "").strip()
    cfg["sample"] = min(100, max(1, sample))
    cfg["responses"] = responses
    cfg["identity"] = (identity or "powerdns").strip()
    _stage_settings(current)
    return _commit_and_apply("logging_save", detail=json.dumps(cfg, sort_keys=True), via=via)


# ---------------------------------------------------------------------------
# Encrypted DNS
# ---------------------------------------------------------------------------

_TRUE = ("1", "true", "yes", "on")


def certificate_info(path: str) -> dict:
    """Subject, issuer, names and expiry of a PEM certificate, or ``{"error": ...}``."""
    try:
        decoded = ssl._ssl._test_decode_cert(path)  # noqa: SLF001 - stdlib, no extra dependency
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    subject = dict(x[0] for x in decoded.get("subject", ()))
    issuer = dict(x[0] for x in decoded.get("issuer", ()))
    not_after = decoded.get("notAfter", "")
    try:
        expires = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
        days = (expires - datetime.now(UTC)).days
    except ValueError:
        expires, days = None, None
    return {
        "subject": subject.get("commonName", ""),
        "issuer": issuer.get("commonName", "") or issuer.get("organizationName", ""),
        "names": [v for k, v in decoded.get("subjectAltName", ()) if k == "DNS"],
        "expires": expires,
        "days": days,
    }


def dnscrypt_stamp(provider: str, address: str, public_key: bytes) -> str:
    """An sdns:// stamp clients can import (DNSCrypt, no logging/filter flags)."""

    def lp(data: bytes) -> bytes:
        return bytes([len(data)]) + data

    raw = (
        b"\x01"
        + struct.pack("<Q", 0)
        + lp(address.encode())
        + lp(public_key)
        + lp(provider.encode())
    )
    return "sdns://" + base64.urlsafe_b64encode(raw).decode().rstrip("=")


@dataclass
class EncryptedPage:
    listeners: list[dict]
    #: Where the certificate came from (acme, provided, self-signed).
    source: str
    cert: dict
    acme_domains: str
    acme_challenge: str
    #: The last lines of the ACME log.
    acme_log: str
    #: The DNSCrypt stamp, when DNSCrypt has a provider key.
    stamp: str
    doh_paths: str


def encrypted(user: User, public_host: str) -> EncryptedPage:
    """The encrypted listeners and certificate state.

    ``public_host`` is the name clients reach this server by, for the
    DNSCrypt stamp.
    """
    require_operator(user, "traffic.view")
    env = os.environ
    tls_dir = _config()["TLS_DIR"]
    listeners = []
    for key, label, default in (
        ("DOT", "DNS over TLS", "0.0.0.0:853"),
        ("DOH", "DNS over HTTPS", "0.0.0.0:443"),
        ("DOQ", "DNS over QUIC", "0.0.0.0:853"),
        ("DOH3", "DNS over HTTP/3", "0.0.0.0:443"),
        ("DNSCRYPT", "DNSCrypt", "0.0.0.0:8443"),
    ):
        listeners.append(
            {
                "label": label,
                "on": env.get(f"DNSDIST_{key}", "false").lower() in _TRUE,
                "listen": env.get(f"DNSDIST_{key}_LISTEN", default),
                "var": f"DNSDIST_{key}",
            }
        )
    try:
        with open(os.path.join(tls_dir, "source")) as handle:
            source = handle.read().strip()
    except OSError:
        source = ""
    acme_log = ""
    try:
        with open(os.path.join(tls_dir, "acme.log")) as handle:
            acme_log = "".join(handle.readlines()[-40:])
    except OSError:
        pass
    stamp = ""
    pub = os.path.join(_config()["DNSDIST_STATE_DIR"], "dnscrypt", "provider.pub")
    if os.path.exists(pub):
        hostname = (
            env.get("DNSDIST_TLS_HOSTNAME")
            or (env.get("ACME_DOMAINS") or "nomina.local").split(",")[0]
        )
        provider = env.get("DNSDIST_DNSCRYPT_PROVIDER") or f"2.dnscrypt-cert.{hostname}"
        port = env.get("DNSCRYPT_PORT", "8443")
        with open(pub, "rb") as handle:
            stamp = dnscrypt_stamp(provider, f"{public_host}:{port}", handle.read())
    return EncryptedPage(
        listeners=listeners,
        source=source,
        cert=certificate_info(os.path.join(tls_dir, "current.crt")),
        acme_domains=env.get("ACME_DOMAINS", ""),
        acme_challenge=env.get("ACME_CHALLENGE", "dns"),
        acme_log=acme_log,
        stamp=stamp,
        doh_paths=env.get("DNSDIST_DOH_PATHS", "/dns-query"),
    )


def request_acme_renewal(user: User, *, via: str = audit.VIA_UI) -> Outcome:
    """Ask the ACME client to renew the certificate within the minute."""
    require_admin(user, "traffic.acme_renew")
    if not os.environ.get("ACME_DOMAINS"):
        raise Conflict(
            "ACME is not configured: set ACME_DOMAINS and ACME_EMAIL.", category="warning"
        )
    with open(os.path.join(_config()["TLS_DIR"], "renew-now"), "w") as handle:
        handle.write(datetime.now(UTC).isoformat())
    audit.record("traffic.acme_renew", via=via)
    return Outcome(
        notices=[("Renewal requested; it starts within a minute. Watch the log below.", "success")]
    )


# ---------------------------------------------------------------------------
# Advanced: custom Lua
# ---------------------------------------------------------------------------


@dataclass
class AdvancedPage:
    #: The latest revisions, newest first.
    revisions: list[DnsdistLuaRevision]
    #: The custom Lua in effect.
    current: str
    #: The generated managed.lua, for reference.
    managed: str


def advanced(user: User) -> AdvancedPage:
    require_operator(user, "traffic.view")
    db = get_session()
    revisions = list(
        db.scalars(select(DnsdistLuaRevision).order_by(DnsdistLuaRevision.id.desc()).limit(20))
    )
    try:
        with open(dm.managed_path(_config())) as handle:
            managed = handle.read()
    except OSError:
        managed = ""
    return AdvancedPage(
        revisions=revisions, current=revisions[0].content if revisions else "", managed=managed
    )


def save_lua(user: User, content: str, note: str = "", *, via: str = audit.VIA_UI) -> Outcome:
    """Store a new revision of the custom Lua and apply it."""
    require_admin(user, "traffic.lua_save")
    _serialize()
    content = content or ""
    get_session().add(
        DnsdistLuaRevision(content=content, author=user.username, note=(note or "")[:255])
    )
    return _commit_and_apply("lua_save", detail=f"{len(content)} bytes", via=via)


def restore_lua(user: User, revision_id: int, *, via: str = audit.VIA_UI) -> Outcome:
    """Make an old revision current again, as a new revision."""
    require_admin(user, "traffic.lua_restore")
    _serialize()
    db = get_session()
    old = db.get(DnsdistLuaRevision, revision_id)
    if old is None:
        raise NotFound("There is no such revision.")
    db.add(
        DnsdistLuaRevision(
            content=old.content,
            author=user.username,
            note=f"restored revision {revision_id}",
        )
    )
    return _commit_and_apply("lua_restore", target=str(revision_id), via=via)
