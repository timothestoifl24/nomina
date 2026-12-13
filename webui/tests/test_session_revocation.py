"""A copied session cookie stops working after logout or a password change.

Sessions are signed cookies, so without a server-side version a cookie copied
before sign-out stays valid until it expires.
"""

from __future__ import annotations

import pytest
from conftest import csrf_from


@pytest.fixture
def sign_in(app):
    """A fresh client signed in as ``username``."""

    def do(username: str, password: str | None = None):
        client = app.test_client()
        token = csrf_from(client.get("/auth/login").data)
        response = client.post(
            "/auth/login",
            data={
                "username": username,
                "password": password or f"{username}-password-123",
                "csrf_token": token,
            },
        )
        assert response.status_code == 302
        assert client.get("/").status_code == 200
        return client

    return do


def replay(app, cookie_value: str):
    """A new client carrying a copied session cookie."""
    thief = app.test_client()
    thief.set_cookie(app.config["SESSION_COOKIE_NAME"], cookie_value)
    return thief


def cookie_of(app, client) -> str:
    return client.get_cookie(app.config["SESSION_COOKIE_NAME"]).value


def signed_in(client) -> bool:
    return client.get("/").status_code == 200


def test_copied_cookie_dies_on_logout(app, users, sign_in):
    victim = sign_in("viewer")
    stolen = cookie_of(app, victim)
    assert signed_in(replay(app, stolen))

    victim.post("/auth/logout", data={"csrf_token": csrf_from(victim.get("/profile/").data)})

    assert not signed_in(replay(app, stolen))


def test_password_change_ends_other_sessions_but_not_this_one(app, users, sign_in):
    victim = sign_in("viewer")
    other_device = sign_in("viewer")

    response = victim.post(
        "/profile/password",
        data={
            "csrf_token": csrf_from(victim.get("/profile/").data),
            "current_password": "viewer-password-123",
            "new_password": "a-brand-new-passphrase-9",
            "confirm_password": "a-brand-new-passphrase-9",
        },
    )
    assert response.status_code == 302

    assert signed_in(victim)
    assert not signed_in(other_device)


def test_admin_reset_ends_the_users_sessions(app, users, sign_in):
    victim = sign_in("viewer")
    admin = sign_in("admin")

    admin.post(
        f"/admin/users/{users['viewer']}",
        data={
            "csrf_token": csrf_from(admin.get(f"/admin/users/{users['viewer']}").data),
            "role": "user",
            "is_active": "on",
            "new_password": "reset-by-the-admin-77",
        },
    )

    assert not signed_in(victim)
    assert signed_in(admin)
    assert signed_in(sign_in("viewer", "reset-by-the-admin-77"))


def test_admin_resetting_own_password_stays_signed_in(app, users, sign_in):
    admin = sign_in("admin")
    elsewhere = sign_in("admin")

    admin.post(
        f"/admin/users/{users['admin']}",
        data={
            "csrf_token": csrf_from(admin.get(f"/admin/users/{users['admin']}").data),
            "role": "admin",
            "is_active": "on",
            "new_password": "my-own-new-passphrase-5",
        },
    )

    assert signed_in(admin)
    assert not signed_in(elsewhere)


def test_unrelated_edit_keeps_sessions(app, users, sign_in):
    victim = sign_in("viewer")
    admin = sign_in("admin")

    admin.post(
        f"/admin/users/{users['viewer']}",
        data={
            "csrf_token": csrf_from(admin.get(f"/admin/users/{users['viewer']}").data),
            "role": "user",
            "is_active": "on",
            "display_name": "Viewer Person",
        },
    )

    assert signed_in(victim)


def test_racing_invalidations_never_reuse_a_version(app, users, monkeypatch):
    """A password change and an admin reset that both loaded version N.

    The first keeps its browser at N+1; the second must move past that, or the
    first one's cookie survives the reset.
    """
    from app.database import new_session
    from app.models import User
    from app.security import invalidate_sessions

    with app.app_context():
        # Two requests, each with its own session, both reading the user now.
        change = new_session()
        reset = new_session()
        stale_a = change.get(User, users["viewer"])
        stale_b = reset.get(User, users["viewer"])
        start = stale_a.session_version
        assert stale_b.session_version == start

        import app.security as security

        for db, user in ((change, stale_a), (reset, stale_b)):
            monkeypatch.setattr(security, "get_session", lambda db=db: db)
            invalidate_sessions(user)
            db.commit()

        assert stale_a.session_version == start + 1
        assert stale_b.session_version == start + 2
        check = new_session()
        assert check.get(User, users["viewer"]).session_version == start + 2
        for db in (change, reset, check):
            db.close()
