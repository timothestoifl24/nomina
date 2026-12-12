"""First-launch setup wizard."""

from __future__ import annotations

import pytest
from conftest import csrf_from

from app import firstrun, runtime_settings
from app.cli import bootstrap_admin
from app.config import ROLE_ADMIN
from app.database import get_session
from app.models import AuditLog, User
from app.security import verify_password

TOKEN = "known-setup-token-for-tests"
PASSWORD = "a-long-admin-secret-42"


@pytest.fixture
def wizard_app(make_app):
    return make_app(SETUP_WIZARD="true", SETUP_TOKEN=TOKEN)


@pytest.fixture
def wizard(wizard_app):
    return wizard_app.test_client()


def submit_admin(client, **overrides):
    page = client.get("/setup/")
    data = {
        "csrf_token": csrf_from(page.data),
        "setup_token": TOKEN,
        "username": "Root",
        "email": "root@example.com",
        "display_name": "Root User",
        "password": PASSWORD,
        "password_confirm": PASSWORD,
    }
    data.update(overrides)
    return client.post("/setup/", data=data)


class TestRedirect:
    def test_every_page_goes_to_setup_while_empty(self, wizard):
        for path in ("/", "/zones/", "/auth/login", "/admin/users"):
            response = wizard.get(path)
            assert response.status_code == 302, path
            assert response.headers["Location"].endswith("/setup/"), path

    def test_health_endpoints_stay_open(self, wizard):
        assert wizard.get("/healthz").status_code == 200

    def test_static_files_stay_open(self, wizard):
        assert wizard.get("/static/css/app.css").status_code == 200

    def test_wizard_can_be_switched_off(self, make_app):
        client = make_app(SETUP_WIZARD="false").test_client()
        assert client.get("/auth/login").status_code == 200

    def test_sso_sign_in_stays_reachable(self, make_app):
        client = make_app(
            SETUP_WIZARD="true",
            LDAP_ENABLED="true",
            LDAP_URI="ldap://ldap.test",
            LDAP_BASE_DN="dc=example,dc=com",
        ).test_client()
        assert client.get("/auth/login").status_code == 200
        assert client.get("/").status_code == 302


class TestCreateAdmin:
    def test_page_renders(self, wizard):
        page = wizard.get("/setup/")
        assert page.status_code == 200
        assert b"Create your administrator" in page.data
        assert b"Setup token" in page.data

    def test_creates_admin_and_signs_in(self, wizard, wizard_app):
        response = submit_admin(wizard)
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/setup/instance")

        with wizard_app.app_context():
            user = get_session().query(User).one()
            assert user.username == "root"
            assert user.role == ROLE_ADMIN
            assert user.email == "root@example.com"
            assert verify_password(user, PASSWORD)
            assert (
                get_session().query(AuditLog).filter_by(action="setup.admin_created").count() == 1
            )

        # Signed in: the dashboard renders instead of redirecting.
        assert wizard.get("/setup/instance").status_code == 200

    def test_wrong_token_is_refused(self, wizard, wizard_app):
        response = submit_admin(wizard, setup_token="guess")
        assert response.status_code == 400
        assert b"setup token is not right" in response.data
        with wizard_app.app_context():
            assert get_session().query(User).count() == 0

    def test_missing_token_is_refused(self, wizard):
        assert submit_admin(wizard, setup_token="").status_code == 400

    def test_weak_password_is_refused(self, wizard):
        response = submit_admin(wizard, password="short", password_confirm="short")
        assert response.status_code == 400
        assert b"at least 12 characters" in response.data

    def test_mismatched_passwords_are_refused(self, wizard):
        response = submit_admin(wizard, password_confirm=PASSWORD + "x")
        assert response.status_code == 400
        assert b"do not match" in response.data

    def test_bad_username_is_refused(self, wizard):
        assert submit_admin(wizard, username="no spaces").status_code == 400

    def test_setup_is_gone_once_a_user_exists(self, wizard):
        submit_admin(wizard)
        assert wizard.get("/setup/").status_code == 404
        assert wizard.post("/setup/", data={}).status_code in (400, 404)

    def test_token_is_single_use(self, wizard, wizard_app):
        submit_admin(wizard)
        with wizard_app.app_context():
            assert not firstrun.verify_setup_token(TOKEN)


class TestInstanceStep:
    def test_saves_site_name_and_nameservers(self, wizard, wizard_app):
        submit_admin(wizard)
        page = wizard.get("/setup/instance")
        response = wizard.post(
            "/setup/instance",
            data={
                "csrf_token": csrf_from(page.data),
                "site_name": "Acme DNS",
                "nameservers": "ns1.acme.test\nns2.acme.test.",
            },
        )
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/setup/done")

        with wizard_app.test_request_context():
            assert runtime_settings.site_name() == "Acme DNS"
            assert runtime_settings.default_nameservers() == ["ns1.acme.test.", "ns2.acme.test."]

        done = wizard.get("/setup/done")
        assert b"all set" in done.data
        assert b"Acme DNS" in wizard.get("/").data

    def test_instance_step_needs_the_wizard_session(self, app, users, login):
        login("admin")
        client = app.test_client()
        # A different, unauthenticated client is sent to sign in.
        assert client.get("/setup/instance").status_code == 302


class TestBootstrapStillWorks:
    def test_env_password_skips_the_wizard(self, make_app):
        app = make_app(SETUP_WIZARD="true", BOOTSTRAP_ADMIN_PASSWORD="first-run-secret-value")
        bootstrap_admin(app)
        client = app.test_client()
        assert client.get("/auth/login").status_code == 200
        assert client.get("/setup/").status_code == 404

    def test_init_without_password_issues_a_token(self, wizard_app):
        bootstrap_admin(wizard_app)
        with wizard_app.app_context():
            assert firstrun.verify_setup_token(TOKEN)
