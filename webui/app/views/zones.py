"""Zone and record management pages.

The rules live in :mod:`app.services.zones`, :mod:`app.services.records` and
:mod:`app.services.dnssec`; these views read the form, call the service and
turn its result into flashes, a redirect or a page.
"""

from __future__ import annotations

from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import reverse, runtime_settings
from ..pdns import canonical, client_from_config
from ..recursor import client_from_config as recursor_client_from_config
from ..security import current_user, login_required, operator_required
from ..services import dnssec as dnssec_service
from ..services import records as record_service
from ..services import zones as zone_service
from ..services._common import lines
from ..services.errors import ServiceError, ValidationError
from ._common import abort_on_access, flash_error, flash_notices

bp = Blueprint("zones", __name__, url_prefix="/zones")


def _client():
    return client_from_config(current_app.config)


def _recursor_factory(config):
    # Looked up at call time, so the name can be replaced (tests do).
    return recursor_client_from_config(config)


@bp.route("/")
@login_required
def index():
    user = current_user()
    assert user is not None

    query = (request.args.get("q") or "").strip().lower()
    try:
        zones = zone_service.list_zones(user, _client(), query)
    except ServiceError as exc:
        flash(str(exc), "danger")
        zones = []
    return render_template("zones/index.html", zones=zones, query=query)


@bp.route("/new", methods=["GET", "POST"])
@operator_required
def create():
    defaults = runtime_settings.default_nameservers()

    if request.method == "POST":
        form = request.form
        try:
            result = zone_service.create_zone(
                current_user(),
                _client(),
                name=form.get("name") or "",
                kind=(form.get("kind") or "Native").strip().title(),
                nameservers=lines(form.get("nameservers")),
                masters=lines(form.get("masters")),
                dnssec=form.get("dnssec") == "on",
                with_reverse=form.get("create_reverse") == "on",
                reverse_networks=form.get("reverse_networks") or "",
                recursor_factory=_recursor_factory,
            )
        except ServiceError as exc:
            abort_on_access(exc)
            flash_error(exc)
            return (
                render_template("zones/new.html", default_nameservers=defaults, form=form),
                400,
            )
        flash_notices(result)
        return redirect(url_for("zones.detail", zone_id=result.zone_id))

    return render_template("zones/new.html", default_nameservers=defaults, form={})


@bp.route("/<path:zone_id>")
@login_required
def detail(zone_id: str):
    try:
        page = zone_service.zone_detail(current_user(), _client(), zone_id)
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("zones.index"))

    return render_template(
        "zones/detail.html",
        zone=page.zone,
        zone_name=page.zone_name,
        rrsets=page.rrsets,
        managed_rrsets=page.managed_rrsets,
        default_ttl=current_app.config["DEFAULT_TTL"],
        linked_forward=page.linked_forward,
        linked_ptrs=page.linked_ptrs,
        address_types=sorted(reverse.ADDRESS_TYPES),
        reverse_zones=page.reverse_zones,
        reverse_sources=page.reverse_sources,
    )


@bp.route("/<path:zone_id>/settings", methods=["GET", "POST"])
@login_required
def settings(zone_id: str):
    """The zone's own configuration, as opposed to the records in it."""
    user = current_user()
    client = _client()
    try:
        zone = zone_service.load_zone(user, client, zone_id)
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("zones.index"))

    if request.method == "POST":
        return _save_settings(client, user, zone, zone_id)

    page = zone_service.zone_settings(user, client, zone, zone_id)
    return render_template(
        "zones/settings.html",
        zone=page.zone,
        zone_name=page.zone_name,
        is_slave=page.is_slave,
        form=page.form,
        reverse_zones=page.reverse_zones,
        linked_reverse=page.linked_reverse,
        linked_forward=page.linked_forward,
        is_reverse=page.is_reverse,
        default_ttl=current_app.config["DEFAULT_TTL"],
    )


