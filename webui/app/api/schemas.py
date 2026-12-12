"""Request and response bodies, as marshmallow schemas.

They do two jobs: flask-smorest validates requests against them, and they
become the ``components/schemas`` of the OpenAPI document. Validation that
needs the panel's rules (record contents, names, limits) stays in the
services, so the API and the HTML forms reject the same things.
"""

from __future__ import annotations

from marshmallow import Schema, fields, validate

from ..dnsdist_managed import (
    BLOCK_ACTIONS,
    HEALTH_MODES,
    POLICIES,
    QUERY_ACTIONS,
    QUERY_MATCHES,
    RESPONSE_ACTIONS,
    RESPONSE_MATCHES,
    TRANSPORTS,
)
from ..pdns import ZONE_KINDS
from ..services.traffic import DYNBLOCK_ACTIONS, DYNBLOCK_LIMITS, LIST_FORMATS

ROLES = ("admin", "operator", "user")


class Message(Schema):
    text = fields.String()
    level = fields.String(metadata={"description": "success, info, warning or danger"})


class Messages(Schema):
    messages = fields.List(fields.Nested(Message))


# ---------------------------------------------------------------------------
# System
# ---------------------------------------------------------------------------


class SystemInfo(Schema):
    version = fields.String()
    api_version = fields.String()
    database_mode = fields.String(metadata={"description": "internal or external"})
    forwarding = fields.Boolean(metadata={"description": "Whether the recursor is configured"})
    traffic = fields.Boolean(metadata={"description": "Whether dnsdist is managed"})
    user = fields.String(metadata={"description": "The token's owner"})
    role = fields.String()
    scope = fields.String()


class Health(Schema):
    status = fields.String(metadata={"description": "ok or degraded"})
    database = fields.Boolean()
    powerdns = fields.Boolean()
    recursor = fields.Boolean(metadata={"description": "Only present when configured"})


# ---------------------------------------------------------------------------
# Zones and records
# ---------------------------------------------------------------------------


class Record(Schema):
    content = fields.String(required=True)
    disabled = fields.Boolean(load_default=False)


class Comment(Schema):
    content = fields.String()
    account = fields.String()
    modified_at = fields.Integer()


class RRSet(Schema):
    name = fields.String()
    type = fields.String()
    ttl = fields.Integer()
    records = fields.List(fields.Nested(Record))
    comments = fields.List(fields.Nested(Comment))


class ZoneSummary(Schema):
    id = fields.String()
    name = fields.String()
    kind = fields.String()
    serial = fields.Integer()
    dnssec = fields.Boolean()
    account = fields.String()
    masters = fields.List(fields.String())


class Zone(ZoneSummary):
    rrsets = fields.List(fields.Nested(RRSet))
    reverse_zones = fields.List(
        fields.String(), metadata={"description": "Reverse zones paired with this zone"}
    )


class ZoneListArgs(Schema):
    q = fields.String(load_default="", metadata={"description": "Substring of the zone name"})
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    per_page = fields.Integer(load_default=50, validate=validate.Range(min=1, max=500))


class ZoneCreate(Schema):
    name = fields.String(required=True, metadata={"example": "example.com"})
    kind = fields.String(load_default="Native", validate=validate.OneOf(ZONE_KINDS))
    nameservers = fields.List(
        fields.String(),
        load_default=None,
        metadata={"description": "Defaults to DEFAULT_NAMESERVERS"},
    )
    masters = fields.List(fields.String(), load_default=None)
    dnssec = fields.Boolean(load_default=False)
    reverse = fields.Boolean(
        load_default=False, metadata={"description": "Also create reverse zones for networks"}
    )
    reverse_networks = fields.List(
        fields.String(), load_default=list, metadata={"example": ["192.0.2.0/24"]}
    )


class ZoneCreated(Messages):
    zone = fields.Nested(ZoneSummary)


