"""Pieces every service shares: the result type and the access checks."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..config import ROLE_ADMIN, ROLE_OPERATOR
from ..models import User
from ..security import has_role, may_access_zone
from .errors import PermissionDenied

log = logging.getLogger(__name__)

#: ``(message, category)``: one thing the operator should be told.
Notice = tuple[str, str]


@dataclass
class Outcome:
    """What a write did, beyond succeeding.

    ``notices`` are the messages the operator should read, in the order the
    things they describe happened, including the confirmation of the change
    itself. The HTML views flash them as they are; an API can return them as
    messages. Results with a payload subclass this.
    """

    notices: list[Notice] = field(default_factory=list)

    def notice(self, message: str, category: str = "success") -> None:
        self.notices.append((message, category))

    def extend(self, notices: list[Notice]) -> None:
        self.notices.extend(notices)


def require_role(user: User | None, *roles: str, action: str = "") -> User:
    """Return ``user`` if it holds one of ``roles`` (admin always does)."""
    if not has_role(user, *roles):
        log.warning(
            "user %s (role %s) denied %s",
            getattr(user, "username", None),
            getattr(user, "role", None),
            action or "access",
        )
        raise PermissionDenied("You do not have permission to do that.")
    assert user is not None
    return user


def require_operator(user: User | None, action: str = "") -> User:
    return require_role(user, ROLE_ADMIN, ROLE_OPERATOR, action=action)


def require_admin(user: User | None, action: str = "") -> User:
    return require_role(user, ROLE_ADMIN, action=action)


def require_zone(user: User | None, zone_name: str) -> User:
    """Return ``user`` if it may view and edit ``zone_name``."""
    if not may_access_zone(user, zone_name):
        log.warning("user %s denied access to zone %s", getattr(user, "username", None), zone_name)
        raise PermissionDenied(f"You do not have access to {zone_name.rstrip('.')}.")
    assert user is not None
    return user


def lines(raw: str | None) -> list[str]:
    """Split a textarea or a comma-separated field into trimmed, non-empty lines."""
    return [line.strip() for line in (raw or "").replace(",", "\n").splitlines() if line.strip()]
