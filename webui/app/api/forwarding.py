"""The recursor's forward zones (operator).

Answers 503 when the recursor is not configured.
"""

from __future__ import annotations

from flask.views import MethodView

from ..pdns import canonical
from ..services import forwarding as forwarding_service
from ..services.errors import UpstreamError
from . import schemas
from ._common import Blueprint, api_user, messages, pdns, recursor, via

bp = Blueprint(
    "Forwarding",
    __name__,
    url_prefix="/api/v1/forwarding",
    description="Where the recursor sends queries for other domains.",
)

NAME_PARAM = {
    "in": "path",
    "name": "name",
    "required": True,
    "schema": {"type": "string"},
    "description": "The domain, e.g. corp.example",
}


def _zone(zone) -> dict:
    return {
        "name": zone.name,
        "servers": list(zone.servers),
        "recursion_desired": zone.recursion_desired,
    }


@bp.route("", methods=["GET"])
@bp.response(200, schemas.Forwarding)
def overview():
    """Every forward zone and the global forwarders

    Brings the rules for this server's own zones up to date on the way.
    """
    page = forwarding_service.overview(api_user(), recursor(), pdns())
    if not page.reachable:
        raise UpstreamError(page.error or "The recursor did not answer.")
    return {
        "zones": [_zone(zone) for zone in page.zones],
        "global_forwarders": list(page.global_forwarders.servers) if page.global_forwarders else [],
        "local_target": page.local_target,
    }


@bp.route("/global", methods=["PUT"])
@bp.arguments(schemas.GlobalForwarders)
@bp.response(200, schemas.Messages)
def global_forwarders(body):
    """Set the global forwarders; an empty list clears them"""
    result = forwarding_service.save_global_forwarders(
        api_user(), recursor(), ", ".join(body["servers"]), via=via()
    )
    return {"messages": messages(result)}


@bp.route("/zones/<name>", parameters=[NAME_PARAM])
class ForwardZone(MethodView):
    @bp.response(200, schemas.ForwardZone)
    def get(self, name):
        """One forward zone"""
        return _zone(forwarding_service.get_forward_zone(api_user(), recursor(), canonical(name)))

    @bp.arguments(schemas.ForwardZoneWrite)
    @bp.response(200, schemas.Messages)
    def put(self, body, name):
        """Create or replace a forward zone"""
        result = forwarding_service.save_forward_zone(
            api_user(),
            recursor(),
            name=name,
            servers=", ".join(body["servers"]),
            recursion_desired=body["recursion_desired"],
            via=via(),
        )
        return {"messages": messages(result)}

    @bp.response(200, schemas.Messages)
    def delete(self, name):
        """Delete a forward zone"""
        result = forwarding_service.delete_forward_zone(
            api_user(), recursor(), canonical(name), via=via()
        )
        return {"messages": messages(result)}


@bp.route("/sync", methods=["POST"])
@bp.response(200, schemas.Messages)
def sync():
    """Re-create the forwarding rules for this server's own zones"""
    return {
        "messages": messages(forwarding_service.resync(api_user(), recursor(), pdns(), via=via()))
    }
