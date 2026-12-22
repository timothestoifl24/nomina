"""Session handling, CSRF, RBAC and login throttling."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections.abc import Callable
from functools import wraps
from urllib.parse import urljoin, urlparse, urlunparse

from flask import (
    abort,
    current_app,
    flash,
    g,
    has_request_context,
    redirect,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from .config import ROLE_ADMIN, ROLE_OPERATOR
from .database import get_session
from .models import User, utcnow

log = logging.getLogger(__name__)

SESSION_USER_ID = "uid"
SESSION_AUTH_TIME = "auth_time"
SESSION_CSRF = "csrf"
SESSION_VERSION = "sv"

#: Methods that change state and therefore need a CSRF token.
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

PASSWORD_MIN_LENGTH = 12


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------


def hash_password(password: str) -> str:
    """Hash with scrypt, Werkzeug's current default."""
    return generate_password_hash(password, method="scrypt")


#: A real hash of a value nobody can log in with, used to burn the same amount
#: of CPU when the account does not exist. Computed once at import.
_DUMMY_HASH = generate_password_hash("no-such-account-timing-equaliser", method="scrypt")


def verify_password(user: User | None, password: str) -> bool:
    """Constant-ish time password check.

    When the user does not exist we still run a hash comparison against a dummy
    value, so a missing account and a wrong password take comparable time and
    the login form does not leak which usernames are real.
    """
    stored = user.password_hash if user and user.password_hash else None
    if stored is None:
        check_password_hash(_DUMMY_HASH, password)
        return False
    return check_password_hash(stored, password)


def password_problems(password: str, username: str = "") -> list[str]:
    """Human-readable reasons a password is unacceptable; empty list if fine."""
    problems: list[str] = []
    if len(password) < PASSWORD_MIN_LENGTH:
        problems.append(f"Use at least {PASSWORD_MIN_LENGTH} characters.")
    if username and password.lower().strip() == username.lower().strip():
        problems.append("The password must not be the same as the username.")
    if password.strip() != password:
        problems.append("The password must not start or end with a space.")
    lowered = password.lower()
    for weak in ("password", "changeme", "powerdns", "letmein", "12345678", "qwerty"):
        if weak in lowered:
            problems.append(f"The password must not contain {weak!r}.")
            break
    return problems


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------


def login_user(user: User) -> None:
    """Start an authenticated session for ``user``."""
    # A fresh session id on privilege change defeats session fixation: an
    # attacker who planted a cookie before login cannot ride it afterwards.
    session.clear()
    session[SESSION_USER_ID] = user.id
    session[SESSION_AUTH_TIME] = int(time.time())
    session[SESSION_VERSION] = user.session_version or 0
    session[SESSION_CSRF] = secrets.token_urlsafe(32)
    session.permanent = True
    g.current_user = user

    db = get_session()
    user.last_login_at = utcnow()
    db.commit()


def invalidate_sessions(user: User) -> None:
    """Make every session ``user`` has open stop working. The caller commits.

    The increment happens in the database, not on the loaded object: two
    requests that both read version N (a password change racing an admin
    reset) would otherwise both write N+1, and a cookie kept at N+1 by the
    first would survive the second. The UPDATE locks the row until commit, so
    the later one waits and writes N+2.
    """
    from sqlalchemy import update
    from sqlalchemy.orm.attributes import set_committed_value

    new_version = (
        get_session()
        .execute(
            update(User)
            .where(User.id == user.id)
            .values(session_version=User.session_version + 1)
            .returning(User.session_version)
        )
        .scalar_one()
    )
    # Record it as already written, so the flush does not write it again.
    set_committed_value(user, "session_version", new_version)


def keep_this_session(user: User) -> None:
    """After :func:`invalidate_sessions`, keep the current browser signed in."""
    if has_request_context() and session.get(SESSION_USER_ID) == user.id:
        session[SESSION_VERSION] = user.session_version


def logout_user() -> None:
    """End the session -- and every other one of this user's.

    Clearing the cookie alone would leave a copied cookie valid until it
    expires, so signing out bumps the user's session version as well.
    """
    user = current_user()
    if user is not None:
        invalidate_sessions(user)
        get_session().commit()
    session.clear()
    g.pop("current_user", None)


def current_user() -> User | None:
    """The signed-in user, or ``None``. Cached for the current request."""
    if "current_user" in g:
        return g.current_user

    user_id = session.get(SESSION_USER_ID)
    user: User | None = None
    if user_id is not None:
        db = get_session()
        user = db.get(User, user_id)
        if user is not None and not user.is_active:
            # Deactivated mid-session: drop the session rather than serve them.
            log.info("session for deactivated user %s rejected", user.username)
            session.clear()
            user = None
        elif user is not None and session.get(SESSION_VERSION) != (user.session_version or 0):
            # Signed out, or the password changed, after this cookie was issued.
            log.info("stale session for %s rejected", user.username)
            session.clear()
            user = None
        elif user is None:
            session.clear()

    g.current_user = user
    return user


