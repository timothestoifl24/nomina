"""dnsdist, the front door: pools, backends, rules, blocklists, protection.

Reading needs an operator; changing needs an administrator. Every change is
validated, rendered into dnsdist's managed configuration and applied live;
if dnsdist refuses it, nothing is saved and the answer is 422.
"""

from __future__ import annotations

from flask.views import MethodView

from ..services import traffic as traffic_service
from ..services.errors import NotFound
from . import schemas
from ._common import Blueprint, api_user, messages, via

bp = Blueprint(
    "Traffic",
    __name__,
    url_prefix="/api/v1/traffic",
    description="dnsdist: load balancing, failover, filtering and rate limiting.",
)


def _id_param(name: str, what: str) -> dict:
    return {
        "in": "path",
        "name": name,
        "required": True,
        "schema": {"type": "integer"},
        "description": what,
    }


# ---------------------------------------------------------------------------
# Live state
# ---------------------------------------------------------------------------


@bp.route("/stats", methods=["GET"])
@bp.response(200, schemas.TrafficStats)
def stats():
    """Counters, servers, frontends and dynamic blocks, live from dnsdist"""
    page = traffic_service.overview(api_user())
    return {
        "error": page.error,
        "stats": page.stats,
        "cache_rate": page.cache_rate,
        "servers": page.servers,
        "frontends": page.frontends,
        "dynblocks": page.dynblocks,
    }


@bp.route("/dynblocks")
class Dynblocks(MethodView):
    @bp.arguments(schemas.Dynblock)
    @bp.response(200, schemas.Messages)
    def post(self, body):
        """Drop everything from a network for a while (admin)"""
        return {
            "messages": messages(
                traffic_service.add_dynblock(
                    api_user(), body["network"], body["seconds"], via=via()
                )
            )
        }

    @bp.response(200, schemas.Messages)
    def delete(self):
        """Clear every dynamic block (admin)"""
        return {"messages": messages(traffic_service.clear_dynblocks(api_user(), via=via()))}


# ---------------------------------------------------------------------------
# Pools and backends
# ---------------------------------------------------------------------------


@bp.route("/pools")
class Pools(MethodView):
    @bp.response(200, schemas.Pool(many=True))
    def get(self):
        """Every pool, the built-in recursor and auth pools first"""
        return traffic_service.pools(api_user()).pools

    @bp.arguments(schemas.Pool)
    @bp.response(201, schemas.Messages)
    def post(self, body):
        """Create a pool (admin)"""
        result = traffic_service.save_pool(api_user(), **body, via=via())
        return {"messages": messages(result)}, 201


@bp.route(
    "/pools/<name>",
    parameters=[{"in": "path", "name": "name", "required": True, "schema": {"type": "string"}}],
)
class Pool(MethodView):
    @bp.response(200, schemas.Pool)
    def get(self, name):
        """One pool"""
        for pool in traffic_service.pools(api_user()).pools:
            if pool.name == name:
                return pool
        raise NotFound(f"There is no pool called {name}.")

    @bp.arguments(schemas.PoolUpdate)
    @bp.response(200, schemas.Messages)
    def put(self, body, name):
        """Change a pool; send another name to rename it (admin)"""
        body = {"name": name, **body}
        result = traffic_service.save_pool(api_user(), original=name, **body, via=via())
        return {"messages": messages(result)}

    @bp.response(200, schemas.Messages)
    def delete(self, name):
        """Delete a pool and its backends (admin)"""
        return {"messages": messages(traffic_service.delete_pool(api_user(), name, via=via()))}


def _backend(backend_id: int):
    for backend in traffic_service.pools(api_user()).backends:
        if backend.id == backend_id:
            return backend
    raise NotFound("There is no such backend.")


