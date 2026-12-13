"""dnsdist's managed configuration: what the panel's Traffic pages control.

The container renders dnsdist's static configuration (listeners, certificates,
the console, the two built-in backends) from the environment. Everything that
can change at runtime lives in ``managed.lua``, which this module renders
from the database and applies:

1. :func:`render` turns a :class:`State` into Lua. It is a pure function, so
   the tests pin its output exactly.
2. :func:`apply` writes the candidate, validates it with
   ``dnsdist --check-config`` against the static config, swaps it in, and
   loads it into the running dnsdist through the console.

The rendered file is idempotent: it first removes whatever a previous load
added (rules, panel-added servers, the dynamic-block group), then rebuilds it.
So loading it into a running dnsdist and starting dnsdist with it produce the
same result, and applying twice is the same as applying once.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

import requests
from requests.adapters import HTTPAdapter
from sqlalchemy import select

from . import dnsdist_console
from .cdb import write_cdb
from .database import get_session
from .models import (
    AppSetting,
    DnsdistBackend,
    DnsdistBlocklist,
    DnsdistLuaRevision,
    DnsdistPool,
    DnsdistRule,
)

log = logging.getLogger(__name__)

SETTINGS_KEY = "dnsdist.settings"
BUILTIN_SERVERS = {"recursor": "recursor", "auth": "authoritative"}

POLICIES = ("leastOutstanding", "firstAvailable", "wrandom", "whashed", "chashed", "roundrobin")
HEALTH_MODES = ("auto", "lazy", "up", "down")
TRANSPORTS = ("plain", "dot", "doh")

QUERY_MATCHES = {
    "qname_suffix": "Name or any name below it (comma separated)",
    "qname": "Exact name",
    "regex": "Name matches a regular expression (RE2)",
    "qtype": "Query type (A, AAAA, ANY, …)",
    "client": "Client address in networks (comma separated)",
    "not_client": "Client address not in networks",
    "rd": "Recursion desired",
    "no_rd": "No recursion desired",
    "tcp": "Over TCP (or DoT/DoH/DoQ)",
    "udp": "Over UDP",
    "opcode": "Opcode (Query, Notify, Update, …)",
    "edns_option": "Carries EDNS option code",
    "payload_over": "UDP payload size above",
    "doh_path": "DoH request path",
    "max_qps": "Above this many queries per second (over all clients)",
    "probability": "Randomly, this fraction of queries (0–1)",
    "pool_down": "Pool has no server up",
    "tag": "Tagged by an earlier rule",
}
RESPONSE_MATCHES = {
    "qname_suffix": QUERY_MATCHES["qname_suffix"],
    "qname": QUERY_MATCHES["qname"],
    "qtype": QUERY_MATCHES["qtype"],
    "client": QUERY_MATCHES["client"],
    "rcode": "Response code (NXDOMAIN, SERVFAIL, …)",
    "tag": QUERY_MATCHES["tag"],
}
QUERY_ACTIONS = {
    "pool": "Send to pool",
    "drop": "Drop silently",
    "refused": "Answer REFUSED",
    "nxdomain": "Answer NXDOMAIN",
    "servfail": "Answer SERVFAIL",
    "truncate": "Truncate (client retries over TCP)",
    "delay": "Delay by milliseconds (UDP)",
    "spoof": "Answer with addresses (comma separated)",
    "spoof_cname": "Answer with a CNAME",
    "no_cache": "Bypass the packet cache",
    "ecs": "Set EDNS Client Subnet",
    "no_recurse": "Clear the RD bit",
    "tee": "Also send a copy to address",
    "tag": "Tag the query (continues)",
    "allow": "Exempt from blocklists (continues)",
    "log": "Log the query (continues)",
}
RESPONSE_ACTIONS = {
    "drop": "Drop the response",
    "delay": "Delay by milliseconds",
    "max_ttl": "Cap TTLs at seconds",
    "min_ttl": "Raise TTLs to at least seconds",
    "clear_types": "Remove records of types (comma separated)",
    "tag": "Tag the response (continues)",
    "log": "Log the response (continues)",
}
BLOCK_ACTIONS = {
    "nxdomain": "NXDOMAIN",
    "refused": "REFUSED",
    "drop": "Drop",
    "spoof": "Answer with address (sinkhole)",
}

DEFAULT_SETTINGS: dict = {
    "dynblocks": {
        "enabled": True,
        "query_rate": 50,
        "window": 10,
        "duration": 60,
        "servfail_rate": 0,
        "nxdomain_rate": 0,
        "response_bytes": 0,
        "action": "drop",
        "exclude": [],
    },
    "ecs": {"v4": 24, "v6": 56},
    "hardening": {"truncate_any_udp": True, "refuse_unknown_opcodes": True},
    "logging": {
        "dnstap": "",
        "protobuf": "",
        "sample": 100,
        "responses": True,
        "identity": "powerdns",
    },
}

_NAME_RE = re.compile(
    r"^[A-Za-z0-9_*]([A-Za-z0-9_\-*]{0,62})(\.[A-Za-z0-9_]([A-Za-z0-9_\-]{0,62}))*\.?$"
)
_IDENT_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_QTYPE_RE = re.compile(r"^[A-Z0-9]{1,10}$")


class ManagedConfigError(ValueError):
    """The panel's state cannot be rendered: a bad value that slipped in."""


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def lua_str(value: str) -> str:
    """A Lua string literal. Every character that could end it is escaped."""
    if "\0" in value:
        raise ManagedConfigError("values must not contain NUL")
    escaped = (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    )
    return f'"{escaped}"'