class ZoneUpdate(Schema):
    """Only the fields present are changed."""

    kind = fields.String(validate=validate.OneOf(ZONE_KINDS))
    masters = fields.List(fields.String())
    nameservers = fields.List(fields.String())
    ns_ttl = fields.Integer(validate=validate.Range(min=1))
    soa_ttl = fields.Integer(validate=validate.Range(min=1))
    email = fields.String(metadata={"description": "SOA contact, e.g. hostmaster@example.com"})
    mname = fields.String(metadata={"description": "SOA primary name server"})
    refresh = fields.Integer(validate=validate.Range(min=1))
    retry = fields.Integer(validate=validate.Range(min=1))
    expire = fields.Integer(validate=validate.Range(min=1))
    minimum = fields.Integer(validate=validate.Range(min=1))
    reverse_zones = fields.List(fields.String())
    reverse_networks = fields.List(fields.String())


class RRSetChange(Schema):
    name = fields.String(
        required=True, metadata={"description": "Relative to the zone (@ is the apex) or absolute"}
    )
    type = fields.String(required=True, metadata={"example": "A"})
    changetype = fields.String(required=True, validate=validate.OneOf(("REPLACE", "DELETE")))
    ttl = fields.Integer(validate=validate.Range(min=1), load_default=None)
    records = fields.List(fields.String(), load_default=list, metadata={"example": ["192.0.2.10"]})
    disabled = fields.Boolean(load_default=False)
    comment = fields.String(load_default="")
    reverse = fields.Boolean(
        load_default=False,
        metadata={"description": "For A and AAAA: keep matching PTR records in the reverse zone"},
    )


class RRSetPatch(Schema):
    rrsets = fields.List(
        fields.Nested(RRSetChange), required=True, validate=validate.Length(min=1, max=500)
    )


class DnssecKey(Schema):
    id = fields.Integer()
    keytype = fields.String()
    active = fields.Boolean()
    published = fields.Boolean()
    algorithm = fields.String()
    bits = fields.Integer()
    dnskey = fields.String()
    ds = fields.List(fields.String())


class DnssecStatus(Schema):
    zone = fields.String()
    enabled = fields.Boolean()
    keys = fields.List(fields.Nested(DnssecKey))


class ZoneDelete(Schema):
    confirm = fields.String(
        required=True,
        metadata={"description": "The zone's name again, so a wrong id cannot delete a zone"},
    )


# ---------------------------------------------------------------------------
# Forwarding
# ---------------------------------------------------------------------------


class ForwardZone(Schema):
    name = fields.String()
    servers = fields.List(fields.String())
    recursion_desired = fields.Boolean()


class Forwarding(Schema):
    zones = fields.List(fields.Nested(ForwardZone))
    global_forwarders = fields.List(fields.String())
    local_target = fields.String(
        metadata={"description": "Where zones of this server are forwarded to"}
    )


class GlobalForwarders(Schema):
    servers = fields.List(fields.String(), required=True, metadata={"example": ["9.9.9.9"]})


class ForwardZoneWrite(Schema):
    servers = fields.List(
        fields.String(),
        required=True,
        validate=validate.Length(min=1),
        metadata={"example": ["10.0.0.53"]},
    )
    recursion_desired = fields.Boolean(load_default=False)


# ---------------------------------------------------------------------------
# Traffic (dnsdist)
# ---------------------------------------------------------------------------


class Pool(Schema):
    name = fields.String(required=True)
    description = fields.String(load_default="")
    policy = fields.String(load_default="leastOutstanding", validate=validate.OneOf(POLICIES))
    cache_size = fields.Integer(load_default=0, validate=validate.Range(min=0))
    cache_max_ttl = fields.Integer(load_default=86400, validate=validate.Range(min=1))
    cache_min_ttl = fields.Integer(load_default=0, validate=validate.Range(min=0))
    failover_pool = fields.String(load_default="")
    builtin = fields.Boolean(dump_only=True)


class PoolUpdate(Pool):
    name = fields.String(metadata={"description": "Give a new name to rename the pool"})


