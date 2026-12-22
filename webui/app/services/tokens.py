"""Personal API tokens: create, list, revoke, and look one up by its value.

A token is ``pda_`` followed by 43 random URL-safe characters. Only its
SHA-256 is stored, so a database dump does not hand out API access; the value
is returned once, by :func:`create_token`, and never again.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import timedelta

from flask import current_app
from sqlalchemy import func, select, update

from .. import audit
from ..config import API_TOKEN_PREFIX, ROLE_ADMIN
from ..database import get_session
from ..models import ApiToken, User, utcnow
from ._common import Outcome, require_admin
from .errors import NotFound, PermissionDenied, ValidationError

log = logging.getLogger(__name__)

SCOPES = ("read", "write")
#: How many characters of a token are kept in clear to tell tokens apart.
PREFIX_LENGTH = len(API_TOKEN_PREFIX) + 8
#: last_used_at is written at most this often per token, so a busy client
#: does not turn every GET into a database write.
TOUCH_INTERVAL = timedelta(minutes=1)


def hash_token(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_token_value() -> str:
    return API_TOKEN_PREFIX + secrets.token_urlsafe(32)


@dataclass
class TokenCreated(Outcome):
    token: ApiToken | None = None
    #: The token itself. Shown once; only its hash is stored.
    value: str = ""


def _max_days() -> int:
    return int(current_app.config.get("API_TOKEN_MAX_DAYS", 365))


def create_token(
    user: User,
    *,
    name: str,
    scope: str = "read",
    days: int | None = None,
    value: str | None = None,
    via: str = audit.VIA_UI,
) -> TokenCreated:
    """Create a token for ``user`` that expires after ``days``.

    ``days`` of ``None`` or 0 means the longest allowed: API_TOKEN_MAX_DAYS,
    or never when that is 0. ``value`` is only passed by the bootstrap.
    """
    if user is None or not user.is_active:
        raise PermissionDenied("You do not have permission to do that.")
    name = (name or "").strip()
    problems = []
    if not name:
        problems.append("Give the token a name, so you can tell it apart later.")
    elif len(name) > 64:
        problems.append("The token name can be at most 64 characters.")
    if scope not in SCOPES:
        problems.append("The scope must be read or write.")
    limit = _max_days()
    if days is not None and days < 0:
        problems.append("The lifetime cannot be negative.")
    elif days and limit and days > limit:
        problems.append(f"Tokens can live at most {limit} days here.")
    if problems:
        raise ValidationError(problems)

    days = days or limit
    value = value or new_token_value()
    token = ApiToken(
        user_id=user.id,
        name=name,
        token_hash=hash_token(value),
        prefix=value[:PREFIX_LENGTH],
        scope=scope,
        expires_at=utcnow() + timedelta(days=days) if days else None,
    )
    db = get_session()
    db.add(token)
    db.commit()
    audit.record(
        "api_token.create",
        target=f"{token.prefix}… ({name})",
        detail=f"scope={scope}, expires={token.expires_at:%Y-%m-%d}"
        if token.expires_at
        else f"scope={scope}, never expires",
        actor=user,
        via=via,
    )
    result = TokenCreated(token=token, value=value)
    result.notice(f"Token {name} created. Copy it now: it will not be shown again.")
    return result


def list_tokens(user: User, *, all_users: bool = False) -> list[ApiToken]:
    """``user``'s own tokens, or everyone's (administrators only)."""
    query = select(ApiToken).order_by(ApiToken.created_at.desc(), ApiToken.id.desc())
    if all_users:
        require_admin(user, "api_token.list_all")
    else:
        query = query.where(ApiToken.user_id == user.id)
    return list(get_session().scalars(query))


def revoke_all(user: User) -> None:
    """Revoke every active token of ``user``. The caller commits."""
    get_session().execute(
        update(ApiToken)
        .where(ApiToken.user_id == user.id, ApiToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


def revoke_token(actor: User, token_id: int, *, via: str = audit.VIA_UI) -> Outcome:
    """Revoke one token. Its owner may; an administrator may revoke any."""
    db = get_session()
    token = db.get(ApiToken, token_id)
    if token is None or (token.user_id != actor.id and actor.role != ROLE_ADMIN):
        # Someone else's token is reported as missing, not forbidden, so ids
        # cannot be probed.
        raise NotFound("There is no such token.")
    if token.revoked_at is None:
        token.revoked_at = utcnow()
        db.commit()
        audit.record(
            "api_token.revoke",
            target=f"{token.prefix}… ({token.name})",
            detail="" if token.user_id == actor.id else f"owner={token.user.username}",
            actor=actor,
            via=via,
        )
    return Outcome(notices=[(f"Token {token.name} revoked.", "success")])


def authenticate(value: str, remote_addr: str = "") -> ApiToken | None:
    """The active token ``value`` names, with an active owner, or None."""
    if not value or not value.startswith(API_TOKEN_PREFIX) or len(value) > 256:
        return None
    digest = hash_token(value)
    db = get_session()
    token = db.scalar(select(ApiToken).where(ApiToken.token_hash == digest))
    # The lookup is by hash, so it leaks nothing; the compare is belt and braces.
    if token is None or not hmac.compare_digest(token.token_hash, digest):
        return None
    if not token.active or not token.user.is_active:
        return None
    now = utcnow()
    last = token.last_used_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=now.tzinfo)
    if last is None or now - last >= TOUCH_INTERVAL or token.last_used_ip != remote_addr[:64]:
        token.last_used_at = now
        token.last_used_ip = remote_addr[:64]
        db.commit()
    return token


def bootstrap(config: dict) -> bool:
    """Create the API_BOOTSTRAP_TOKEN for the first administrator.

    Like BOOTSTRAP_ADMIN_PASSWORD it only acts on an empty table: once any
    token exists the setting is ignored, so it cannot bring back a token that
    was revoked. Returns whether a token was created.
    """
    value = config.get("API_BOOTSTRAP_TOKEN") or ""
    if not value:
        return False
    db = get_session()
    if db.scalar(select(func.count()).select_from(ApiToken)):
        log.info("API tokens already exist; API_BOOTSTRAP_TOKEN is ignored")
        return False
    wanted = (config.get("BOOTSTRAP_ADMIN_USERNAME") or "admin").strip().lower()
    admins = select(User).where(User.role == ROLE_ADMIN, User.is_active.is_(True))
    user = db.scalar(admins.where(User.username == wanted)) or db.scalar(admins.order_by(User.id))
    if user is None:
        log.warning(
            "API_BOOTSTRAP_TOKEN is set but there is no administrator yet; "
            "it is created at the next start after one exists"
        )
        return False
    create_token(user, name="bootstrap", scope="write", value=value, via="bootstrap")
    log.info("created the bootstrap API token for %r", user.username)
    return True
