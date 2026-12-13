"""The REST API: tokens, roles, the resources, errors and the OpenAPI document."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from conftest import csrf_from

from app.database import get_session
from app.models import ApiToken, AuditLog, User, ZoneAccess, utcnow
from app.services import tokens as token_service

NS = ["ns1.example.com", "ns2.example.com"]
PROBLEM = "application/problem+json"


@pytest.fixture
def tokens(app, users):
    """A write token per role, and a read token for the operator."""
    values = {}
    with app.app_context():
        db = get_session()
        for name in ("admin", "operator", "viewer"):
            user = db.get(User, users[name])
            values[name] = token_service.create_token(user, name="t", scope="write").value
        operator = db.get(User, users["operator"])
        values["operator-read"] = token_service.create_token(operator, name="r").value
    return values


@pytest.fixture
def call(client, tokens):
    """call(who, method, url, **kwargs) with that user's bearer token."""

    def do(who, method, url, **kwargs):
        headers = kwargs.pop("headers", {})
        if who:
            headers["Authorization"] = f"Bearer {tokens[who]}"
        return client.open(url, method=method, headers=headers, **kwargs)

    return do


def audit_details(app, action):
    with app.app_context():
        return [
            entry.detail for entry in get_session().query(AuditLog).filter_by(action=action).all()
        ]


def make_user(app, username: str, role: str) -> int:
    """A user in ``app``'s own database (the users fixture fills another app's)."""
    from app.config import AUTH_LOCAL
    from app.security import hash_password

    with app.app_context():
        db = get_session()
        user = User(
            username=username,
            auth_source=AUTH_LOCAL,
            password_hash=hash_password(f"{username}-password-123"),
            role=role,
            is_active=True,
        )
        db.add(user)
        db.commit()
        return user.id


class TestAuthentication:
    def test_no_token_is_401_problem(self, client):
        response = client.get("/api/v1/zones")
        assert response.status_code == 401
        assert response.mimetype == PROBLEM
        assert response.json["status"] == 401
        assert response.headers["WWW-Authenticate"].startswith("Bearer")

    def test_unknown_token_is_401(self, client, tokens):
        response = client.get("/api/v1/zones", headers={"Authorization": "Bearer pda_" + "x" * 43})
        assert response.status_code == 401

    def test_other_schemes_are_refused(self, client, tokens):
        response = client.get(
            "/api/v1/zones", headers={"Authorization": f"Basic {tokens['admin']}"}
        )
        assert response.status_code == 401

    def test_valid_token_works_and_is_touched(self, app, call, pdns, tokens):
        assert call("admin", "GET", "/api/v1/zones").status_code == 200
        with app.app_context():
            token = (
                get_session()
                .query(ApiToken)
                .filter_by(token_hash=token_service.hash_token(tokens["admin"]))
                .one()
            )
            assert token.last_used_at is not None

    def test_revoked_token_is_401(self, app, call, tokens, users):
        with app.app_context():
            token = (
                get_session()
                .query(ApiToken)
                .filter_by(token_hash=token_service.hash_token(tokens["viewer"]))
                .one()
            )
            token_service.revoke_token(get_session().get(User, users["viewer"]), token.id)
        assert call("viewer", "GET", "/api/v1/system/info").status_code == 401

    def test_expired_token_is_401(self, app, call, tokens):
        with app.app_context():
            db = get_session()
            token = (
                db.query(ApiToken)
                .filter_by(token_hash=token_service.hash_token(tokens["viewer"]))
                .one()
            )
            token.expires_at = utcnow() - timedelta(seconds=1)
            db.commit()
        assert call("viewer", "GET", "/api/v1/system/info").status_code == 401

    def test_disabled_owner_is_401(self, app, call, users):
        with app.app_context():
            db = get_session()
            db.get(User, users["viewer"]).is_active = False
            db.commit()
        assert call("viewer", "GET", "/api/v1/system/info").status_code == 401

    def test_read_token_cannot_write(self, call, pdns):
        response = call("operator-read", "POST", "/api/v1/zones", json={"name": "x.test"})
        assert response.status_code == 403
        assert "read-only" in response.json["detail"]

    def test_bad_tokens_are_throttled(self, make_app):
        app = make_app(LOGIN_MAX_ATTEMPTS="3")
        client = app.test_client()
        bad = {"Authorization": "Bearer pda_" + "y" * 43}
        for _ in range(3):
            assert client.get("/api/v1/zones", headers=bad).status_code == 401
        response = client.get("/api/v1/zones", headers=bad)
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0

    def test_session_cookie_is_not_enough(self, client, login, users):
        login("admin")
        assert client.get("/").status_code == 200  # signed in for the HTML pages
        assert client.get("/api/v1/zones").status_code == 401

    def test_no_csrf_token_needed(self, call, pdns):
        response = call(
            "operator", "POST", "/api/v1/zones", json={"name": "csrf.test", "nameservers": NS}
        )
        assert response.status_code == 201

    def test_unknown_api_path_is_a_problem(self, call):
        response = call("admin", "GET", "/api/v1/nope")
        assert response.status_code == 404
        assert response.mimetype == PROBLEM

    def test_html_errors_stay_html(self, client):
        response = client.get("/no-such-page")
        assert response.status_code == 404
        assert response.mimetype == "text/html"