@bp.route("/backends")
class Backends(MethodView):
    @bp.response(200, schemas.Backend(many=True))
    def get(self):
        """Every extra server, by pool"""
        return traffic_service.pools(api_user()).backends

    @bp.arguments(schemas.Backend)
    @bp.response(201, schemas.Messages)
    def post(self, body):
        """Add a server to a pool (admin)"""
        result = traffic_service.save_backend(api_user(), **body, via=via())
        return {"messages": messages(result)}, 201


@bp.route("/backends/<int:backend_id>", parameters=[_id_param("backend_id", "The backend's id")])
class BackendResource(MethodView):
    @bp.response(200, schemas.Backend)
    def get(self, backend_id):
        """One backend"""
        return _backend(backend_id)

    @bp.arguments(schemas.Backend)
    @bp.response(200, schemas.Messages)
    def put(self, body, backend_id):
        """Replace a backend's settings (admin)"""
        result = traffic_service.save_backend(api_user(), backend_id=backend_id, **body, via=via())
        return {"messages": messages(result)}

    @bp.response(200, schemas.Messages)
    def delete(self, backend_id):
        """Remove a backend (admin)"""
        result = traffic_service.backend_op(api_user(), backend_id, "delete", via=via())
        return {"messages": messages(result)}


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def _rules() -> list:
    page = traffic_service.rules(api_user())
    return [*page.query_rules, *page.response_rules]


@bp.route("/rules")
class Rules(MethodView):
    @bp.response(200, schemas.Rule(many=True))
    def get(self):
        """Query rules, then response rules, each in the order dnsdist runs them"""
        return _rules()

    @bp.arguments(schemas.Rule)
    @bp.response(201, schemas.Messages)
    def post(self, body):
        """Add a rule at the end of its list (admin)"""
        result = traffic_service.save_rule(api_user(), **body, via=via())
        return {"messages": messages(result)}, 201


@bp.route("/rules/<int:rule_id>", parameters=[_id_param("rule_id", "The rule's id")])
class RuleResource(MethodView):
    @bp.response(200, schemas.Rule)
    def get(self, rule_id):
        """One rule"""
        for rule in _rules():
            if rule.id == rule_id:
                return rule
        raise NotFound("There is no such rule.")

    @bp.arguments(schemas.Rule)
    @bp.response(200, schemas.Messages)
    def put(self, body, rule_id):
        """Replace a rule (admin)"""
        result = traffic_service.save_rule(api_user(), rule_id=rule_id, **body, via=via())
        return {"messages": messages(result)}

    @bp.response(200, schemas.Messages)
    def delete(self, rule_id):
        """Delete a rule (admin)"""
        return {
            "messages": messages(traffic_service.rule_op(api_user(), rule_id, "delete", via=via()))
        }


@bp.route("/rules/<int:rule_id>/move", methods=["POST"])
@bp.doc(parameters=[_id_param("rule_id", "The rule's id")])
@bp.arguments(schemas.RuleMove)
@bp.response(200, schemas.Messages)
def move_rule(body, rule_id):
    """Move a rule one place up or down in its list (admin)"""
    result = traffic_service.rule_op(api_user(), rule_id, body["direction"], via=via())
    return {"messages": messages(result)}


# ---------------------------------------------------------------------------
# Blocklists
# ---------------------------------------------------------------------------


@bp.route("/blocklists")
class Blocklists(MethodView):
    @bp.response(200, schemas.Blocklist(many=True))
    def get(self):
        """Block and allow lists"""
        return traffic_service.blocklists(api_user()).items

    @bp.arguments(schemas.Blocklist)
    @bp.response(201, schemas.Messages)
    def post(self, body):
        """Create a list and load it (admin)"""
        result = traffic_service.save_blocklist(api_user(), **body, via=via())
        return {"messages": messages(result)}, 201