def _save_settings(client, user, zone: dict, zone_id: str):
    form = request.form
    try:
        result = zone_service.save_zone_settings(
            user,
            client,
            zone,
            zone_id,
            kind=form.get("kind"),
            masters=lines(form.get("masters")),
            nameservers=lines(form.get("nameservers")),
            ns_ttl=form.get("ns_ttl"),
            soa_ttl=form.get("soa_ttl"),
            email=form.get("email") or "",
            mname=form.get("mname") or "",
            refresh=form.get("refresh"),
            retry=form.get("retry"),
            expire=form.get("expire"),
            minimum=form.get("minimum"),
            reverse_zones=form.getlist("reverse_zones"),
            reverse_networks=form.get("reverse_networks") or "",
            recursor_factory=_recursor_factory,
        )
    except ValidationError as exc:
        flash_error(exc)
        return (
            render_template(
                "zones/settings.html",
                zone=zone,
                zone_name=zone.get("name", canonical(zone_id)),
                is_slave=zone_service.is_slave(zone),
                form=form,
                default_ttl=current_app.config["DEFAULT_TTL"],
                **exc.context,
            ),
            400,
        )
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("zones.settings", zone_id=zone_id))

    flash_notices(result)
    return redirect(url_for("zones.settings", zone_id=zone_id))


@bp.route("/<path:zone_id>/records", methods=["POST"])
@login_required
def save_record(zone_id: str):
    """Create or replace one record set."""
    form = request.form
    try:
        result = record_service.save_record(
            current_user(),
            _client(),
            zone_id,
            rtype=form.get("type") or "",
            name=form.get("name") or "@",
            contents=[
                line.strip() for line in (form.get("content") or "").splitlines() if line.strip()
            ],
            ttl=form.get("ttl"),
            disabled=form.get("disabled") == "on",
            comment=form.get("comment") or "",
            # Unticking it on a record that has a PTR is how the link is
            # broken, so the value matters even when it is off.
            sync_ptr=form.get("sync_ptr") == "on",
            original_name=form.get("original_name") or "",
            original_type=form.get("original_type") or "",
        )
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
    else:
        flash_notices(result)
    return redirect(url_for("zones.detail", zone_id=zone_id))


@bp.route("/<path:zone_id>/records/delete", methods=["POST"])
@login_required
def delete_record(zone_id: str):
    try:
        result = record_service.delete_record(
            current_user(),
            _client(),
            zone_id,
            rtype=request.form.get("type") or "",
            name=request.form.get("name") or "",
        )
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
    else:
        flash_notices(result)
    return redirect(url_for("zones.detail", zone_id=zone_id))


@bp.route("/<path:zone_id>/delete", methods=["POST"])
@operator_required
def delete(zone_id: str):
    try:
        result = zone_service.delete_zone(
            current_user(),
            _client(),
            zone_id,
            confirmation=request.form.get("confirm") or "",
            recursor_factory=_recursor_factory,
        )
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("zones.detail", zone_id=zone_id))
    flash_notices(result)
    return redirect(url_for("zones.index"))


@bp.route("/<path:zone_id>/notify", methods=["POST"])
@operator_required
def notify(zone_id: str):
    try:
        flash_notices(zone_service.notify_zone(current_user(), _client(), zone_id))
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
    return redirect(url_for("zones.detail", zone_id=zone_id))


@bp.route("/<path:zone_id>/retrieve", methods=["POST"])
@operator_required
def retrieve(zone_id: str):
    try:
        flash_notices(zone_service.retrieve_zone(current_user(), _client(), zone_id))
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
    return redirect(url_for("zones.detail", zone_id=zone_id))


@bp.route("/<path:zone_id>/export")
@login_required
def export(zone_id: str):
    try:
        exported = zone_service.export_zone(current_user(), _client(), zone_id)
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("zones.detail", zone_id=zone_id))

    return Response(
        exported.content,
        mimetype="text/dns",
        headers={"Content-Disposition": f'attachment; filename="{exported.filename}"'},
    )


@bp.route("/<path:zone_id>/dnssec", methods=["GET", "POST"])
@operator_required
def dnssec(zone_id: str):
    user = current_user()
    client = _client()

    if request.method == "POST":
        try:
            flash_notices(
                dnssec_service.set_dnssec(user, client, zone_id, request.form.get("action") or "")
            )
        except ServiceError as exc:
            abort_on_access(exc)
            flash_error(exc)
        return redirect(url_for("zones.dnssec", zone_id=zone_id))

    try:
        state = dnssec_service.dnssec_state(user, client, zone_id)
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("zones.index"))

    return render_template(
        "zones/dnssec.html", zone=state.zone, zone_name=state.zone_name, keys=state.keys
    )