class TestSystem:
    def test_info_names_the_caller(self, call):
        body = call("operator-read", "GET", "/api/v1/system/info").json
        assert body["user"] == "operator"
        assert body["role"] == "operator"
        assert body["scope"] == "read"
        assert body["database_mode"] == "internal"

    def test_health(self, call, pdns):
        body = call("viewer", "GET", "/api/v1/system/health").json
        assert body["database"] is True


class TestZones:
    def test_operator_creates_a_zone(self, app, call, pdns):
        response = call(
            "operator", "POST", "/api/v1/zones", json={"name": "example.org", "nameservers": NS}
        )
        assert response.status_code == 201, response.json
        assert response.headers["Location"].endswith("/api/v1/zones/example.org")
        assert response.json["zone"]["name"] == "example.org."
        assert response.json["messages"]
        assert "example.org." in pdns.zones
        details = audit_details(app, "zone.create")
        assert details and "[via api pda_" in details[-1]

    def test_validation_errors_list_every_problem(self, call, pdns):
        response = call("operator", "POST", "/api/v1/zones", json={"name": "", "kind": "Native"})
        assert response.status_code == 400
        assert response.mimetype == PROBLEM
        assert "Enter a zone name." in response.json["errors"]

    def test_schema_errors_are_422(self, call, pdns):
        response = call("operator", "POST", "/api/v1/zones", json={"kind": "Bogus"})
        assert response.status_code == 422
        assert response.mimetype == PROBLEM
        assert "name" in response.json["errors"]
        assert "kind" in response.json["errors"]

    def test_user_cannot_create(self, call, pdns):
        response = call(
            "viewer", "POST", "/api/v1/zones", json={"name": "x.test", "nameservers": NS}
        )
        assert response.status_code == 403

    def test_user_sees_only_granted_zones(self, app, call, pdns, users):
        pdns.add_zone("mine.test.")
        pdns.add_zone("theirs.test.")
        with app.app_context():
            db = get_session()
            viewer = db.get(User, users["viewer"])
            viewer.zone_grants.append(ZoneAccess(zone="mine.test."))
            db.commit()
        names = [zone["name"] for zone in call("viewer", "GET", "/api/v1/zones").json]
        assert names == ["mine.test."]
        assert call("viewer", "GET", "/api/v1/zones/mine.test").status_code == 200
        assert call("viewer", "GET", "/api/v1/zones/theirs.test").status_code == 403

    def test_list_is_paged(self, call, pdns):
        for index in range(5):
            pdns.add_zone(f"z{index}.test.")
        response = call("admin", "GET", "/api/v1/zones?per_page=2&page=2")
        assert response.headers["X-Total-Count"] == "5"
        assert len(response.json) == 2

    def test_missing_zone_is_404(self, call, pdns):
        assert call("admin", "GET", "/api/v1/zones/absent.test").status_code == 404

    def test_delete_needs_the_name_again(self, call, pdns):
        pdns.add_zone("gone.test.")
        assert (
            call("operator", "DELETE", "/api/v1/zones/gone.test?confirm=other.test").status_code
            == 400
        )
        assert call("operator", "DELETE", "/api/v1/zones/gone.test").status_code == 422
        assert (
            call("operator", "DELETE", "/api/v1/zones/gone.test?confirm=gone.test").status_code
            == 200
        )
        assert "gone.test." not in pdns.zones

    def test_export_is_text(self, call, pdns):
        pdns.add_zone("export.test.")
        response = call("admin", "GET", "/api/v1/zones/export.test/export")
        assert response.status_code == 200
        assert response.mimetype == "text/plain"