class Backend(Schema):
    id = fields.Integer(dump_only=True)
    pool = fields.String(required=True)
    address = fields.String(required=True, metadata={"example": "192.0.2.53:53"})
    name = fields.String(load_default="")
    enabled = fields.Boolean(load_default=True)
    weight = fields.Integer(load_default=1, validate=validate.Range(min=1))
    order = fields.Integer(load_default=1, validate=validate.Range(min=1))
    transport = fields.String(load_default="plain", validate=validate.OneOf(TRANSPORTS))
    tls_subject = fields.String(load_default="")
    doh_path = fields.String(load_default="/dns-query")
    tls_verify = fields.Boolean(load_default=True)
    health_mode = fields.String(load_default="auto", validate=validate.OneOf(HEALTH_MODES))
    check_name = fields.String(load_default="")
    check_interval = fields.Integer(load_default=1, validate=validate.Range(min=1))
    max_in_flight = fields.Integer(load_default=0, validate=validate.Range(min=0))
    use_client_subnet = fields.Boolean(load_default=False)


class RuleMatch(Schema):
    type = fields.String(
        required=True, validate=validate.OneOf(sorted(set(QUERY_MATCHES) | set(RESPONSE_MATCHES)))
    )
    value = fields.String(load_default="")


class Rule(Schema):
    id = fields.Integer(dump_only=True)
    direction = fields.String(load_default="query", validate=validate.OneOf(("query", "response")))
    position = fields.Integer(dump_only=True)
    enabled = fields.Boolean(load_default=True)
    description = fields.String(load_default="")
    matches = fields.List(fields.Nested(RuleMatch), required=True)
    action = fields.String(
        required=True,
        validate=validate.OneOf(sorted(set(QUERY_ACTIONS) | set(RESPONSE_ACTIONS))),
    )
    action_value = fields.String(load_default="")


class RuleMove(Schema):
    direction = fields.String(required=True, validate=validate.OneOf(("up", "down")))


class Blocklist(Schema):
    id = fields.Integer(dump_only=True)
    name = fields.String(required=True)
    enabled = fields.Boolean(load_default=True)
    kind = fields.String(load_default="block", validate=validate.OneOf(("block", "allow")))
    source = fields.String(load_default="inline", validate=validate.OneOf(("inline", "url")))
    url = fields.String(load_default="")
    entries = fields.String(load_default="", metadata={"description": "Inline names, one per line"})
    list_format = fields.String(load_default="domains", validate=validate.OneOf(LIST_FORMATS))
    action = fields.String(load_default="nxdomain", validate=validate.OneOf(tuple(BLOCK_ACTIONS)))
    action_value = fields.String(load_default="")
    refresh_hours = fields.Integer(load_default=24, validate=validate.Range(min=1))
    entry_count = fields.Integer(dump_only=True)
    last_fetched_at = fields.DateTime(dump_only=True)
    last_error = fields.String(dump_only=True)


class Protection(Schema):
    dyn_enabled = fields.Boolean(required=True)
    limits = fields.Dict(
        keys=fields.String(validate=validate.OneOf(DYNBLOCK_LIMITS)),
        values=fields.Integer(validate=validate.Range(min=0), allow_none=True),
        load_default=dict,
    )
    dyn_action = fields.String(load_default="drop", validate=validate.OneOf(DYNBLOCK_ACTIONS))
    exclude = fields.List(fields.String(), load_default=list)
    truncate_any_udp = fields.Boolean(load_default=False)
    refuse_unknown_opcodes = fields.Boolean(load_default=False)
    ecs_v4 = fields.Integer(load_default=24, validate=validate.Range(min=0, max=32))
    ecs_v6 = fields.Integer(load_default=56, validate=validate.Range(min=0, max=128))


