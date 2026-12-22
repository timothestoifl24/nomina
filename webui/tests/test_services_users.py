"""The user administration service, called directly with no request."""

from __future__ import annotations

import pytest

from app.database import get_session
from app.models import AuditLog, User
from app.security import verify_password
from app.services import users as service
from app.services.errors import Conflict, NotFound, PermissionDenied, ValidationError

GOOD_PASSWORD = "a-long-enough-secret"


@pytest.fixture
def ctx(app, users):
    with app.app_context():
        session = get_session()
        yield {name: session.get(User, user_id) for name, user_id in users.items()}


def test_only_admins_manage_users(ctx):
    for name in ("operator", "viewer"):
        with pytest.raises(PermissionDenied):
            service.list_users(ctx[name])


def test_create_reports_every_problem(ctx):
    with pytest.raises(ValidationError) as caught:
        service.create_user(
            ctx["admin"], username="", password="short", confirm_password="other", role="king"
        )
    messages = caught.value.messages
    assert "Enter a username." in messages
    assert "Choose a valid role." in messages
    assert "The passwords do not match." in messages


def test_create_lowercases_and_audits(ctx):
    user = service.create_user(
        ctx["admin"],
        username=" Alice ",
        password=GOOD_PASSWORD,
        confirm_password=GOOD_PASSWORD,
        role="operator",
        via="api",
    )
    assert user.username == "alice"
    assert verify_password(user, GOOD_PASSWORD)
    entry = get_session().query(AuditLog).filter_by(action="user.create").one()
    assert entry.detail == "role=operator [via api]"
    assert entry.actor_name == "admin"


def test_duplicate_usernames_are_refused(ctx):
    with pytest.raises(ValidationError, match="already exists"):
        service.create_user(
            ctx["admin"],
            username="VIEWER",
            password=GOOD_PASSWORD,
            confirm_password=GOOD_PASSWORD,
        )


def test_missing_user(ctx):
    with pytest.raises(NotFound):
        service.get_user(ctx["admin"], 9999)


def test_the_last_admin_is_protected(ctx):
    admin = ctx["admin"]
    with pytest.raises(Conflict, match="last active administrator"):
        service.update_user(admin, admin.id, role="user", is_active=True)
    # Another administrator, but not an active one, so it does not count.
    inactive = ctx["disabled"]
    inactive.role = "admin"
    get_session().commit()
    with pytest.raises(Conflict, match="cannot be deleted"):
        service.delete_user(inactive, admin.id)


def test_nobody_deactivates_themselves(ctx):
    service.update_user(ctx["admin"], ctx["operator"].id, role="admin", is_active=True)
    with pytest.raises(Conflict, match="deactivate your own account"):
        service.update_user(ctx["admin"], ctx["admin"].id, is_active=False)


def test_a_bad_new_password_changes_nothing(ctx):
    viewer = ctx["viewer"]
    with pytest.raises(ValidationError):
        service.update_user(
            ctx["admin"], viewer.id, role="operator", is_active=True, new_password="short"
        )
    assert get_session().get(User, viewer.id).role == "user"


def test_update_role_and_password(ctx):
    viewer = ctx["viewer"]
    result = service.update_user(
        ctx["admin"], viewer.id, role="operator", is_active=True, new_password=GOOD_PASSWORD
    )
    assert result.notices == [("User viewer has been saved.", "success")]
    refreshed = get_session().get(User, viewer.id)
    assert refreshed.role == "operator"
    assert verify_password(refreshed, GOOD_PASSWORD)
    detail = get_session().query(AuditLog).filter_by(action="user.update").one().detail
    assert detail == "role user->operator; password reset; API tokens revoked"


def granted(user_id: int) -> list[str]:
    session = get_session()
    session.expire_all()
    return session.get(User, user_id).granted_zones


def test_zone_access_is_replaced(ctx):
    viewer = ctx["viewer"]
    service.set_zone_access(ctx["admin"], viewer.id, ["a.example", "b.example.", " "])
    assert granted(viewer.id) == ["a.example.", "b.example."]
    service.set_zone_access(ctx["admin"], viewer.id, ["b.example"])
    assert granted(viewer.id) == ["b.example."]


def test_delete(ctx):
    viewer_id = ctx["viewer"].id
    with pytest.raises(Conflict, match="your own account"):
        service.delete_user(ctx["admin"], ctx["admin"].id)
    service.delete_user(ctx["admin"], viewer_id)
    assert get_session().get(User, viewer_id) is None


def test_password_reset_revokes_api_tokens(ctx):
    from app.services import tokens

    viewer = ctx["viewer"]
    created = tokens.create_token(viewer, name="ci")
    get_session().commit()
    service.update_user(
        ctx["admin"], viewer.id, role="user", is_active=True, new_password=GOOD_PASSWORD
    )
    assert tokens.authenticate(created.value) is None