class TestRecords:
    def test_replace_and_delete(self, call, pdns):
        pdns.add_zone("rec.test.")
        change = {
            "name": "www",
            "type": "A",
            "changetype": "REPLACE",
            "ttl": 300,
            "records": ["192.0.2.10"],
        }
        response = call(
            "operator", "PATCH", "/api/v1/zones/rec.test/records", json={"rrsets": [change]}
        )
        assert response.status_code == 200, response.json
        rrset = pdns.rrset("rec.test.", "www.rec.test.", "A")
        assert [record["content"] for record in rrset["records"]] == ["192.0.2.10"]

        records = call("operator", "GET", "/api/v1/zones/rec.test/records").json
        assert any(item["name"] == "www.rec.test." and item["type"] == "A" for item in records)

        delete = {"name": "www", "type": "A", "changetype": "DELETE"}
        call("operator", "PATCH", "/api/v1/zones/rec.test/records", json={"rrsets": [delete]})
        assert pdns.rrset("rec.test.", "www.rec.test.", "A") is None

    def test_invalid_content_names_the_change(self, call, pdns):
        pdns.add_zone("bad.test.")
        good = {"name": "a", "type": "A", "changetype": "REPLACE", "records": ["192.0.2.1"]}
        bad = {"name": "b", "type": "A", "changetype": "REPLACE", "records": ["not-an-ip"]}
        response = call(
            "operator", "PATCH", "/api/v1/zones/bad.test/records", json={"rrsets": [good, bad]}
        )
        assert response.status_code == 400
        assert response.json["errors"][0].startswith("rrsets[1] (b A)")

    def test_if_match_guards_against_lost_updates(self, call, pdns):
        pdns.add_zone("etag.test.")
        etag = call("operator", "GET", "/api/v1/zones/etag.test").headers["ETag"]
        change = {"name": "x", "type": "TXT", "changetype": "REPLACE", "records": ['"one"']}
        ok = call(
            "operator",
            "PATCH",
            "/api/v1/zones/etag.test/records",
            json={"rrsets": [change]},
            headers={"If-Match": etag},
        )
        assert ok.status_code == 200
        stale = call(
            "operator",
            "PATCH",
            "/api/v1/zones/etag.test/records",
            json={"rrsets": [change]},
            headers={"If-Match": etag},
        )
        assert stale.status_code == 412
        assert stale.headers["ETag"] != etag

    def test_viewer_needs_a_grant(self, call, pdns):
        pdns.add_zone("nogrant.test.")
        change = {"name": "x", "type": "A", "changetype": "REPLACE", "records": ["192.0.2.1"]}
        response = call(
            "viewer", "PATCH", "/api/v1/zones/nogrant.test/records", json={"rrsets": [change]}
        )
        assert response.status_code == 403


class TestDnssec:
    def test_operator_signs_a_zone(self, call, pdns):
        pdns.add_zone("signed.test.")
        response = call("operator", "POST", "/api/v1/zones/signed.test/dnssec")
        assert response.status_code == 200
        assert response.json["enabled"] is True
        assert (
            call("operator", "DELETE", "/api/v1/zones/signed.test/dnssec").json["enabled"] is False
        )

    def test_viewer_cannot(self, call, pdns):
        pdns.add_zone("v.test.")
        assert call("viewer", "GET", "/api/v1/zones/v.test/dnssec").status_code == 403


class TestForwarding:
    def test_unconfigured_is_503(self, call, pdns):
        response = call("operator", "GET", "/api/v1/forwarding")
        assert response.status_code == 503
        assert response.mimetype == PROBLEM

    def test_forward_zone_round_trip(self, forwarding_app, recursor, pdns):
        operator_id = make_user(forwarding_app, "operator", "operator")
        with forwarding_app.app_context():
            user = get_session().get(User, operator_id)
            value = token_service.create_token(user, name="f", scope="write").value
        client = forwarding_app.test_client()
        headers = {"Authorization": f"Bearer {value}"}
        response = client.put(
            "/api/v1/forwarding/zones/corp.example",
            json={"servers": ["10.0.0.53"]},
            headers=headers,
        )
        assert response.status_code == 200, response.json
        zone = client.get("/api/v1/forwarding/zones/corp.example", headers=headers).json
        assert zone["servers"] == ["10.0.0.53:53"]  # the recursor adds the port
        names = [
            item["name"] for item in client.get("/api/v1/forwarding", headers=headers).json["zones"]
        ]
        assert "corp.example." in names
        assert (
            client.delete("/api/v1/forwarding/zones/corp.example", headers=headers).status_code
            == 200
        )


