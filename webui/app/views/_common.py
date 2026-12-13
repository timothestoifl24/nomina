"""Turning service results and errors into flashes, redirects and aborts."""

from __future__ import annotations

from flask import abort, flash

from ..services._common import Notice, Outcome
from ..services.errors import NotFound, PermissionDenied, ServiceError


def flash_notices(result: Outcome | list[Notice]) -> None:
    """Flash every notice a service returned, in order."""
    notices = result.notices if isinstance(result, Outcome) else result
    for message, category in notices:
        flash(message, category)


def flash_error(exc: ServiceError) -> None:
    """Flash every message of a service error, in its category."""
    for message in exc.messages:
        flash(message, exc.category)


def abort_on_access(exc: ServiceError) -> None:
    """403 for a permission error, 404 for a missing object; otherwise nothing."""
    if isinstance(exc, PermissionDenied):
        abort(403)
    if isinstance(exc, NotFound):
        abort(404)
