"""Zones, their records, and DNSSEC.

A zone is addressed by its name, with or without the trailing dot:
``/api/v1/zones/example.com``. Users see the zones they were granted;
operators and administrators see all of them.
"""

from __future__ import annotations

from flask import Response, request
from flask.views import MethodView

from .. import reverse
from ..pdns import canonical
from ..services import dnssec as dnssec_service
from ..services import records as record_service
from ..services import zones as zone_service
from ..services._common import Outcome
from ..services.errors import ServiceError, ValidationError
from . import schemas
from ._common import (
    PAGE_HEADERS,
    Blueprint,
    api_user,
    etag_for,
    messages,
    paged,
    pdns,
    problem,
    recursor_factory,
    via,
)

bp = Blueprint(
    "Zones",
    __name__,
    url_prefix="/api/v1/zones",
    description="Authoritative zones, their record sets and DNSSEC.",
)

ZONE_PARAM = {
    "in": "path",
    "name": "zone",
    "required": True,
    "schema": {"type": "string"},
    "description": "Zone name, e.g. example.com (the trailing dot is optional)",
}
IF_MATCH = {
    "in": "header",
    "name": "If-Match",
    "required": False,
    "schema": {"type": "string"},
    "description": "The zone's ETag from GET; the change is refused with 412 if it moved on",
}


def _zone_id(zone: str) -> str:
    return canonical(zone)


def _summary(zone: dict) -> dict:
    return {key: zone.get(key) for key in schemas.ZoneSummary().fields}


def _zone_etag(zone: dict) -> str:
    return etag_for({"serial": zone.get("serial"), "rrsets": zone.get("rrsets")})


def _check_if_match(zone_id: str) -> Response | None:
    """412 when If-Match names a version of the zone that is not current."""
    wanted = request.headers.get("If-Match")
    if not wanted or wanted.strip() == "*":
        return None
    current = _zone_etag(zone_service.load_zone(api_user(), pdns(), zone_id))
    if current not in [tag.strip() for tag in wanted.split(",")]:
        return problem(
            412,
            "Precondition Failed",
            "The zone changed since you read it. Fetch it again and retry.",
            headers={"ETag": current},
        )
    return None


@bp.route("")
class Zones(MethodView):
    @bp.arguments(schemas.ZoneListArgs, location="query")
    @bp.response(200, schemas.ZoneSummary(many=True), headers=PAGE_HEADERS)
    def get(self, args):
        """List the zones you can see"""
        zones = zone_service.list_zones(api_user(), pdns(), args["q"])
        return paged([_summary(zone) for zone in zones], args)

    @bp.arguments(schemas.ZoneCreate)
    @bp.response(201, schemas.ZoneCreated)
    def post(self, body):
        """Create a zone (operator)"""
        result = zone_service.create_zone(
            api_user(),
            pdns(),
            name=body["name"],
            kind=body["kind"],
            nameservers=body["nameservers"],
            masters=body["masters"],
            dnssec=body["dnssec"],
            with_reverse=body["reverse"],
            reverse_networks="\n".join(body["reverse_networks"]),
            via=via(),
            recursor_factory=recursor_factory,
        )
        location = f"/api/v1/zones/{(result.zone.get('name') or body['name']).rstrip('.')}"
        return (
            {"zone": _summary(result.zone), "messages": messages(result)},
            201,
            {"Location": location},
        )


@bp.route("/<zone>", parameters=[ZONE_PARAM])
class ZoneResource(MethodView):
    @bp.response(200, schemas.Zone, headers={"ETag": {"schema": {"type": "string"}}})
    def get(self, zone):
        """One zone with all its record sets"""
        data = zone_service.load_zone(api_user(), pdns(), _zone_id(zone))
        body = dict(data)
        body["reverse_zones"] = reverse.linked_reverse_zones(_zone_id(zone))
        return body, 200, {"ETag": _zone_etag(data)}

    @bp.arguments(schemas.ZoneUpdate)
    @bp.response(200, schemas.Messages)
    @bp.doc(parameters=[IF_MATCH])
    def patch(self, body, zone):
        """Change a zone's settings: kind, masters, nameservers, SOA, reverse zones

        Only the fields you send change; the rest keep their current values.
        """
        user, client, zone_id = api_user(), pdns(), _zone_id(zone)
        refused = _check_if_match(zone_id)
        if refused is not None:
            return refused
        data = zone_service.load_zone(user, client, zone_id)
        current = zone_service.settings_form(data, data.get("name", zone_id))
        merged = {
            "kind": current["kind"],
            "masters": [line for line in current["masters"].splitlines() if line],
            "nameservers": [line for line in current["nameservers"].splitlines() if line],
            "ns_ttl": current.get("ns_ttl"),
            "soa_ttl": current.get("soa_ttl"),
            "email": current.get("email", ""),
            "mname": current.get("mname", ""),
            "refresh": current.get("refresh"),
            "retry": current.get("retry"),
            "expire": current.get("expire"),
            "minimum": current.get("minimum"),
            "reverse_zones": reverse.linked_reverse_zones(zone_id),
            "reverse_networks": [],
        }
        merged.update(body)
        merged["reverse_networks"] = "\n".join(merged["reverse_networks"])
        result = zone_service.save_zone_settings(
            user, client, data, zone_id, **merged, via=via(), recursor_factory=recursor_factory
        )
        return {"messages": messages(result)}

    @bp.arguments(schemas.ZoneDelete, location="query")
    @bp.response(200, schemas.Messages)
    def delete(self, args, zone):
        """Delete a zone and every record in it (operator)

        Pass the zone's name again as ``confirm``.
        """
        result = zone_service.delete_zone(
            api_user(),
            pdns(),
            _zone_id(zone),
            confirmation=args["confirm"],
            via=via(),
            recursor_factory=recursor_factory,
        )
        return {"messages": messages(result)}


