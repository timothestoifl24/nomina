"""What every API resource shares: the caller, the clients, errors, paging.

The API authenticates with personal tokens only (``Authorization: Bearer``).
It never looks at the session cookie, which is why it needs no CSRF token:
a browser cannot be tricked into sending a bearer token cross-site.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from flask import current_app, g, jsonify, request
from flask_smorest import Blueprint as SmorestBlueprint
from marshmallow import Schema, fields, validate
from werkzeug.exceptions import HTTPException

from ..models import ApiToken, User
from ..pdns import client_from_config
from ..recursor import RecursorNotConfigured
from ..recursor import client_from_config as recursor_client_from_config
from ..recursor import is_configured as recursor_is_configured
from ..services._common import Outcome
from ..services.errors import (
    ConfigError,
    Conflict,
    NotFound,
    PermissionDenied,
    ServiceError,
    UpstreamError,
    ValidationError,
)

log = logging.getLogger(__name__)

PREFIX = "/api/v1"
PROBLEM_TYPE = "application/problem+json"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


# ---------------------------------------------------------------------------
# The caller
# ---------------------------------------------------------------------------


def api_token() -> ApiToken:
    return g.api_token


def api_user() -> User:
    return g.api_token.user


def via() -> str:
    """What the audit trail records as the interface: ``api`` plus the token."""
    return f"api {g.api_token.prefix}"


# ---------------------------------------------------------------------------
# Backends. Looked up through this module so the tests can swap them.
# ---------------------------------------------------------------------------


def pdns():
    return client_from_config(current_app.config)


def recursor():
    if not recursor_is_configured(current_app.config):
        raise RecursorNotConfigured("forwarding is not configured")
    return recursor_client_from_config(current_app.config)


def recursor_factory(config):
    """For services that touch the recursor only when it is configured."""
    return recursor_client_from_config(config)


# ---------------------------------------------------------------------------
# Errors: RFC 9457 problem details
# ---------------------------------------------------------------------------


def problem(
    status: int,
    title: str,
    detail: str = "",
    *,
    errors: Any = None,
    headers: dict | None = None,
):
    body: dict[str, Any] = {"type": "about:blank", "title": title, "status": status}
    if detail:
        body["detail"] = detail
    if errors:
        body["errors"] = errors
    response = jsonify(body)
    response.status_code = status
    response.mimetype = PROBLEM_TYPE
    for key, value in (headers or {}).items():
        response.headers[key] = value
    return response


def is_api_request() -> bool:
    return request.path == "/api" or request.path.startswith("/api/")


def http_problem(error: HTTPException):
    """An HTTPException (abort, routing, webargs) as problem details."""
    data = getattr(error, "data", None) or {}
    errors = data.get("messages") or data.get("errors")
    if isinstance(errors, dict) and set(errors) <= {"json", "query", "headers", "form"}:
        # webargs nests validation errors by location; one level is enough.
        errors = errors.get("json") or errors.get("query") or errors.get("headers") or errors
    detail = data.get("message") or error.description or ""
    headers = dict(data.get("headers") or {})
    if error.code == 401:
        headers.setdefault("WWW-Authenticate", 'Bearer realm="api"')
    return problem(error.code or 500, error.name, detail, errors=errors, headers=headers)


def service_problem(exc: ServiceError):
    """A service exception as problem details, with a fitting status code."""
    if isinstance(exc, ValidationError):
        return problem(400, "Invalid request", str(exc), errors=exc.messages)
    if isinstance(exc, PermissionDenied):
        return problem(403, "Forbidden", str(exc))
    if isinstance(exc, NotFound):
        return problem(404, "Not Found", str(exc))
    if isinstance(exc, Conflict):
        return problem(409, "Conflict", str(exc))
    if isinstance(exc, ConfigError):
        return problem(422, "Rejected configuration", str(exc))
    if isinstance(exc, UpstreamError):
        upstream = exc.status_code
        if upstream == 404:
            return problem(404, "Not Found", str(exc))
        if upstream in (400, 409, 422):
            # PowerDNS validated the request and said no: the caller's fault.
            return problem(422, "Rejected by the DNS server", str(exc))
        return problem(502, "Bad Gateway", str(exc))
    return problem(400, "Invalid request", str(exc))


class Blueprint(SmorestBlueprint):
    """A flask-smorest blueprint that answers service errors as problems."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.register_error_handler(ServiceError, service_problem)
        self.register_error_handler(
            RecursorNotConfigured,
            lambda exc: problem(
                503,
                "Forwarding unavailable",
                "The recursor is not configured, so forwarding cannot be managed.",
            ),
        )


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


class MessagesSchema(Schema):
    messages = fields.List(
        fields.Dict(),
        metadata={"description": "What happened, as the panel would tell an operator."},
    )


def messages(outcome: Outcome | None) -> list[dict]:
    if outcome is None:
        return []
    return [{"text": text, "level": level} for text, level in outcome.notices]


class PageArgs(Schema):
    page = fields.Integer(load_default=1, validate=validate.Range(min=1))
    per_page = fields.Integer(load_default=50, validate=validate.Range(min=1, max=500))


def paged(items: list, args: dict) -> tuple[list, int, dict]:
    """One page of ``items``, as a view's return value with X-Total-Count."""
    page, per_page = args["page"], args["per_page"]
    start = (page - 1) * per_page
    return items[start : start + per_page], 200, {"X-Total-Count": str(len(items))}


PAGE_HEADERS = {
    "X-Total-Count": {
        "description": "How many items there are on all pages together.",
        "schema": {"type": "integer"},
    }
}


def etag_for(data: Any) -> str:
    raw = json.dumps(data, sort_keys=True, default=str).encode()
    return '"' + hashlib.sha256(raw).hexdigest()[:32] + '"'
