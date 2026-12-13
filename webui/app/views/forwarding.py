"""Forward zones and global forwarders.

The rules live in :mod:`app.services.forwarding`; these views read the form,
call the service and turn its result into flashes, a redirect or a page.

Operator or admin only: a forward zone redirects a whole namespace, which is a
stronger power than editing records inside one zone.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps

from flask import (
    Blueprint,
    current_app,
    redirect,
    render_template,
    request,
    url_for,
)

from ..pdns import client_from_config as pdns_client_from_config
from ..recursor import client_from_config, is_configured
from ..security import current_user, operator_required
from ..services import forwarding as service
from ..services.errors import ServiceError, ValidationError
from ._common import abort_on_access, flash_error, flash_notices

bp = Blueprint("forwarding", __name__, url_prefix="/forwarding")


def recursor_required(view: Callable) -> Callable:
    """Operator access, and a recursor to talk to.

    Deliberately not a blueprint-wide ``before_request``: that runs before the
    view's own decorators, so the "no recursor configured" page would have been
    served to anyone who asked, signed in or not. Wrapping the view keeps
    authentication first and the explanation second.
    """

    @wraps(view)
    @operator_required
    def wrapper(*args, **kwargs):
        if not is_configured(current_app.config):
            return render_template("forwarding/unconfigured.html")
        return view(*args, **kwargs)

    return wrapper


def _clients():
    config = current_app.config
    return client_from_config(config), pdns_client_from_config(config)


@bp.route("/")
@recursor_required
def index():
    recursor, pdns = _clients()
    page = service.overview(current_user(), recursor, pdns)
    flash_notices(page.notices)
    return render_template(
        "forwarding/index.html",
        zones=page.zones,
        global_forwarders=page.global_forwarders,
        reachable=page.reachable,
        error=page.error,
        synced=page.synced,
        local_target=page.local_target,
        recursor_url=current_app.config["RECURSOR_API_URL"],
    )


@bp.route("/new", methods=["GET", "POST"])
@recursor_required
def create():
    if request.method == "POST":
        return _save(original_name="")
    return render_template("forwarding/form.html", zone=None, form={})


@bp.route("/<path:name>/edit", methods=["GET", "POST"])
@recursor_required
def edit(name: str):
    if request.method == "POST":
        return _save(original_name=name)
    recursor = client_from_config(current_app.config)
    try:
        zone = service.get_forward_zone(current_user(), recursor, name)
    except ServiceError as exc:
        flash_error(exc)
        return redirect(url_for("forwarding.index"))
    return render_template("forwarding/form.html", zone=zone, form={})


def _save(*, original_name: str):
    """Create or replace one forward zone from the submitted form."""
    recursor = client_from_config(current_app.config)
    name = (request.form.get("name") or "").strip()
    servers_text = request.form.get("servers") or ""
    recurse = request.form.get("recursion_desired") == "on"

    try:
        result = service.save_forward_zone(
            current_user(),
            recursor,
            name=name,
            servers=servers_text,
            recursion_desired=recurse,
            original_name=original_name,
        )
    except ValidationError as exc:
        flash_error(exc)
        return (
            render_template(
                "forwarding/form.html",
                zone=None,
                form={"name": name, "servers": servers_text, "recursion_desired": recurse},
                editing=bool(original_name),
            ),
            400,
        )
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("forwarding.index"))

    flash_notices(result)
    return redirect(url_for("forwarding.index"))


@bp.route("/global", methods=["POST"])
@recursor_required
def save_global():
    """Global forwarders: a forward zone for the root."""
    recursor = client_from_config(current_app.config)
    try:
        flash_notices(
            service.save_global_forwarders(
                current_user(), recursor, request.form.get("servers") or ""
            )
        )
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
    return redirect(url_for("forwarding.index"))


@bp.route("/<path:name>/delete", methods=["POST"])
@recursor_required
def delete(name: str):
    recursor = client_from_config(current_app.config)
    try:
        flash_notices(service.delete_forward_zone(current_user(), recursor, name))
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
    return redirect(url_for("forwarding.index"))


@bp.route("/sync", methods=["POST"])
@recursor_required
def sync():
    """Re-apply the local-zone forward rules on demand."""
    recursor, pdns = _clients()
    flash_notices(service.resync(current_user(), recursor, pdns))
    return redirect(url_for("forwarding.index"))