@bp.route("/blocklists/<int:item_id>", parameters=[_id_param("item_id", "The list's id")])
class BlocklistResource(MethodView):
    @bp.response(200, schemas.Blocklist)
    def get(self, item_id):
        """One list"""
        for item in traffic_service.blocklists(api_user()).items:
            if item.id == item_id:
                return item
        raise NotFound("There is no such list.")

    @bp.arguments(schemas.Blocklist)
    @bp.response(200, schemas.Messages)
    def put(self, body, item_id):
        """Replace a list and reload it (admin)"""
        result = traffic_service.save_blocklist(api_user(), item_id=item_id, **body, via=via())
        return {"messages": messages(result)}

    @bp.response(200, schemas.Messages)
    def delete(self, item_id):
        """Delete a list (admin)"""
        result = traffic_service.blocklist_op(api_user(), item_id, "delete", via=via())
        return {"messages": messages(result)}


@bp.route("/blocklists/<int:item_id>/refresh", methods=["POST"])
@bp.doc(parameters=[_id_param("item_id", "The list's id")])
@bp.response(200, schemas.Messages)
def refresh_blocklist(item_id):
    """Fetch or recompile a list now (admin)"""
    result = traffic_service.blocklist_op(api_user(), item_id, "refresh", via=via())
    return {"messages": messages(result)}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@bp.route("/protection")
class Protection(MethodView):
    @bp.response(200, schemas.Protection)
    def get(self):
        """Rate limiting, hardening and EDNS Client Subnet settings"""
        current = traffic_service.settings(api_user())
        dyn = current["dynblocks"]
        return {
            "dyn_enabled": dyn["enabled"],
            "limits": {key: dyn.get(key, 0) for key in traffic_service.DYNBLOCK_LIMITS},
            "dyn_action": dyn["action"],
            "exclude": dyn["exclude"],
            "truncate_any_udp": current["hardening"]["truncate_any_udp"],
            "refuse_unknown_opcodes": current["hardening"]["refuse_unknown_opcodes"],
            "ecs_v4": current["ecs"]["v4"],
            "ecs_v6": current["ecs"]["v6"],
        }

    @bp.arguments(schemas.Protection)
    @bp.response(200, schemas.Messages)
    def put(self, body):
        """Replace the protection settings (admin)"""
        body = {**body, "exclude": "\n".join(body["exclude"])}
        return {
            "messages": messages(traffic_service.save_protection(api_user(), **body, via=via()))
        }


@bp.route("/logging")
class Logging(MethodView):
    @bp.response(200, schemas.Logging)
    def get(self):
        """Where dnstap and protobuf query logs go"""
        return traffic_service.settings(api_user())["logging"]

    @bp.arguments(schemas.Logging)
    @bp.response(200, schemas.Messages)
    def put(self, body):
        """Replace the logging settings (admin)"""
        return {"messages": messages(traffic_service.save_logging(api_user(), **body, via=via()))}


@bp.route("/lua")
class Lua(MethodView):
    @bp.response(200, schemas.LuaCurrent)
    def get(self):
        """The custom Lua in effect and its latest revisions"""
        page = traffic_service.advanced(api_user())
        return {"content": page.current, "revisions": page.revisions}

    @bp.arguments(schemas.Lua)
    @bp.response(200, schemas.Messages)
    def put(self, body):
        """Save and apply a new revision of the custom Lua (admin)"""
        result = traffic_service.save_lua(api_user(), body["content"], body["note"], via=via())
        return {"messages": messages(result)}


@bp.route("/lua/revisions/<int:revision_id>/restore", methods=["POST"])
@bp.doc(parameters=[_id_param("revision_id", "The revision to bring back")])
@bp.response(200, schemas.Messages)
def restore_lua(revision_id):
    """Make an old revision current again (admin)"""
    return {"messages": messages(traffic_service.restore_lua(api_user(), revision_id, via=via()))}


@bp.route("/acme/renew", methods=["POST"])
@bp.response(200, schemas.Messages)
def acme_renew():
    """Ask for the ACME certificate to be renewed now (admin)"""
    return {"messages": messages(traffic_service.request_acme_renewal(api_user(), via=via()))}
