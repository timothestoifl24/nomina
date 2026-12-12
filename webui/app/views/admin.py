"""User administration, access grants, audit trail and a settings overview."""

from __future__ import annotations

import logging

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import audit, runtime_settings
from ..config import ROLE_DESCRIPTIONS, ROLES
from ..models import User
from ..pdns import PdnsError, client_from_config
from ..security import admin_required, current_user
from ..services import users as user_service
from ..services.errors import ServiceError
from ._common import abort_on_access, flash_error, flash_notices

log = logging.getLogger(__name__)

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.route("/users")
@admin_required
def users():
    return render_template(
        "admin/users.html",
        users=user_service.list_users(current_user()),
        roles=ROLES,
        role_descriptions=ROLE_DESCRIPTIONS,
    )


@bp.route("/users/new", methods=["GET", "POST"])
@admin_required
def create_user():
    if request.method == "POST":
        form = request.form
        try:
            user = user_service.create_user(
                current_user(),
                username=form.get("username") or "",
                password=form.get("password") or "",
                confirm_password=form.get("confirm_password") or "",
                role=form.get("role") or "user",
                email=form.get("email") or "",
                display_name=form.get("display_name") or "",
            )
        except ServiceError as exc:
            abort_on_access(exc)
            flash_error(exc)
            return render_template("admin/user_form.html", user=None, form=form), 400

        flash(f"User {user.username} has been created.", "success")
        return redirect(url_for("admin.edit_user", user_id=user.id))

    return render_template("admin/user_form.html", user=None, form={})


def _get_user_or_404(user_id: int) -> User:
    try:
        return user_service.get_user(current_user(), user_id)
    except ServiceError as exc:
        abort_on_access(exc)
        raise


@bp.route("/users/<int:user_id>")
@admin_required
def edit_user(user_id: int):
    user = _get_user_or_404(user_id)
    zones: list[str] = []
    try:
        zones = user_service.grantable_zones(current_user(), client_from_config(current_app.config))
    except ServiceError as exc:
        abort_on_access(exc)
        flash(f"Zones could not be listed: {exc}", "warning")

    return render_template(
        "admin/user_form.html",
        user=user,
        form={},
        roles=ROLES,
        role_descriptions=ROLE_DESCRIPTIONS,
        all_zones=zones,
        granted=set(user.granted_zones),
    )


@bp.route("/users/<int:user_id>", methods=["POST"])
@admin_required
def update_user(user_id: int):
    form = request.form
    try:
        result = user_service.update_user(
            current_user(),
            user_id,
            role=form.get("role"),
            is_active=form.get("is_active") == "on",
            role_from_directory=form.get("role_from_directory") == "on",
            display_name=form.get("display_name") or "",
            email=form.get("email") or "",
            new_password=form.get("new_password") or "",
        )
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
    else:
        flash_notices(result)
    return redirect(url_for("admin.edit_user", user_id=user_id))


@bp.route("/users/<int:user_id>/zones", methods=["POST"])
@admin_required
def update_zone_access(user_id: int):
    try:
        result = user_service.set_zone_access(
            current_user(), user_id, request.form.getlist("zones")
        )
    except ServiceError as exc:
        abort_on_access(exc)
        raise
    flash_notices(result)
    return redirect(url_for("admin.edit_user", user_id=user_id))


@bp.route("/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def delete_user(user_id: int):
    try:
        result = user_service.delete_user(current_user(), user_id)
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return redirect(url_for("admin.edit_user", user_id=user_id))
    flash_notices(result)
    return redirect(url_for("admin.users"))


@bp.route("/audit")
@admin_required
def audit_log():
    try:
        limit = min(int(request.args.get("limit", 200)), 1000)
    except ValueError:
        limit = 200
    return render_template("admin/audit.html", entries=audit.recent(limit), limit=limit)


def _recursor_status(config) -> dict[str, object]:
    """What the settings page says about forwarding.

    Never raises: this page is where an operator looks when something is
    wrong, so a broken recursor has to be reported here rather than replace
    the page with a 500.
    """
    from ..recursor import client_from_config as recursor_client_from_config
    from ..recursor import is_configured as recursor_is_configured
    from ..recursor import local_zone_target

    if not recursor_is_configured(config):
        return {"configured": False}

    status: dict[str, object] = {
        "configured": True,
        "url": config["RECURSOR_API_URL"],
        "reachable": False,
        "forward_zones": 0,
        "local_target": "",
        "error": None,
    }
    try:
        status["local_target"] = local_zone_target(config)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        status["error"] = str(exc)
    try:
        zones = recursor_client_from_config(config).forward_zones()
        status["reachable"] = True
        status["forward_zones"] = len(zones)
    except Exception as exc:  # noqa: BLE001 - reported, not raised
        status["error"] = str(exc)
    return status


@bp.route("/settings")
@admin_required
def settings():
    """Read-only view of how the panel is configured.

    Editing happens in the environment, so this exists to answer "is LDAP
    actually on, and which groups map to admin?" without shell access.
    """
    config = current_app.config
    client = client_from_config(config)

    pdns_status: dict[str, object] = {"reachable": False, "version": "unknown", "error": None}
    try:
        info = client.server_info()
        pdns_status["reachable"] = True
        pdns_status["version"] = info.get("version", "unknown")
    except PdnsError as exc:
        pdns_status["error"] = str(exc)

    return render_template(
        "admin/settings.html",
        auth=config["AUTH"],
        pdns_status=pdns_status,
        recursor_status=_recursor_status(config),
        pdns_url=config["PDNS_API_URL"],
        base_url=config["BASE_URL"],
        default_nameservers=runtime_settings.default_nameservers(),
        session_minutes=config["SESSION_LIFETIME_MINUTES"],
        cookie_secure=config["SESSION_COOKIE_SECURE"],
        proxy_count=config["TRUSTED_PROXY_COUNT"],
    )