class Logging(Schema):
    dnstap = fields.String(load_default="", metadata={"description": "host:port, empty for off"})
    protobuf = fields.String(load_default="", metadata={"description": "host:port, empty for off"})
    sample = fields.Integer(load_default=100, validate=validate.Range(min=1, max=100))
    responses = fields.Boolean(load_default=False)
    identity = fields.String(load_default="powerdns")


class LuaRevision(Schema):
    id = fields.Integer()
    author = fields.String()
    note = fields.String()
    created_at = fields.DateTime()


class Lua(Schema):
    content = fields.String(required=True)
    note = fields.String(load_default="")


class LuaCurrent(Schema):
    content = fields.String()
    revisions = fields.List(fields.Nested(LuaRevision))


class Dynblock(Schema):
    network = fields.String(required=True, metadata={"example": "198.51.100.0/24"})
    seconds = fields.Integer(load_default=3600, validate=validate.Range(min=1, max=7 * 86400))


class TrafficStats(Schema):
    error = fields.String()
    stats = fields.Dict()
    cache_rate = fields.Float(allow_none=True)
    servers = fields.List(fields.Dict())
    frontends = fields.List(fields.Dict())
    dynblocks = fields.Dict()


# ---------------------------------------------------------------------------
# Users, audit, tokens
# ---------------------------------------------------------------------------


class User(Schema):
    id = fields.Integer(dump_only=True)
    username = fields.String(required=True)
    email = fields.String(load_default="")
    display_name = fields.String(load_default="")
    role = fields.String(load_default="user", validate=validate.OneOf(ROLES))
    auth_source = fields.String(dump_only=True)
    is_active = fields.Boolean(load_default=True)
    role_locked = fields.Boolean(dump_only=True)
    granted_zones = fields.List(fields.String(), dump_only=True)
    created_at = fields.DateTime(dump_only=True)
    last_login_at = fields.DateTime(dump_only=True)


class UserCreate(User):
    password = fields.String(required=True, load_only=True)


class UserUpdate(Schema):
    role = fields.String(validate=validate.OneOf(ROLES))
    is_active = fields.Boolean(required=True)
    role_from_directory = fields.Boolean(
        load_default=False,
        metadata={"description": "Directory users: let the next sign-in set the role again"},
    )
    display_name = fields.String(load_default="")
    email = fields.String(load_default="")
    new_password = fields.String(load_default="", load_only=True)


class ZoneGrants(Schema):
    zones = fields.List(fields.String(), required=True)


class AuditEntry(Schema):
    id = fields.Integer()
    created_at = fields.DateTime()
    actor_name = fields.String()
    action = fields.String()
    target = fields.String()
    detail = fields.String()
    remote_addr = fields.String()
    success = fields.Boolean()


class AuditArgs(Schema):
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    per_page = fields.Integer(load_default=50, validate=validate.Range(min=1, max=500))
    action = fields.String(
        load_default="", metadata={"description": "Exact action, e.g. zone.create"}
    )
    actor = fields.String(load_default="", metadata={"description": "Username"})


class Token(Schema):
    id = fields.Integer()
    name = fields.String()
    prefix = fields.String(metadata={"description": "The first characters, to tell tokens apart"})
    scope = fields.String()
    owner = fields.String(attribute="user.username")
    created_at = fields.DateTime()
    expires_at = fields.DateTime(allow_none=True)
    last_used_at = fields.DateTime(allow_none=True)
    last_used_ip = fields.String()
    revoked_at = fields.DateTime(allow_none=True)
    active = fields.Boolean()


class TokenCreate(Schema):
    name = fields.String(required=True)
    scope = fields.String(load_default="read", validate=validate.OneOf(("read", "write")))
    days = fields.Integer(
        load_default=None,
        validate=validate.Range(min=0),
        metadata={"description": "Lifetime; empty or 0 means the longest allowed"},
    )


class TokenCreated(Token):
    token = fields.String(metadata={"description": "The token. It is shown only this once."})


class TokenListArgs(Schema):
    all = fields.Boolean(
        load_default=False, metadata={"description": "Administrators: everyone's tokens"}
    )
