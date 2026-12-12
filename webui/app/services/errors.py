"""What a service raises when it cannot do what it was asked.

The hierarchy is deliberately small, so a caller can map it onto its own
medium in a few lines: the HTML views flash the messages and redirect or
re-render, a JSON API would pick a status code (400, 403, 404, 409, 502).

``str(exc)`` is always the exact text the operator should be told, and
``category`` is the flash category the HTML views have always used for it, so
moving logic out of a view never changes what the operator reads.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..dnsdist_managed import ManagedConfigError
from ..pdns import PdnsError


class ServiceError(Exception):
    """Base class. ``messages`` is what to show, one entry per problem."""

    #: The flash category the views use for this error.
    category = "danger"

    def __init__(self, message: str = "", *, category: str | None = None):
        super().__init__(message)
        self.message = message
        if category is not None:
            self.category = category

    @property
    def messages(self) -> list[str]:
        return [self.message] if self.message else []


class ValidationError(ServiceError):
    """The input was wrong. Carries every problem found, not just the first.

    ``context`` holds whatever the caller needs to show the form again (the
    choices it was rendered with, say), so it does not have to ask the
    backend a second time.
    """

    def __init__(
        self,
        messages: str | Iterable[str],
        *,
        category: str | None = None,
        **context: Any,
    ):
        items = [messages] if isinstance(messages, str) else list(messages)
        super().__init__("; ".join(items), category=category)
        self._messages = items
        self.context = context

    @property
    def messages(self) -> list[str]:
        return list(self._messages)


class PermissionDenied(ServiceError):
    """The acting user's role or zone grants do not allow this."""


class NotFound(ServiceError):
    """The thing to act on does not exist."""


class Conflict(ServiceError):
    """The request clashes with the current state (a duplicate name, the last
    administrator, a built-in object)."""


class UpstreamError(ServiceError):
    """A backend refused or could not be reached.

    Wraps :class:`~app.pdns.PdnsError` (both PowerDNS servers),
    :class:`~app.dnsdist_console.ConsoleError` and other failures of the
    servers the panel drives. The original exception is kept as ``cause``.
    """

    def __init__(
        self,
        message: str = "",
        *,
        cause: BaseException | None = None,
        category: str | None = None,
    ):
        super().__init__(message, category=category)
        self.cause = cause

    @classmethod
    def from_pdns(cls, exc: PdnsError) -> UpstreamError:
        return cls(str(exc), cause=exc)

    @property
    def status_code(self) -> int | None:
        return getattr(self.cause, "status_code", None)


class ConfigError(ServiceError):
    """The managed dnsdist configuration would be invalid.

    Wraps :class:`~app.dnsdist_managed.ManagedConfigError`, and is also raised
    when dnsdist itself rejects a change: in both cases nothing was saved.
    """

    def __init__(
        self,
        message: str = "",
        *,
        cause: BaseException | None = None,
        category: str | None = None,
    ):
        super().__init__(message, category=category)
        self.cause = cause

    @classmethod
    def from_managed(cls, exc: ManagedConfigError) -> ConfigError:
        return cls(str(exc), cause=exc)


def not_found_or_upstream(exc: PdnsError) -> ServiceError:
    """A failed load: 404 when PowerDNS says so, otherwise an upstream error."""
    if exc.is_not_found:
        return NotFound(str(exc))
    return UpstreamError.from_pdns(exc)
