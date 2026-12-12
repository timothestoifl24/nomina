"""The REST API: ``/api/v1``, its OpenAPI document and Swagger UI.

* ``/api/v1/...``          the API, authenticated with personal tokens
* ``/api/v1/openapi.json`` the OpenAPI 3.1 document, generated from the code
* ``/api/docs``            Swagger UI, served from the image (no CDN)

The resources call the same services as the HTML views, so the API enforces
the same roles, zone grants and validation, and writes the same audit trail
(marked ``[via api pda_…]``).
"""

from __future__ import annotations

import logging

from flask import Blueprint, Flask, g, render_template, request
from flask_smorest import Api
from werkzeug.exceptions import HTTPException

from ..security import get_throttle
from ..services import tokens as token_service
from ._common import SAFE_METHODS, http_problem, is_api_request, problem

log = logging.getLogger(__name__)

#: Endpoints reachable without a token: the spec and the docs page.
PUBLIC_ENDPOINTS = frozenset({"api-docs.openapi_json", "api_docs_ui.index"})
#: The throttle counts failed token checks per client under this name.
THROTTLE_KEY = "api-token"

DESCRIPTION = """\
Configure the whole DNS server without the browser: zones and records,
DNSSEC, forwarding, dnsdist traffic rules, users and the audit trail.

**Authentication.** Create a personal token on your Profile page (or with
`API_BOOTSTRAP_TOKEN` for unattended set-ups) and send it as
`Authorization: Bearer pda_…`. A token acts as its owner: the same role,
the same zone grants. Read tokens may only GET.

**Errors** are `application/problem+json` (RFC 9457): `title`, `status`,
`detail`, and `errors` with every problem found.

**Lists** take `page` and `per_page` and report the total in `X-Total-Count`.
"""


class PanelApi(Api):
    """flask-smorest, with its error handling kept to the API's own URLs.

    flask-smorest normally answers every HTTP error in the whole application
    with JSON; the panel's pages must keep their HTML error pages.
    """

    def _register_error_handlers(self):
        app = self._app

        @app.errorhandler(HTTPException)
        def _http_error(error):
            if is_api_request():
                return http_problem(error)
            return error


def _authenticate():
    """Before every API request: resolve the bearer token, or answer 401."""
    if not is_api_request() or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if request.endpoint is None:
        return None  # 404/405: let routing answer, as a problem
    throttle = get_throttle()
    remote = request.remote_addr or ""
    locked_for = throttle.is_locked(THROTTLE_KEY, remote)
    if locked_for:
        return problem(
            429,
            "Too Many Requests",
            "Too many requests with a bad token. Try again later.",
            headers={"Retry-After": str(locked_for)},
        )

    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    token = None
    if scheme.lower() == "bearer" and value.strip():
        token = token_service.authenticate(value.strip(), remote)
    if token is None:
        if header:
            throttle.record_failure(THROTTLE_KEY, remote)
            log.warning("API request with an invalid token from %s", remote)
        return problem(
            401,
            "Unauthorized",
            "Send a valid API token as 'Authorization: Bearer pda_…'.",
            headers={"WWW-Authenticate": 'Bearer realm="api"'},
        )
    if token.scope != "write" and request.method not in SAFE_METHODS:
        return problem(403, "Forbidden", "This token is read-only.")
    g.api_token = token
    return None


docs_ui = Blueprint("api_docs_ui", __name__)


@docs_ui.route("/api/docs")
def index():
    """Swagger UI, pointed at the spec. Everything is served from /static."""
    return render_template("api_docs.html", spec_url="/api/v1/openapi.json")


def init_api(app: Flask) -> Api | None:
    """Register the API, unless API_ENABLED is off."""
    if not app.config.get("API_ENABLED", True):
        return None
    from .. import __version__
    from . import admin, forwarding, system, traffic, zones

    docs = app.config.get("API_DOCS_ENABLED", True)
    app.config.update(
        API_TITLE="Nomina API",
        API_VERSION=__version__,
        OPENAPI_VERSION="3.1.0",
        # The spec is served only while the docs are on; the CLI can always
        # print it.
        OPENAPI_URL_PREFIX="/api/v1" if docs else None,
        OPENAPI_JSON_PATH="openapi.json",
    )
    api = PanelApi(
        app,
        spec_kwargs={
            "info": {
                "description": DESCRIPTION,
                "license": {"name": "MIT", "identifier": "MIT"},
            },
            "servers": [{"url": "/", "description": "This panel"}],
            "security": [{"bearerAuth": []}],
        },
    )
    api.spec.components.security_scheme(
        "bearerAuth",
        {"type": "http", "scheme": "bearer", "description": "A personal API token, pda_…"},
    )
    for blueprint in (
        system.bp,
        zones.bp,
        forwarding.bp,
        traffic.bp,
        admin.users_bp,
        admin.audit_bp,
        admin.tokens_bp,
    ):
        api.register_blueprint(blueprint)
    if docs:
        app.register_blueprint(docs_ui)

    app.before_request(_authenticate)
    app.extensions["pdnsadmin.api"] = api
    return api


def openapi_document(app: Flask) -> dict:
    """The OpenAPI document as a dict, for ``python -m app.cli openapi``."""
    api = app.extensions.get("pdnsadmin.api")
    if api is None:
        raise RuntimeError("the API is disabled (API_ENABLED=false)")
    with app.test_request_context():
        return api.spec.to_dict()


__all__ = ["PUBLIC_ENDPOINTS", "init_api", "openapi_document"]
