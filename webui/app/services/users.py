"""Users and their zone grants. Administrators only.

Two safety rails are enforced here rather than in a page: the last active
administrator cannot be demoted, deactivated or deleted, and nobody can
deactivate or delete their own account. Either would lock people out of user
management.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .. import audit
from ..config import AUTH_LOCAL, ROLE_ADMIN, ROLES
from ..database import get_session
from ..models import User, ZoneAccess
from ..pdns import PdnsClient, PdnsError, canonical
from ..security import hash_password, invalidate_sessions, keep_this_session, password_problems
from . import tokens as token_service
from ._common import Outcome, require_admin
from .errors import Conflict, NotFound, UpstreamError, ValidationError

log = logging.getLogger(__name__)

EMAIL_MAX = 254
DISPLAY_NAME_MAX = 190


def list_users(actor: User) -> list[User]:
    require_admin(actor, "user.list")
    return list(get_session().scalars(select(User).order_by(User.username)))


def get_user(actor: User, user_id: int) -> User:
    require_admin(actor, "user.view")
    user = get_session().get(User, user_id)
    if user is None:
        raise NotFound("There is no such user.")
    return user


def grantable_zones(actor: User, client: PdnsClient) -> list[str]:
    """Every zone on the server, sorted, to grant access to."""
    require_admin(actor, "user.view")
    try:
        zones = [zone.get("name", "") for zone in client.list_zones()]
    except PdnsError as exc:
        log.warning("could not list zones for the access form: %s", exc)
        raise UpstreamError.from_pdns(exc) from exc
    return sorted(zones)


def _other_active_admins(user: User) -> int:
    return get_session().scalar(
        select(func.count())
        .select_from(User)
        .filter(User.role == ROLE_ADMIN, User.is_active.is_(True), User.id != user.id)
    )


def create_user(
    actor: User,
    *,
    username: str,
    password: str,
    confirm_password: str,
    role: str = "user",
    email: str = "",
    display_name: str = "",
    via: str = audit.VIA_UI,
) -> User:
    """Create a local account. Usernames are case-insensitive and stored lower-case."""
    require_admin(actor, "user.create")
    username = (username or "").strip().lower()
    role = (role or "user").strip()

    problems: list[str] = []
    if not username:
        problems.append("Enter a username.")
    if role not in ROLES:
        problems.append("Choose a valid role.")
    if password != confirm_password:
        problems.append("The passwords do not match.")
    problems.extend(password_problems(password, username))

    db = get_session()
    if username and db.scalars(select(User).filter(func.lower(User.username) == username)).first():
        problems.append(f"A user named {username!r} already exists.")

    if problems:
        raise ValidationError(problems)

    user = User(
        username=username,
        email=(email or "").strip()[:EMAIL_MAX],
        display_name=(display_name or "").strip()[:DISPLAY_NAME_MAX],
        auth_source=AUTH_LOCAL,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict(f"A user named {username!r} already exists.") from exc

    audit.record("user.create", target=username, detail=f"role={role}", actor=actor, via=via)
    return user


def update_user(
    actor: User,
    user_id: int,
    *,
    role: str | None = None,
    is_active: bool,
    role_from_directory: bool = False,
    display_name: str = "",
    email: str = "",
    new_password: str = "",
    via: str = audit.VIA_UI,
) -> Outcome:
    """Change a user's role, status and (for local accounts) profile or password.

    ``role`` of ``None`` keeps the current one. For a directory account, a
    role set by hand is pinned so the next sign-in does not recompute it;
    ``role_from_directory`` hands it back to the group mapping.
    """
    user = get_user(actor, user_id)
    db = get_session()

    role = (role or user.role).strip()
    if role not in ROLES:
        raise ValidationError("Choose a valid role.")

    # Losing the last administrator would lock everyone out of user management.
    if user.is_admin and (role != ROLE_ADMIN or not is_active) and not _other_active_admins(user):
        raise Conflict("This is the last active administrator. Promote another user first.")

    if user.id == actor.id and not is_active:
        raise Conflict("You cannot deactivate your own account.")

    changes: list[str] = []
    if user.role != role:
        changes.append(f"role {user.role}->{role}")
        user.role = role
        if not user.is_local:
            # Without this the group mapping recomputes the role at this
            # person's next sign-in and the change silently disappears. An
            # administrator picking a role by hand means it, so pin it;
            # role_from_directory is how they hand it back to the directory.
            user.role_locked = True
    if user.is_active != is_active:
        changes.append("activated" if is_active else "deactivated")
        user.is_active = is_active

    if not user.is_local and role_from_directory:
        # Explicitly handing the role back: the group mapping applies again
        # from the next sign-in, including demoting this account.
        if user.role_locked:
            changes.append("role handed back to the group mapping")
        user.role_locked = False

    if user.is_local:
        user.display_name = (display_name or "").strip()[:DISPLAY_NAME_MAX]
        user.email = (email or "").strip()[:EMAIL_MAX]

        if new_password:
            problems = password_problems(new_password, user.username)
            if problems:
                db.rollback()
                raise ValidationError(problems)
            user.password_hash = hash_password(new_password)
            # A reset is how an administrator locks out whoever has the old
            # password, so it must end that person's sessions and API tokens.
            invalidate_sessions(user)
            token_service.revoke_all(user)
            changes.append("password reset; API tokens revoked")

    db.commit()
    if user.id == actor.id:
        keep_this_session(user)
    audit.record(
        "user.update",
        target=user.username,
        detail="; ".join(changes) or "no changes",
        actor=actor,
        via=via,
    )
    return Outcome(notices=[(f"User {user.username} has been saved.", "success")])


def set_zone_access(
    actor: User, user_id: int, zones: list[str], *, via: str = audit.VIA_UI
) -> Outcome:
    """Replace the zones a user (role ``user``) may see and edit."""
    user = get_user(actor, user_id)
    db = get_session()

    selected = {canonical(zone) for zone in zones if zone.strip()}
    existing = {grant.zone: grant for grant in user.zone_grants}

    for zone, grant in existing.items():
        if zone not in selected:
            db.delete(grant)
    for zone in selected - set(existing):
        db.add(ZoneAccess(user_id=user.id, zone=zone))

    db.commit()
    audit.record(
        "user.zone_access",
        target=user.username,
        detail=f"{len(selected)} zone(s): {', '.join(sorted(selected)) or 'none'}",
        actor=actor,
        via=via,
    )
    return Outcome(notices=[(f"Zone access for {user.username} has been updated.", "success")])


def delete_user(actor: User, user_id: int, *, via: str = audit.VIA_UI) -> Outcome:
    user = get_user(actor, user_id)
    db = get_session()

    if user.id == actor.id:
        raise Conflict("You cannot delete your own account.")
    if user.is_admin and not _other_active_admins(user):
        raise Conflict("This is the last active administrator and cannot be deleted.")

    username = user.username
    db.delete(user)
    db.commit()
    audit.record("user.delete", target=username, actor=actor, via=via)
    return Outcome(notices=[(f"User {username} has been deleted.", "success")])
