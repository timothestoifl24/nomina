"""The sign-in throttle: shared across workers, per-address, thread-safe."""

from __future__ import annotations

import threading

from conftest import csrf_from

from app.database import get_session
from app.models import LoginFailure
from app.security import (
    ANY_USER,
    DatabaseThrottleStore,
    LoginThrottle,
    MemoryThrottleStore,
)


def attempt(client, username, password="wrong-password-xx"):
    token = csrf_from(client.get("/auth/login").data)
    return client.post(
        "/auth/login",
        data={"username": username, "password": password, "csrf_token": token},
    )


def add_admin(app):
    from app.config import AUTH_LOCAL, ROLE_ADMIN
    from app.models import User
    from app.security import hash_password

    with app.app_context():
        get_session().add(
            User(
                username="admin",
                auth_source=AUTH_LOCAL,
                password_hash=hash_password("admin-password-123"),
                role=ROLE_ADMIN,
                is_active=True,
            )
        )
        get_session().commit()


def test_two_workers_share_one_count(app):
    """Separate throttle objects (one per gunicorn worker) see the same rows."""
    with app.app_context():
        worker_a = LoginThrottle(3, 60, store=DatabaseThrottleStore())
        worker_b = LoginThrottle(3, 60, store=DatabaseThrottleStore())
        worker_a.record_failure("bob", "10.0.0.1")
        worker_b.record_failure("bob", "10.0.0.1")
        assert worker_a.is_locked("bob", "10.0.0.1") == 0
        worker_a.record_failure("bob", "10.0.0.1")
        assert worker_b.is_locked("bob", "10.0.0.1") > 0
        worker_b.reset("bob", "10.0.0.1")
        assert worker_a.is_locked("bob", "10.0.0.1") == 0


def test_usernames_are_not_stored(app, users):
    client = app.test_client()
    attempt(client, "MySecretPassw0rd!")
    with app.app_context():
        keys = [row.key for row in get_session().query(LoginFailure)]
    assert keys
    assert all("MySecretPassw0rd" not in key and len(key) == 64 for key in keys)


def test_spraying_many_usernames_is_locked_out(make_app):
    app = make_app(LOGIN_MAX_ATTEMPTS="10", LOGIN_MAX_ATTEMPTS_PER_IP="3")
    add_admin(app)
    client = app.test_client()
    for name in ("alice", "bob", "carol"):
        assert attempt(client, name).status_code == 401
    response = attempt(client, "dave")
    assert response.status_code == 429
    # Even the right password for a real account waits out the lockout.
    assert attempt(client, "admin", "admin-password-123").status_code == 429


def test_success_does_not_clear_the_address_budget(make_app):
    app = make_app(LOGIN_MAX_ATTEMPTS="10", LOGIN_MAX_ATTEMPTS_PER_IP="3")
    add_admin(app)
    client = app.test_client()
    attempt(client, "alice")
    attempt(client, "bob")
    assert attempt(app.test_client(), "admin", "admin-password-123").status_code == 302
    attempt(client, "carol")
    assert attempt(client, "dave").status_code == 429


def test_address_budget_can_be_turned_off(make_app):
    app = make_app(LOGIN_MAX_ATTEMPTS="10", LOGIN_MAX_ATTEMPTS_PER_IP="0")
    client = app.test_client()
    for index in range(15):
        assert attempt(client, f"user{index}").status_code == 401


def test_memory_store_counts_exactly_under_threads():
    throttle = LoginThrottle(max_attempts=10_000, lockout_seconds=60)
    workers = [
        threading.Thread(
            target=lambda: [throttle.record_failure("bob", "10.0.0.1") for _ in range(200)]
        )
        for _ in range(8)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert throttle.store.get(throttle._key("bob", "10.0.0.1"))[0] == 1600


def test_memory_store_is_bounded():
    store = MemoryThrottleStore()
    store.MAX_ENTRIES = 50
    throttle = LoginThrottle(5, 60, store=store)
    for index in range(200):
        throttle.record_failure(f"user{index}", "10.0.0.1")
    assert len(store._failures) <= 50


def test_any_user_key_cannot_collide_with_a_real_username():
    """Usernames are validated; none can contain a NUL byte."""
    assert "\x00" in ANY_USER