class TestAdmin:
    def test_only_admins_manage_users(self, call):
        assert call("operator", "GET", "/api/v1/users").status_code == 403
        users = call("admin", "GET", "/api/v1/users").json
        assert {user["username"] for user in users} >= {"admin", "operator", "viewer"}
        assert all("password" not in user and "password_hash" not in user for user in users)

    def test_create_and_grant(self, call, pdns):
        pdns.add_zone("grant.test.")
        response = call(
            "admin",
            "POST",
            "/api/v1/users",
            json={"username": "newbie", "password": "a-long-enough-secret-1", "role": "user"},
        )
        assert response.status_code == 201, response.json
        user_id = response.json["id"]
        grant = call(
            "admin", "PUT", f"/api/v1/users/{user_id}/zones", json={"zones": ["grant.test."]}
        )
        assert grant.status_code == 200, grant.json
        assert call("admin", "GET", f"/api/v1/users/{user_id}").json["granted_zones"] == [
            "grant.test."
        ]

    def test_audit_is_paged_and_filtered(self, call, pdns):
        call("operator", "POST", "/api/v1/zones", json={"name": "audited.test", "nameservers": NS})
        response = call("admin", "GET", "/api/v1/audit?action=zone.create&per_page=1")
        assert response.status_code == 200
        assert response.headers["X-Total-Count"] == "1"
        assert response.json[0]["target"] == "audited.test."
        assert call("operator", "GET", "/api/v1/audit").status_code == 403


class TestTokens:
    def test_create_list_and_revoke_own(self, client, call):
        created = call(
            "viewer", "POST", "/api/v1/tokens", json={"name": "ci", "scope": "read", "days": 7}
        )
        assert created.status_code == 201
        value = created.json["token"]
        assert value.startswith("pda_") and created.json["prefix"] == value[:12]
        listed = call("viewer", "GET", "/api/v1/tokens").json
        assert all("token" not in item and "token_hash" not in item for item in listed)
        assert (
            client.get(
                "/api/v1/system/info", headers={"Authorization": f"Bearer {value}"}
            ).status_code
            == 200
        )
        assert call("viewer", "DELETE", f"/api/v1/tokens/{created.json['id']}").status_code == 200
        assert (
            client.get(
                "/api/v1/system/info", headers={"Authorization": f"Bearer {value}"}
            ).status_code
            == 401
        )

    def test_someone_elses_token_is_404(self, call):
        mine = call("operator", "POST", "/api/v1/tokens", json={"name": "x"}).json
        assert call("viewer", "DELETE", f"/api/v1/tokens/{mine['id']}").status_code == 404
        assert call("admin", "DELETE", f"/api/v1/tokens/{mine['id']}").status_code == 200

    def test_all_is_for_admins(self, call):
        assert call("viewer", "GET", "/api/v1/tokens?all=true").status_code == 403
        owners = {item["owner"] for item in call("admin", "GET", "/api/v1/tokens?all=true").json}
        assert owners >= {"admin", "operator", "viewer"}

    def test_lifetime_is_capped(self, make_app):
        app = make_app(API_TOKEN_MAX_DAYS="30")
        viewer_id = make_user(app, "viewer", "user")
        with app.app_context():
            user = get_session().get(User, viewer_id)
            with pytest.raises(token_service.ValidationError):
                token_service.create_token(user, name="long", days=31)
            token = token_service.create_token(user, name="default").token
            assert timedelta(days=29) < token.expires_at.replace(tzinfo=None) - utcnow().replace(
                tzinfo=None
            )

    def test_only_the_hash_is_stored(self, app, tokens):
        with app.app_context():
            stored = [row.token_hash for row in get_session().query(ApiToken)]
        assert tokens["admin"] not in stored
        assert token_service.hash_token(tokens["admin"]) in stored