def same_origin_path(target: str | None) -> str | None:
    """Reduce ``target`` to a path on this site, or ``None`` if it is not ours.

    Guards the ?next= parameter: without this an attacker can craft a login
    link that bounces the user to an external page after authenticating.

    The return value is *rebuilt* from the parsed components with the scheme
    and host left empty, rather than handed back as it arrived. That makes the
    result structurally incapable of carrying a scheme or a host: even if the
    checks below were subtly wrong, what comes out can only be a path on this
    site. Returning the caller's own string would leave the guarantee resting
    entirely on the checks being exhaustive.
    """
    if not target:
        return None
    # Protocol-relative ("//evil.test") and backslash forms are read
    # inconsistently across browsers, so they are refused before parsing.
    if target.startswith("//") or "\\" in target:
        return None

    reference = urlparse(request.host_url)
    candidate = urlparse(urljoin(request.host_url, target))
    if candidate.scheme not in ("http", "https"):
        return None
    if candidate.netloc != reference.netloc:
        return None

    # Exactly one leading slash: a path of "//host" would be read by browsers
    # as a scheme-relative URL to another site.
    path = "/" + candidate.path.lstrip("/")
    return urlunparse(("", "", path, candidate.params, candidate.query, candidate.fragment))


def is_safe_redirect_url(target: str | None) -> bool:
    """Whether ``target`` points back at this site."""
    return same_origin_path(target) is not None


def redirect_target(default_endpoint: str = "dashboard.index") -> str:
    target = request.args.get("next") or request.form.get("next")
    return same_origin_path(target) or url_for(default_endpoint)


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------


def csrf_token() -> str:
    """Token for the current session, minted on first use."""
    token = session.get(SESSION_CSRF)
    if not token:
        token = secrets.token_urlsafe(32)
        session[SESSION_CSRF] = token
    return token


def validate_csrf() -> None:
    """Abort with 400 unless the request carries the session's CSRF token.

    Registered as a before_request hook, so it covers every state-changing
    endpoint by default rather than by remembering to decorate each one.
    """
    if request.method not in UNSAFE_METHODS:
        return
    if getattr(request.url_rule, "endpoint", None) in current_app.config.get("CSRF_EXEMPT", ()):
        return
    if request.path.startswith("/api/"):
        # The API authenticates with bearer tokens and never reads the session
        # cookie, so a forged cross-site request carries no credentials.
        return

    expected = session.get(SESSION_CSRF)
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    if not expected or not provided or not hmac.compare_digest(str(expected), str(provided)):
        log.warning(
            "CSRF validation failed for %s %s from %s",
            request.method,
            request.path,
            request.remote_addr,
        )
        abort(400, description="Your session expired or the form was stale. Please try again.")


# ---------------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------------


def login_required(view: Callable) -> Callable:
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            if request.accept_mimetypes.best == "application/json":
                abort(401)
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapper


def has_role(user: User | None, *roles: str) -> bool:
    """Whether ``user`` holds one of ``roles``. Admin always passes.

    The request-free core of :func:`role_required`, for code that is handed
    the acting user rather than finding it in the session (the services).
    """
    return user is not None and (user.role in roles or user.is_admin)


def may_access_zone(user: User | None, zone_name: str) -> bool:
    """Whether ``user`` may view and edit ``zone_name``.

    The request-free core of :func:`require_zone_access`.
    """
    return user is not None and user.can_see_zone(zone_name)


def role_required(*roles: str) -> Callable:
    """Require one of ``roles``. Admin always passes."""

    def decorator(view: Callable) -> Callable:
        @wraps(view)
        @login_required
        def wrapper(*args, **kwargs):
            user = current_user()
            assert user is not None  # login_required guarantees this
            if not has_role(user, *roles):
                log.warning(
                    "user %s (role %s) denied access to %s",
                    user.username,
                    user.role,
                    request.path,
                )
                abort(403)
            return view(*args, **kwargs)

        return wrapper

    return decorator


def admin_required(view: Callable) -> Callable:
    return role_required(ROLE_ADMIN)(view)


def operator_required(view: Callable) -> Callable:
    """Operator or admin: write access to every zone."""
    return role_required(ROLE_ADMIN, ROLE_OPERATOR)(view)