def lua_list(values) -> str:
    return "{" + ", ".join(lua_str(v) for v in values) + "}"


def split(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,\s]+", value or "") if item.strip()]


def check_network(value: str) -> str:
    try:
        return str(ipaddress.ip_network(value, strict=False))
    except ValueError as exc:
        raise ManagedConfigError(f"{value!r} is not a network") from exc


def check_ip(value: str) -> str:
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError as exc:
        raise ManagedConfigError(f"{value!r} is not an IP address") from exc


def check_address(value: str) -> str:
    """An IP address with an optional port, as dnsdist writes them."""
    text = value.strip()
    host, port = text, ""
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest.lstrip(":")
    elif text.count(":") == 1:
        host, port = text.split(":")
    try:
        ipaddress.ip_address(host)
    except ValueError as exc:
        raise ManagedConfigError(f"{value!r} is not an IP address") from exc
    if port and not (port.isdigit() and 0 < int(port) < 65536):
        raise ManagedConfigError(f"{value!r} has an invalid port")
    return text


def check_name(value: str) -> str:
    name = value.strip().lower()
    if not name or not _NAME_RE.match(name):
        raise ManagedConfigError(f"{value!r} is not a domain name")
    return name


def check_ident(value: str, what: str = "name") -> str:
    if not _IDENT_RE.match(value or ""):
        raise ManagedConfigError(f"{value!r} is not a valid {what}")
    return value


def check_qtype(value: str) -> str:
    qtype = value.strip().upper()
    if not _QTYPE_RE.match(qtype):
        raise ManagedConfigError(f"{value!r} is not a record type")
    return qtype


def check_int(value, low: int, high: int, what: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ManagedConfigError(f"{what} must be a number") from exc
    if not low <= number <= high:
        raise ManagedConfigError(f"{what} must be between {low} and {high}")
    return number


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------


@dataclass
class State:
    """Everything managed.lua is rendered from, already loaded from the database."""

    recursive_networks: list[str]
    pools: list[DnsdistPool] = field(default_factory=list)
    backends: list[DnsdistBackend] = field(default_factory=list)
    rules: list[DnsdistRule] = field(default_factory=list)
    blocklists: list[DnsdistBlocklist] = field(default_factory=list)
    settings: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_SETTINGS)))
    custom_lua: str = ""
    blocklist_dir: str = "/var/lib/powerdns/dnsdist/blocklists"
    #: Addresses the container runtime rewrites outside clients to
    #: (DNS_NAT_SOURCE). Never recursion, never exempt from rate limits.
    nat_sources: list[str] = field(default_factory=list)


def merged_settings(stored: dict | None) -> dict:
    """Stored settings over the defaults, section by section."""
    result = json.loads(json.dumps(DEFAULT_SETTINGS))
    for section, values in (stored or {}).items():
        if isinstance(values, dict) and isinstance(result.get(section), dict):
            result[section].update(values)
    return result


def load_settings() -> dict:
    row = get_session().get(AppSetting, SETTINGS_KEY)
    try:
        return merged_settings(json.loads(row.value) if row else {})
    except ValueError:
        return merged_settings({})


def save_settings(settings: dict) -> None:
    db = get_session()
    row = db.get(AppSetting, SETTINGS_KEY)
    value = json.dumps(settings, sort_keys=True)
    if row is None:
        db.add(AppSetting(key=SETTINGS_KEY, value=value))
    else:
        row.value = value
    db.commit()


def seed_defaults(config) -> None:
    """Create the built-in pools and seed settings from the environment, once."""
    db = get_session()
    for name, description in (
        ("recursor", "Recursive queries from your own networks"),
        ("auth", "Everything else: your zones, answered authoritatively"),
    ):
        if db.get(DnsdistPool, name) is None:
            db.add(
                DnsdistPool(
                    name=name,
                    description=description,
                    builtin=True,
                    cache_size=int(config.get("DNSDIST_PACKET_CACHE_SIZE", 100000))
                    if name == "auth"
                    else 0,
                )
            )
    if db.get(AppSetting, SETTINGS_KEY) is None:
        settings = merged_settings({})
        qps = int(config.get("DNSDIST_MAX_QPS_PER_IP", 50))
        settings["dynblocks"]["enabled"] = qps > 0
        settings["dynblocks"]["query_rate"] = qps or 50
        settings["dynblocks"]["exclude"] = list(config.get("RECURSOR_ALLOW_FROM") or [])
        db.add(AppSetting(key=SETTINGS_KEY, value=json.dumps(settings, sort_keys=True)))
    db.commit()