class TestProfileTokens:
    def test_create_shows_the_value_once(self, client, login, token, users):
        login("viewer")
        response = client.post(
            "/profile/tokens",
            data={"name": "laptop", "scope": "read", "csrf_token": token("/profile/")},
        )
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        html = response.get_data(as_text=True)
        assert 'value="pda_' in html
        again = client.get("/profile/tokens").get_data(as_text=True)
        assert "laptop" in again
        assert 'value="pda_' not in again

    def test_tokens_have_their_own_page(self, client, login, users):
        login("viewer")
        profile = client.get("/profile/").get_data(as_text=True)
        assert 'href="/profile/tokens"' in profile
        assert 'id="token_name"' not in profile
        assert 'id="token_name"' in client.get("/profile/tokens").get_data(as_text=True)

    def test_tokens_page_is_gone_without_the_api(self, make_app):
        from app.config import AUTH_LOCAL, ROLE_USER
        from app.security import hash_password

        app = make_app(API_ENABLED="false")
        with app.app_context():
            session = get_session()
            session.add(
                User(
                    username="viewer",
                    auth_source=AUTH_LOCAL,
                    password_hash=hash_password("viewer-password-123"),
                    role=ROLE_USER,
                    is_active=True,
                )
            )
            session.commit()
        client = app.test_client()
        page = client.get("/auth/login")
        client.post(
            "/auth/login",
            data={
                "username": "viewer",
                "password": "viewer-password-123",
                "csrf_token": csrf_from(page.data),
            },
        )
        assert client.get("/profile/tokens").status_code == 404
        assert "/profile/tokens" not in client.get("/profile/").get_data(as_text=True)

    def test_revoke(self, app, client, login, token, users):
        login("viewer")
        client.post("/profile/tokens", data={"name": "old", "csrf_token": token("/profile/tokens")})
        with app.app_context():
            token_id = get_session().query(ApiToken).filter_by(name="old").one().id
        response = client.post(
            f"/profile/tokens/{token_id}/revoke", data={"csrf_token": token("/profile/tokens")}
        )
        assert response.headers["Location"].endswith("/profile/tokens")
        with app.app_context():
            assert get_session().get(ApiToken, token_id).revoked_at is not None


class TestBootstrapToken:
    VALUE = "pda_" + "b" * 40

    def test_created_for_the_first_admin_once(self, make_app):
        app = make_app(API_BOOTSTRAP_TOKEN=self.VALUE)
        make_user(app, "admin", "admin")
        with app.app_context():
            assert token_service.bootstrap(app.config) is True
            assert token_service.bootstrap(app.config) is False
        response = app.test_client().get(
            "/api/v1/system/info", headers={"Authorization": f"Bearer {self.VALUE}"}
        )
        assert response.json["user"] == "admin"
        assert response.json["scope"] == "write"

    def test_waits_for_an_administrator(self, make_app):
        app = make_app(API_BOOTSTRAP_TOKEN=self.VALUE)
        with app.app_context():
            assert token_service.bootstrap(app.config) is False

    def test_format_is_checked(self, monkeypatch):
        from app.config import ConfigError, api_bootstrap_token

        monkeypatch.setenv("API_BOOTSTRAP_TOKEN", "short")
        with pytest.raises(ConfigError):
            api_bootstrap_token()


class TestSwitches:
    def test_api_disabled(self, make_app):
        app = make_app(API_ENABLED="false")
        client = app.test_client()
        assert client.get("/api/v1/system/info").status_code == 404
        assert client.get("/api/docs").status_code == 404

    def test_docs_disabled_keeps_the_api(self, make_app):
        app = make_app(API_DOCS_ENABLED="false")
        client = app.test_client()
        assert client.get("/api/docs").status_code == 404
        assert client.get("/api/v1/openapi.json").status_code == 404
        assert client.get("/api/v1/system/info").status_code == 401


class TestOpenApi:
    def test_spec_is_valid_openapi_31(self, client):
        from openapi_spec_validator import validate

        spec = client.get("/api/v1/openapi.json").json
        validate(spec)
        assert spec["openapi"] == "3.1.0"
        assert spec["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"

    def test_every_route_is_documented(self, app, client):
        documented = set(client.get("/api/v1/openapi.json").json["paths"])
        for rule in app.url_map.iter_rules():
            path = str(rule)
            if not path.startswith("/api/v1/") or path == "/api/v1/openapi.json":
                continue
            openapi_path = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", path)
            assert openapi_path in documented, path

    def test_docs_page_uses_only_local_assets(self, client):
        html = client.get("/api/docs").get_data(as_text=True)
        assert "/static/vendor/swagger-ui/swagger-ui-bundle.js" in html
        assert "/static/js/api-docs.js" in html
        assert "<script>" not in html  # no inline script under the CSP
        assert not re.search(r'(src|href)="https?://', html)

    def test_cli_prints_the_same_document(self, app, capsys, monkeypatch):
        import json

        from app import cli

        assert cli.main(["openapi"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert (
            printed["paths"].keys()
            == app.test_client().get("/api/v1/openapi.json").json["paths"].keys()
        )