def require_zone_access(zone_name: str) -> User:
    """Return the current user, or abort if they may not touch ``zone_name``."""
    user = current_user()
    if user is None:
        abort(401)
    if not may_access_zone(user, zone_name):
        log.warning("user %s denied access to zone %s", user.username, zone_name)
        abort(403)
    return user


# ---------------------------------------------------------------------------
# Login throttling
# ---------------------------------------------------------------------------


class MemoryThrottleStore:
    """Failure counts in this process only. Used by tests and as a fallback."""

    #: Hard cap on tracked keys; the oldest go first once it is reached.
    MAX_ENTRIES = 10_000

    def __init__(self) -> None:
        self._failures: dict[str, tuple[int, float]] = {}
        # gthread workers share one instance between threads.
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[int, float] | None:
        with self._lock:
            return self._failures.get(key)

    def increment(self, key: str, now: float, window: int) -> None:
        with self._lock:
            if len(self._failures) >= self.MAX_ENTRIES:
                self._prune(now, window)
            count, last = self._failures.get(key, (0, now))
            if now - last > window:
                count = 0
            self._failures[key] = (count + 1, now)

    def delete(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def _prune(self, now: float, window: int) -> None:
        for key in [k for k, (_, last) in self._failures.items() if now - last > window]:
            del self._failures[key]
        overflow = len(self._failures) - self.MAX_ENTRIES + 1
        if overflow > 0:
            for key in sorted(self._failures, key=lambda k: self._failures[k][1])[:overflow]:
                del self._failures[key]


class DatabaseThrottleStore:
    """Failure counts in the database, so every gunicorn worker shares them.

    Each operation uses a session of its own and commits at once: the count
    must be recorded whatever the request goes on to do.
    """

    def get(self, key: str) -> tuple[int, float] | None:
        from .database import new_session
        from .models import LoginFailure

        with new_session() as db:
            row = db.get(LoginFailure, key)
            return (row.count, row.last_failure) if row else None

    def increment(self, key: str, now: float, window: int) -> None:
        from sqlalchemy import delete
        from sqlalchemy.exc import IntegrityError

        from .database import new_session
        from .models import LoginFailure

        # Two workers can both find no row and both insert; the loser retries
        # and then finds the winner's row, locked.
        for _ in range(3):
            with new_session() as db:
                try:
                    db.execute(delete(LoginFailure).where(LoginFailure.last_failure < now - window))
                    row = db.get(LoginFailure, key, with_for_update=True)
                    if row is None:
                        db.add(LoginFailure(key=key, count=1, last_failure=now))
                    else:
                        if now - row.last_failure > window:
                            row.count = 0
                        row.count += 1
                        row.last_failure = now
                    db.commit()
                    return
                except IntegrityError:
                    db.rollback()
        log.warning("could not record a failed sign-in after retries")

    def delete(self, key: str) -> None:
        from sqlalchemy import delete

        from .database import new_session
        from .models import LoginFailure

        with new_session() as db:
            db.execute(delete(LoginFailure).where(LoginFailure.key == key))
            db.commit()


class LoginThrottle:
    """Failed-attempt counter with a lockout.

    Counts live in ``store``: the database in the running app, so the limit is
    exact across gunicorn workers; process memory in unit tests.
    """

    def __init__(self, max_attempts: int = 10, lockout_seconds: int = 300, store=None):
        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self.store = store if store is not None else MemoryThrottleStore()

    @staticmethod
    def _key(username: str, remote_addr: str) -> str:
        raw = f"{username.strip().lower()}|{remote_addr}"
        return hashlib.sha256(raw.encode()).hexdigest()

    def is_locked(self, username: str, remote_addr: str) -> int:
        """Seconds remaining in the lockout, or 0 if not locked."""
        if self.max_attempts <= 0:
            return 0
        entry = self.store.get(self._key(username, remote_addr))
        if not entry:
            return 0
        count, last_failure = entry
        if count < self.max_attempts:
            return 0
        remaining = int(self.lockout_seconds - (time.time() - last_failure))
        return max(remaining, 0)

    def record_failure(self, username: str, remote_addr: str) -> None:
        if self.max_attempts <= 0:
            return
        self.store.increment(self._key(username, remote_addr), time.time(), self.lockout_seconds)

    def reset(self, username: str, remote_addr: str) -> None:
        self.store.delete(self._key(username, remote_addr))


#: The per-address budget is kept under this name, across all usernames.
ANY_USER = "\x00any"


def get_throttle() -> LoginThrottle:
    return current_app.extensions["pdnsadmin.throttle"]


def get_address_throttle() -> LoginThrottle:
    """Failed sign-ins per address, whatever username they tried."""
    return current_app.extensions["pdnsadmin.address_throttle"]


def flash_errors(errors: list[str]) -> None:
    for error in errors:
        flash(error, "danger")