def load_state(config) -> State:
    db = get_session()
    latest = db.scalars(
        select(DnsdistLuaRevision).order_by(DnsdistLuaRevision.id.desc()).limit(1)
    ).first()
    return State(
        recursive_networks=list(config.get("RECURSOR_ALLOW_FROM") or []),
        pools=list(db.scalars(select(DnsdistPool).order_by(DnsdistPool.name))),
        backends=list(db.scalars(select(DnsdistBackend).order_by(DnsdistBackend.id))),
        rules=list(db.scalars(select(DnsdistRule).order_by(DnsdistRule.position, DnsdistRule.id))),
        blocklists=list(db.scalars(select(DnsdistBlocklist).order_by(DnsdistBlocklist.id))),
        settings=load_settings(),
        custom_lua=latest.content if latest else "",
        blocklist_dir=os.path.join(config.get("DNSDIST_STATE_DIR", ""), "blocklists"),
        nat_sources=list(config.get("DNS_NAT_SOURCE") or []),
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _match_lua(match: dict, direction: str) -> str:
    kind = match.get("type", "")
    value = str(match.get("value", "")).strip()
    allowed = QUERY_MATCHES if direction == "query" else RESPONSE_MATCHES
    if kind not in allowed:
        raise ManagedConfigError(f"unknown match {kind!r}")
    if kind == "qname_suffix":
        names = [check_name(n).rstrip(".") for n in split(value)]
        if not names:
            raise ManagedConfigError("give at least one name")
        body = "; ".join(f"s:add({lua_str(n)})" for n in names)
        node = f"(function() local s = newSuffixMatchNode(); {body}; return s end)()"
        return f"SuffixMatchNodeRule({node})"
    if kind == "qname":
        return f"QNameRule({lua_str(check_name(value).rstrip('.') + '.')})"
    if kind == "regex":
        if not value:
            raise ManagedConfigError("give a regular expression")
        return f"RE2Rule({lua_str(value)})"
    if kind == "qtype":
        return f"QTypeRule(DNSQType.{check_qtype(value)})"
    if kind in ("client", "not_client"):
        nets = [check_network(n) for n in split(value)]
        if not nets:
            raise ManagedConfigError("give at least one network")
        rule = f"NetmaskGroupRule({lua_list(nets)})"
        return rule if kind == "client" else f"NotRule({rule})"
    if kind == "rd":
        return "RDRule()"
    if kind == "no_rd":
        return "NotRule(RDRule())"
    if kind == "tcp":
        return "TCPRule(true)"
    if kind == "udp":
        return "TCPRule(false)"
    if kind == "opcode":
        opcode = value.strip().capitalize()
        if opcode not in ("Query", "Iquery", "Status", "Notify", "Update"):
            raise ManagedConfigError(f"{value!r} is not an opcode")
        return f"OpcodeRule(DNSOpcode.{opcode})"
    if kind == "edns_option":
        return f"EDNSOptionRule({check_int(value, 0, 65535, 'EDNS option code')})"
    if kind == "payload_over":
        return f'PayloadSizeRule("greater", {check_int(value, 0, 65535, "payload size")})'
    if kind == "doh_path":
        if not value.startswith("/"):
            raise ManagedConfigError("a DoH path starts with /")
        return f"HTTPPathRule({lua_str(value)})"
    if kind == "max_qps":
        return f"MaxQPSRule({check_int(value, 1, 10_000_000, 'queries per second')})"
    if kind == "probability":
        try:
            fraction = float(value)
        except ValueError as exc:
            raise ManagedConfigError("probability must be a number") from exc
        if not 0 < fraction <= 1:
            raise ManagedConfigError("probability must be above 0 and at most 1")
        return f"ProbaRule({fraction:g})"
    if kind == "pool_down":
        return f"NotRule(PoolAvailableRule({lua_str(check_ident(value, 'pool'))}))"
    if kind == "tag":
        return f"TagRule({lua_str(check_ident(value, 'tag'))})"
    if kind == "rcode":
        rcode = value.strip().upper()
        if rcode not in ("NOERROR", "FORMERR", "SERVFAIL", "NXDOMAIN", "NOTIMP", "REFUSED"):
            raise ManagedConfigError(f"{value!r} is not a response code")
        return f"RCodeRule(DNSRCode.{rcode})"
    raise ManagedConfigError(f"unhandled match {kind!r}")  # pragma: no cover


def _query_action_lua(action: str, value: str) -> str:
    value = (value or "").strip()
    if action == "pool":
        return f"PoolAction({lua_str(check_ident(value, 'pool'))})"
    if action == "drop":
        return "DropAction()"
    if action in ("refused", "nxdomain", "servfail"):
        return f"RCodeAction(DNSRCode.{action.upper()})"
    if action == "truncate":
        return "TCAction()"
    if action == "delay":
        return f"DelayAction({check_int(value, 1, 10000, 'delay')})"
    if action == "spoof":
        addresses = [check_ip(a) for a in split(value)]
        if not addresses:
            raise ManagedConfigError("give at least one address to answer with")
        return f"SpoofAction({lua_list(addresses)})"
    if action == "spoof_cname":
        return f"SpoofCNAMEAction({lua_str(check_name(value).rstrip('.') + '.')})"
    if action == "no_cache":
        return "SetSkipCacheAction()"
    if action == "ecs":
        return f"SetECSAction({lua_str(check_network(value))})"
    if action == "no_recurse":
        return "SetNoRecurseAction()"
    if action == "tee":
        return f"TeeAction({lua_str(check_address(value))})"
    if action == "tag":
        return f'SetTagAction({lua_str(check_ident(value, "tag"))}, "1")'
    if action == "allow":
        return 'SetTagAction("pdns-allow", "1")'
    if action == "log":
        return 'LogAction("", false, true, false, false, true)'
    raise ManagedConfigError(f"unknown action {action!r}")


def _response_action_lua(action: str, value: str) -> str:
    value = (value or "").strip()
    if action == "drop":
        return "DropResponseAction()"
    if action == "delay":
        return f"DelayResponseAction({check_int(value, 1, 10000, 'delay')})"
    if action == "max_ttl":
        return f"SetMaxTTLResponseAction({check_int(value, 0, 604800, 'TTL')})"
    if action == "min_ttl":
        return f"SetMinTTLResponseAction({check_int(value, 0, 604800, 'TTL')})"
    if action == "clear_types":
        types = [check_qtype(t) for t in split(value)]
        if not types:
            raise ManagedConfigError("give at least one record type")
        return "ClearRecordTypesResponseAction({" + ", ".join(f"DNSQType.{t}" for t in types) + "})"
    if action == "tag":
        return f'SetTagResponseAction({lua_str(check_ident(value, "tag"))}, "1")'
    if action == "log":
        return 'LogResponseAction("", true, false, false, true)'
    raise ManagedConfigError(f"unknown response action {action!r}")


def _rule_selector(matches: list[dict], direction: str) -> str:
    if not matches:
        return "AllRule()"
    parts = [_match_lua(m, direction) for m in matches]
    return parts[0] if len(parts) == 1 else "AndRule({" + ", ".join(parts) + "})"


def _block_action_lua(blocklist: DnsdistBlocklist) -> str:
    if blocklist.action == "spoof":
        address = check_ip(blocklist.action_value or "0.0.0.0")
        return f"SpoofAction({lua_list([address])})"
    if blocklist.action == "drop":
        return "DropAction()"
    if blocklist.action in ("nxdomain", "refused"):
        return f"RCodeAction(DNSRCode.{blocklist.action.upper()})"
    raise ManagedConfigError(f"unknown blocklist action {blocklist.action!r}")


def _lookup(item: DnsdistBlocklist) -> str:
    """Suffix lookup of the query name in a list's CDB file (plain-text keys)."""
    return f"KeyValueStoreLookupRule(pdnsList{int(item.id)}, KeyValueLookupKeySuffix(0, false))"


def _server_lua(backend: DnsdistBackend) -> str:
    opts = [
        f"address={lua_str(check_address(backend.address))}",
        f'name="panel-{int(backend.id)}"',
        f"pool={lua_str(check_ident(backend.pool, 'pool'))}",
        f"weight={check_int(backend.weight, 1, 1000, 'weight')}",
        f"order={check_int(backend.order, 1, 1000, 'order')}",
        f"checkInterval={check_int(backend.check_interval, 1, 3600, 'check interval')}",
    ]
    mode = backend.health_mode if backend.health_mode in HEALTH_MODES else "auto"
    opts.append(f"healthCheckMode={lua_str(mode)}")
    if backend.check_name:
        opts.append(f"checkName={lua_str(check_name(backend.check_name))}")
    if backend.max_in_flight:
        opts.append(f"maxInFlight={check_int(backend.max_in_flight, 0, 65535, 'max in flight')}")
    if backend.use_client_subnet:
        opts.append("useClientSubnet=true")
    if backend.transport in ("dot", "doh"):
        opts.append('tls="openssl"')
        if backend.tls_subject:
            opts.append(f"subjectName={lua_str(check_name(backend.tls_subject).rstrip('.'))}")
        opts.append(f"validateCertificates={'true' if backend.tls_verify else 'false'}")
        if backend.transport == "doh":
            path = backend.doh_path or "/dns-query"
            if not path.startswith("/"):
                raise ManagedConfigError("a DoH path starts with /")
            opts.append(f"dohPath={lua_str(path)}")
    return "newServer({" + ", ".join(opts) + "})"


def _routing(lines: list[str], condition: str, start: str, pools: dict[str, DnsdistPool]) -> None:
    """Send ``condition`` to ``start``, falling over along the pool chain."""
    chain, seen, current = [], set(), start
    while current and current not in seen and current in pools:
        chain.append(current)
        seen.add(current)
        current = pools[current].failover_pool
    for pool in chain[:-1] if len(chain) > 1 else []:
        sel = f"AndRule({{{condition}, PoolAvailableRule({lua_str(pool)})}})"
        lines.append(f"addAction({sel}, PoolAction({lua_str(pool)}))")
    if len(chain) > 1:
        # Everything before the last pool is down: try the last one.
        lines.append(f"addAction({condition}, PoolAction({lua_str(chain[-1])}))")
    else:
        lines.append(f"addAction({condition}, PoolAction({lua_str(start)}))")


def _nat_hosts(state: State) -> list[str]:
    """DNS_NAT_SOURCE as host networks (/32 or /128)."""
    hosts = []
    for value in state.nat_sources:
        try:
            hosts.append(str(ipaddress.ip_network(ipaddress.ip_address(value.strip()))))
        except ValueError as exc:
            raise ManagedConfigError(f"DNS_NAT_SOURCE: {value!r} is not an address") from exc
    return hosts


def render(state: State) -> str:
    lines: list[str] = [
        "-- Managed by Nomina (Traffic). Rewritten on every change from the",
        "-- panel and reloaded live; edits here are lost. Custom Lua goes in",
        "-- Traffic -> Advanced.",
        "",
        "-- Undo what a previous load of this file did.",
        "clearRules()",
        "clearResponseRules()",
        "for _, s in ipairs(getServers()) do",
        '  if string.sub(s:getName(), 1, 6) == "panel-" then rmServer(s) end',
        "end",
        "",
    ]
    pools = {p.name: p for p in state.pools}
    for builtin in ("recursor", "auth"):
        pools.setdefault(builtin, DnsdistPool(name=builtin, builtin=True, cache_size=0))
    enabled_backends = [b for b in state.backends if b.enabled]

    lines.append("-- Pools: load-balancing policy and packet cache.")
    for name, pool in sorted(pools.items()):
        check_ident(name, "pool")
        policy = pool.policy if pool.policy in POLICIES else "leastOutstanding"
        lines.append(f"setPoolServerPolicy({policy}, {lua_str(name)})")
        if pool.cache_size:
            size = check_int(pool.cache_size, 1, 100_000_000, "cache size")
            max_ttl = check_int(pool.cache_max_ttl or 86400, 1, 604800, "maximum TTL")
            min_ttl = check_int(pool.cache_min_ttl or 0, 0, 604800, "minimum TTL")
            lines.append(
                f"getPool({lua_str(name)}):setCache(newPacketCache({size}, "
                f"{{maxTTL={max_ttl}, minTTL={min_ttl}}}))"
            )
        else:
            lines.append(f"getPool({lua_str(name)}):unsetCache()")
    lines.append("")

    lines.append("-- Extra backends. A built-in server is health-checked as soon as it")
    lines.append("-- shares its pool with another; alone, there is nothing to fail over to.")
    shared = {b.pool for b in enabled_backends}
    for pool, server in BUILTIN_SERVERS.items():
        mode = "setAuto()" if pool in shared else "setUp()"
        lines.append(
            f"for _, s in ipairs(getServers()) do "
            f'if s:getName() == "{server}" then s:{mode} end end'
        )
    for backend in enabled_backends:
        lines.append(_server_lua(backend))
    lines.append("")

    logging_cfg = state.settings["logging"]
    if logging_cfg.get("dnstap") or logging_cfg.get("protobuf"):
        lines.append("-- Query logging.")
        sample = check_int(logging_cfg.get("sample", 100), 1, 100, "sample")
        selector = "AllRule()" if sample == 100 else f"ProbaRule({sample / 100:g})"
        identity = lua_str(check_ident(logging_cfg.get("identity") or "powerdns", "identity"))
        if logging_cfg.get("dnstap"):
            target = lua_str(check_address(logging_cfg["dnstap"]))
            lines.append(f"pdnsDnstap = newFrameStreamTcpLogger({target})")
            lines.append(f"addAction({selector}, DnstapLogAction({identity}, pdnsDnstap))")
            if logging_cfg.get("responses"):
                action = f"DnstapLogResponseAction({identity}, pdnsDnstap)"
                lines.append(f"addResponseAction({selector}, {action})")
        if logging_cfg.get("protobuf"):
            target = lua_str(check_address(logging_cfg["protobuf"]))
            options = f"{{serverID={identity}}}"
            lines.append(f"pdnsProtobuf = newRemoteLogger({target})")
            lines.append(f"addAction({selector}, RemoteLogAction(pdnsProtobuf, nil, {options}))")
            if logging_cfg.get("responses"):
                action = f"RemoteLogResponseAction(pdnsProtobuf, nil, true, {options})"
                lines.append(f"addResponseAction({selector}, {action})")
        lines.append("")

    allowlists = [b for b in state.blocklists if b.enabled and b.kind == "allow"]
    blocklists = [b for b in state.blocklists if b.enabled and b.kind == "block"]
    if allowlists or blocklists:
        lines.append("-- Blocklists and allow-lists, looked up by suffix in CDB files.")
    for item in allowlists + blocklists:
        path = os.path.join(state.blocklist_dir, f"{int(item.id)}.cdb")
        lines.append(f"pdnsList{int(item.id)} = newCDBKVStore({lua_str(path)}, 30)")
    for item in allowlists:
        lookup = (
            f"KeyValueStoreLookupRule(pdnsList{int(item.id)}, KeyValueLookupKeySuffix(0, false))"
        )
        lines.append(f'addAction({lookup}, SetTagAction("pdns-allow", "1"))  -- {item.name}')
    lines.append("")

    query_rules = [r for r in state.rules if r.enabled and r.direction == "query"]
    if query_rules:
        lines.append("-- Query rules, in order.")
    for rule in query_rules:
        action = rule.action
        if action not in QUERY_ACTIONS:
            raise ManagedConfigError(f"rule {rule.id}: unknown action {action!r}")
        lines.append(
            f"addAction({_rule_selector(rule.matches, 'query')}, "
            f"{_query_action_lua(action, rule.action_value)})  -- #{int(rule.id)}"
        )
    for item in blocklists:
        lookup = (
            f"KeyValueStoreLookupRule(pdnsList{int(item.id)}, KeyValueLookupKeySuffix(0, false))"
        )
        selector = f'AndRule({{NotRule(TagRule("pdns-allow")), {lookup}}})'
        lines.append(f"addAction({selector}, {_block_action_lua(item)})  -- {item.name}")
    lines.append("")

    hardening = state.settings["hardening"]
    lines.append("-- Hardening.")
    if hardening.get("truncate_any_udp"):
        lines.append("addAction(AndRule({QTypeRule(DNSQType.ANY), TCPRule(false)}), TCAction())")
    if hardening.get("refuse_unknown_opcodes"):
        lines.append(
            "addAction(AndRule({NotRule(OpcodeRule(DNSOpcode.Query)), "
            "NotRule(OpcodeRule(DNSOpcode.Notify))}), RCodeAction(DNSRCode.NOTIMP))"
        )
    lines.append("")

    lines.append("-- Routing: recursion for your own networks, everything else authoritative.")
    nets = [check_network(n) for n in state.recursive_networks]
    lines.append("pdnsRecursive = newNMG()")
    lines.append(f"for _, m in ipairs({lua_list(nets)}) do pdnsRecursive:addMask(m) end")
    nat = _nat_hosts(state)
    if nat:
        # Behind source NAT every outside client arrives from these addresses,
        # which usually sit inside a private range: carve them back out.
        lines.append(f'for _, m in ipairs({lua_list(nat)}) do pdnsRecursive:addMask("!" .. m) end')
    _routing(lines, "AndRule({RDRule(), NetmaskGroupRule(pdnsRecursive)})", "recursor", pools)
    _routing(lines, "AllRule()", "auth", pools)
    lines.append("")

    response_rules = [r for r in state.rules if r.enabled and r.direction == "response"]
    if response_rules:
        lines.append("-- Response rules, in order.")
    for rule in response_rules:
        if rule.action not in RESPONSE_ACTIONS:
            raise ManagedConfigError(f"rule {rule.id}: unknown response action {rule.action!r}")
        lines.append(
            f"addResponseAction({_rule_selector(rule.matches, 'response')}, "
            f"{_response_action_lua(rule.action, rule.action_value)})  -- #{int(rule.id)}"
        )
    if response_rules:
        lines.append("")

    ecs = state.settings["ecs"]
    lines.append("-- EDNS Client Subnet, for backends with useClientSubnet.")
    lines.append(f"setECSSourcePrefixV4({check_int(ecs.get('v4', 24), 0, 32, 'ECS IPv4 prefix')})")
    lines.append(f"setECSSourcePrefixV6({check_int(ecs.get('v6', 56), 0, 128, 'ECS IPv6 prefix')})")
    lines.append("")

    dyn = state.settings["dynblocks"]
    lines.append("-- Dynamic blocks: clients that misbehave are blocked for a while.")
    if dyn.get("enabled"):
        window = check_int(dyn.get("window", 10), 1, 3600, "window")
        duration = check_int(dyn.get("duration", 60), 1, 86400, "block duration")
        action = {
            "drop": "Drop",
            "refused": "Refused",
            "truncate": "Truncate",
            "nxdomain": "Nxdomain",
        }.get(dyn.get("action", "drop"), "Drop")
        lines.append("pdnsDynBlocks = dynBlockRulesGroup()")
        rate = check_int(dyn.get("query_rate", 0), 0, 10_000_000, "query rate")
        if rate:
            lines.append(
                f'pdnsDynBlocks:setQueryRate({rate}, {window}, "Exceeded {rate} queries/s", '
                f"{duration}, DNSAction.{action})"
            )
        for rcode, key in (("SERVFAIL", "servfail_rate"), ("NXDOMAIN", "nxdomain_rate")):
            value = check_int(dyn.get(key, 0), 0, 10_000_000, key)
            if value:
                lines.append(
                    f"pdnsDynBlocks:setRCodeRate(DNSRCode.{rcode}, {value}, {window}, "
                    f'"Exceeded {value} {rcode}/s", {duration}, DNSAction.{action})'
                )
        response_bytes = check_int(
            dyn.get("response_bytes", 0), 0, 10_000_000_000, "response bytes"
        )
        if response_bytes:
            lines.append(
                f"pdnsDynBlocks:setResponseByteRate({response_bytes}, {window}, "
                f'"Exceeded {response_bytes} response bytes/s", {duration}, DNSAction.{action})'
            )
        exclude = [check_network(n) for n in dyn.get("exclude") or []]
        if exclude:
            lines.append(f"pdnsDynBlocks:excludeRange({lua_list(exclude)})")
        nat = _nat_hosts(state)
        if nat:
            # The more specific range wins, so this re-includes NATed clients
            # that an excluded private range would otherwise cover.
            lines.append(f"pdnsDynBlocks:includeRange({lua_list(nat)})")
        lines.append("function maintenance() pdnsDynBlocks:apply() end")
    else:
        lines.append("pdnsDynBlocks = nil")
        lines.append("function maintenance() end")
    lines.append("")

    if state.custom_lua.strip():
        lines.append("-- Custom Lua (Traffic -> Advanced).")
        lines.append(state.custom_lua.rstrip())
        lines.append("")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Blocklists
# ---------------------------------------------------------------------------

_HOSTS_SKIP = {
    "localhost",
    "localhost.localdomain",
    "local",
    "broadcasthost",
    "0.0.0.0",
    "ip6-localhost",
}


def parse_list(text: str, list_format: str) -> list[str]:
    """Domains from a list in one of the common formats, normalised."""
    names: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("!"):
            continue
        if list_format == "hosts":
            parts = line.split()
            candidates = parts[1:] if len(parts) > 1 else parts
        elif list_format == "adblock":
            if not line.startswith("||"):
                continue
            candidates = [line[2:].split("^", 1)[0].split("$", 1)[0]]
        else:
            candidates = [line.split()[0]]
        for candidate in candidates:
            name = candidate.strip().strip(".").lower()
            if name in _HOSTS_SKIP or not name or "." not in name:
                continue
            if _NAME_RE.match(name) and "*" not in name:
                names.add(name)
    return sorted(names)


def compile_blocklist(item: DnsdistBlocklist, directory: str, text: str | None = None) -> int:
    """Write ``item``'s CDB file; returns the number of names in it."""
    names = parse_list(item.entries if text is None else text, item.list_format)
    os.makedirs(directory, exist_ok=True)
    return write_cdb(
        os.path.join(directory, f"{int(item.id)}.cdb"),
        ((name.encode("ascii", "ignore"), b"1") for name in names),
    )


def _resolve_list_url(url: str, allow_private: bool = False) -> tuple[SplitResult, list[str]]:
    """Check ``url`` and return its parts and the addresses to connect to.

    Only http(s), no credentials in the URL, and -- unless ``allow_private``
    (BLOCKLIST_ALLOW_PRIVATE_URLS) -- every address the host resolves to must
    be public, so a list URL cannot be used to reach the panel's loopback
    APIs, the container network or a cloud metadata endpoint. The download
    then connects to the returned address rather than resolving the name
    again, so a second DNS answer cannot point it somewhere else.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("the list URL must be an http:// or https:// address")
    if parts.username or parts.password:
        raise ValueError("the list URL must not contain a user name or password")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        infos = socket.getaddrinfo(parts.hostname, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, ValueError) as exc:
        raise ValueError(f"{parts.hostname} could not be resolved") from exc
    addresses = [ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]) for info in infos]
    if not addresses:
        raise ValueError(f"{parts.hostname} could not be resolved")
    if not allow_private:
        for address in addresses:
            mapped = getattr(address, "ipv4_mapped", None)
            if not (mapped or address).is_global:
                raise ValueError(
                    f"{parts.hostname} resolves to {address}, which is not a public "
                    "address; set BLOCKLIST_ALLOW_PRIVATE_URLS=true to allow it"
                )
    # Keep the resolver's order, drop repeats (one entry per socket type).
    return parts, list(dict.fromkeys(str(address) for address in addresses))


def check_list_url(url: str, allow_private: bool = False) -> str:
    """``url`` if it is a list address the panel may fetch, else ValueError."""
    _resolve_list_url(url, allow_private)
    return url


class _PinnedHostAdapter(HTTPAdapter):
    """Connects to an address given in the URL but verifies TLS for ``hostname``."""

    def __init__(self, hostname: str, **kwargs):
        self._hostname = hostname
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs):
        kwargs["server_hostname"] = self._hostname
        kwargs["assert_hostname"] = self._hostname
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        # With HTTPS_PROXY set, requests uses a separate pool from this one.
        proxy_kwargs["server_hostname"] = self._hostname
        proxy_kwargs["assert_hostname"] = self._hostname
        return super().proxy_manager_for(proxy, **proxy_kwargs)


def _pinned_get(session: requests.Session, parts: SplitResult, address: str) -> requests.Response:
    """GET ``parts`` from ``address``, keeping its name for Host and TLS."""
    ip = ipaddress.ip_address(address)
    netloc = f"[{ip}]" if ip.version == 6 else str(ip)
    if parts.port:
        netloc += f":{parts.port}"
    target = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    if parts.scheme == "https":
        session.mount("https://", _PinnedHostAdapter(parts.hostname or ""))
    return session.get(
        target,
        headers={"Host": parts.netloc},
        timeout=60,
        stream=True,
        allow_redirects=False,
    )


def _get_first_reachable(
    session: requests.Session, parts: SplitResult, addresses: list[str]
) -> requests.Response:
    """GET from each checked address in turn until one connects."""
    for address in addresses[:-1]:
        try:
            return _pinned_get(session, parts, address)
        except requests.ConnectionError as exc:
            log.info(
                "%s via %s unreachable, trying the next address: %s", parts.hostname, address, exc
            )
    return _pinned_get(session, parts, addresses[-1])


#: How many redirects a list download may follow; each target is checked.
MAX_LIST_REDIRECTS = 5


def download_blocklist(
    url: str,
    max_bytes: int = 64 * 1024 * 1024,
    *,
    allow_private: bool = False,
) -> str:
    """Download a URL list and return its text. Touches no database row."""
    for _ in range(MAX_LIST_REDIRECTS + 1):
        parts, addresses = _resolve_list_url(url, allow_private)
        with requests.Session() as session:
            response = _get_first_reachable(session, parts, addresses)
            if response.is_redirect:
                location = response.headers.get("Location", "")
                response.close()
                url = urljoin(url, location)
                continue
            response.raise_for_status()
            chunks, size = [], 0
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError(f"the list is larger than {max_bytes // (1024 * 1024)} MB")
                chunks.append(chunk)
        break
    else:
        raise ValueError(f"more than {MAX_LIST_REDIRECTS} redirects")
    return b"".join(chunks).decode("utf-8", errors="replace")


def record_fetch(item: DnsdistBlocklist, count: int) -> None:
    item.entry_count = count
    item.last_error = ""
    item.last_fetched_at = datetime.now(UTC)


def fetch_blocklist(
    item: DnsdistBlocklist,
    directory: str,
    max_bytes: int = 64 * 1024 * 1024,
    *,
    allow_private: bool = False,
) -> int:
    """Download a URL list, compile it, and record the outcome on ``item``."""
    try:
        text = download_blocklist(item.url, max_bytes, allow_private=allow_private)
        count = compile_blocklist(item, directory, text)
    except (requests.RequestException, ValueError, OSError) as exc:
        item.last_error = str(exc)[:1000]
        item.last_fetched_at = datetime.now(UTC)
        raise
    record_fetch(item, count)
    return count


def refresh_due_blocklists(config) -> list[str]:
    """Fetch every URL list whose refresh interval has passed."""
    db = get_session()
    directory = os.path.join(config["DNSDIST_STATE_DIR"], "blocklists")
    refreshed = []
    now = datetime.now(UTC)
    for item in db.scalars(select(DnsdistBlocklist).where(DnsdistBlocklist.source == "url")):
        if not item.enabled or not item.url:
            continue
        last = item.last_fetched_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        if last and now - last < timedelta(hours=max(1, item.refresh_hours)):
            continue
        try:
            fetch_blocklist(
                item,
                directory,
                allow_private=bool(config.get("BLOCKLIST_ALLOW_PRIVATE_URLS")),
            )
            refreshed.append(item.name)
        except Exception as exc:  # noqa: BLE001 - recorded on the row
            log.warning("blocklist %s could not be refreshed: %s", item.name, exc)
        db.commit()
    return refreshed


# ---------------------------------------------------------------------------
# Applying
# ---------------------------------------------------------------------------


@dataclass
class ApplyResult:
    ok: bool
    message: str
    live: bool = False


def managed_path(config) -> str:
    return os.path.join(config["DNSDIST_STATE_DIR"], "managed.lua")


def check(config, text: str) -> tuple[bool, str]:
    """Validate ``text`` with dnsdist --check-config against the static config."""
    state_dir = config["DNSDIST_STATE_DIR"]
    static = os.path.join(state_dir, "check-static.lua")
    binary = config.get("DNSDIST_BINARY") or "/usr/bin/dnsdist"
    if not (os.path.exists(static) and os.path.exists(binary)):
        return True, "not checked: dnsdist is not installed here"
    fd, candidate = tempfile.mkstemp(prefix=".managed-", suffix=".lua", dir=state_dir)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
        env = dict(os.environ, PDNS_ADMIN_MANAGED_CANDIDATE=candidate)
        result = subprocess.run(  # noqa: S603 - fixed binary, no shell
            [binary, "--check-config", "-C", static],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
    finally:
        os.unlink(candidate)
    output = (result.stdout + result.stderr).strip()
    if result.returncode != 0:
        return False, output[-2000:] or "dnsdist rejected the configuration"
    return True, output


def apply(config, state: State | None = None, *, push: bool = True) -> ApplyResult:
    """Render, validate, save and (when dnsdist is running) load managed.lua."""
    if state is None:
        state = load_state(config)
    try:
        text = render(state)
    except ManagedConfigError as exc:
        return ApplyResult(False, str(exc))
    ok, output = check(config, text)
    if not ok:
        return ApplyResult(False, f"dnsdist rejected the new configuration: {output}")

    path = managed_path(config)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".managed-", dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.chmod(tmp, 0o664)
    os.replace(tmp, path)

    if not push:
        return ApplyResult(True, "saved; applies when dnsdist next starts")
    try:
        with dnsdist_console.from_config(config) as console:
            output = console.run(f"dofile({lua_str(path)})")
    except dnsdist_console.ConsoleError as exc:
        return ApplyResult(
            True, f"saved, but dnsdist could not be reached ({exc}); it applies on its next start"
        )
    if output.strip():
        # dofile() prints nothing on success; anything here is an error.
        return ApplyResult(False, f"dnsdist reported: {output.strip()[:2000]}")
    return ApplyResult(True, "applied", live=True)


def console_command(config, command: str) -> str:
    """Run one read-only console command (top clients, ring search, …)."""
    with dnsdist_console.from_config(config) as console:
        return console.run(command)