@bp.route("/<zone>/notify", methods=["POST"])
@bp.doc(parameters=[ZONE_PARAM])
@bp.response(200, schemas.Messages)
def notify(zone):
    """Send NOTIFY to the zone's secondaries"""
    return {
        "messages": messages(
            zone_service.notify_zone(api_user(), pdns(), _zone_id(zone), via=via())
        )
    }


@bp.route("/<zone>/retrieve", methods=["POST"])
@bp.doc(parameters=[ZONE_PARAM])
@bp.response(200, schemas.Messages)
def retrieve(zone):
    """Transfer a slave zone from its master now"""
    return {
        "messages": messages(
            zone_service.retrieve_zone(api_user(), pdns(), _zone_id(zone), via=via())
        )
    }


@bp.route("/<zone>/export", methods=["GET"])
@bp.doc(
    parameters=[ZONE_PARAM],
    responses={"200": {"description": "The zone file", "content": {"text/plain": {}}}},
)
def export(zone):
    """The zone in BIND zone-file format"""
    result = zone_service.export_zone(api_user(), pdns(), _zone_id(zone))
    return Response(
        result.content,
        mimetype="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{result.filename}"'},
    )


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@bp.route("/<zone>/records", parameters=[ZONE_PARAM])
class Records(MethodView):
    @bp.response(200, schemas.RRSet(many=True))
    def get(self, zone):
        """The zone's record sets, in zone-file order

        DNSSEC records PowerDNS maintains itself are left out.
        """
        detail = zone_service.zone_detail(api_user(), pdns(), _zone_id(zone))
        return detail.rrsets

    @bp.arguments(schemas.RRSetPatch)
    @bp.response(200, schemas.Messages)
    @bp.doc(parameters=[IF_MATCH])
    def patch(self, body, zone):
        """Replace or delete record sets

        Each change is applied in order, with the same checks as the record
        editor. A change that fails stops the request; the ones before it
        stay applied, and the error says which one failed. Send ``If-Match``
        with the zone's ETag to make sure nobody changed the zone in between.
        """
        user, client, zone_id = api_user(), pdns(), _zone_id(zone)
        refused = _check_if_match(zone_id)
        if refused is not None:
            return refused
        result = Outcome()
        for index, change in enumerate(body["rrsets"]):
            try:
                if change["changetype"] == "DELETE":
                    outcome = record_service.delete_record(
                        user, client, zone_id, rtype=change["type"], name=change["name"], via=via()
                    )
                else:
                    outcome = record_service.save_record(
                        user,
                        client,
                        zone_id,
                        rtype=change["type"],
                        name=change["name"],
                        contents=change["records"],
                        ttl=change["ttl"],
                        disabled=change["disabled"],
                        comment=change["comment"],
                        sync_ptr=change["reverse"],
                        via=via(),
                    )
            except ServiceError as exc:
                if len(body["rrsets"]) > 1:
                    where = f"rrsets[{index}] ({change['name']} {change['type']})"
                    if isinstance(exc, ValidationError):
                        exc._messages = [f"{where}: {text}" for text in exc.messages]
                    exc.message = f"{where}: {exc.message}"
                    exc.args = (exc.message,)
                raise
            result.extend(outcome.notices)
        return {"messages": messages(result)}


# ---------------------------------------------------------------------------
# DNSSEC
# ---------------------------------------------------------------------------


def _dnssec_body(state) -> dict:
    return {"zone": state.zone_name, "enabled": state.enabled, "keys": state.keys}


@bp.route("/<zone>/dnssec", parameters=[ZONE_PARAM])
class Dnssec(MethodView):
    @bp.response(200, schemas.DnssecStatus)
    def get(self, zone):
        """Whether the zone is signed, its keys and their DS records (operator)"""
        return _dnssec_body(dnssec_service.dnssec_state(api_user(), pdns(), _zone_id(zone)))

    @bp.response(200, schemas.DnssecStatus)
    def post(self, zone):
        """Sign the zone, creating a key if it has none (operator)"""
        user, client, zone_id = api_user(), pdns(), _zone_id(zone)
        dnssec_service.set_dnssec(user, client, zone_id, "enable", via=via())
        return _dnssec_body(dnssec_service.dnssec_state(user, client, zone_id))

    @bp.response(200, schemas.DnssecStatus)
    def delete(self, zone):
        """Stop signing the zone (operator)"""
        user, client, zone_id = api_user(), pdns(), _zone_id(zone)
        dnssec_service.set_dnssec(user, client, zone_id, "disable", via=via())
        return _dnssec_body(dnssec_service.dnssec_state(user, client, zone_id))
