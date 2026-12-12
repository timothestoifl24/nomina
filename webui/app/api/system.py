"""Who am I, what is running, is it healthy."""

from __future__ import annotations

from flask import current_app
from sqlalchemy import text

from ..database import get_session
from ..recursor import client_from_config as recursor_client
from ..recursor import is_configured as recursor_configured
from . import schemas
from ._common import Blueprint, api_token, api_user, pdns

bp = Blueprint("System", __name__, url_prefix="/api/v1/system", description="Versions and health.")

API_VERSION = "1"


@bp.route("/info", methods=["GET"])
@bp.response(200, schemas.SystemInfo)
def info():
    """Versions, how the container is set up, and who the token belongs to"""
    from .. import __version__

    config = current_app.config
    user = api_user()
    return {
        "version": __version__,
        "api_version": API_VERSION,
        "database_mode": config.get("DB_MODE", "internal"),
        "forwarding": recursor_configured(config),
        "traffic": bool(config.get("DNSDIST_CONSOLE_KEY")),
        "user": user.username,
        "role": user.role,
        "scope": api_token().scope,
    }


@bp.route("/health", methods=["GET"])
@bp.response(200, schemas.Health)
@bp.alt_response(503, schema=schemas.Health, description="Something the panel needs is down")
def health():
    """Whether the database, PowerDNS and the recursor answer"""
    config = current_app.config
    checks: dict = {"database": False, "powerdns": False}
    try:
        get_session().execute(text("SELECT 1"))
        checks["database"] = True
    except Exception:  # noqa: BLE001 - reported, not raised
        current_app.logger.exception("health: database check failed")
    try:
        checks["powerdns"] = pdns().ping()
    except Exception:  # noqa: BLE001
        current_app.logger.exception("health: PowerDNS check failed")
    if recursor_configured(config):
        try:
            checks["recursor"] = recursor_client(config).ping()
        except Exception:  # noqa: BLE001
            checks["recursor"] = False
    healthy = checks["database"] and checks["powerdns"]
    return {"status": "ok" if healthy else "degraded", **checks}, 200 if healthy else 503
