"""The Traffic pages: permissions, saving through validation, metrics."""

from __future__ import annotations

import json

import pytest
from conftest import csrf_from

from app import dnsdist_managed as dm
from app.database import get_session
from app.models import DnsdistBackend, DnsdistBlocklist, DnsdistPool, DnsdistRule


@pytest.fixture
def traffic_app(app, tmp_path, monkeypatch):
    """No dnsdist here: validation is skipped, the console unreachable."""
    app.config.update(
        DNSDIST_STATE_DIR=str(tmp_path),
        DNSDIST_BINARY="/nonexistent",
        DNSDIST_API_URL="http://dnsdist.test:8083",
        DNSDIST_API_KEY="k" * 16,
        DNSDIST_CONSOLE_KEY="",
        TLS_DIR=str(tmp_path / "tls"),
    )
    monkeypatch.setattr(
        "app.dnsdist.api_get",
        lambda config, path, timeout=5.0: (
            {"servers": [], "frontends": [], "statistics": []} if path.startswith("/api") else {}
        ),
    )
    with app.app_context():
        dm.seed_defaults(app.config)
    return app


def as_admin(client, login):
    login("admin")
    return csrf_from(client.get("/traffic/rules").data)


@pytest.mark.parametrize(
    "path",
    [
        "/traffic/",
        "/traffic/pools",
        "/traffic/rules",
        "/traffic/blocklists",
        "/traffic/protection",
        "/traffic/encrypted",
        "/traffic/logging",
        "/traffic/advanced",
    ],
)
def test_pages_render_for_operators(traffic_app, client, users, login, path):
    login("operator")
    response = client.get(path)
    assert response.status_code == 200, path
    assert b"Traffic" in response.data


def test_viewers_cannot_see_traffic(traffic_app, client, users, login):
    login("viewer")
    assert client.get("/traffic/").status_code == 403


def test_operators_cannot_change_anything(traffic_app, client, users, login):
    login("operator")
    token = csrf_from(client.get("/traffic/rules").data)
    response = client.post("/traffic/rules/save", data={"csrf_token": token, "action": "drop"})
    assert response.status_code == 403


def test_admin_adds_a_rule(traffic_app, client, users, login, tmp_path):
    token = as_admin(client, login)
    response = client.post(
        "/traffic/rules/save",
        data={
            "csrf_token": token,
            "direction": "query",
            "match_type_0": "qname_suffix",
            "match_value_0": "ads.test",
            "action": "nxdomain",
            "description": "no ads",
        },
    )
    assert response.status_code == 302
    with traffic_app.app_context():
        rule = get_session().query(DnsdistRule).one()
        assert rule.matches == [{"type": "qname_suffix", "value": "ads.test"}]
    managed = (tmp_path / "managed.lua").read_text()
    assert 's:add("ads.test")' in managed
    assert "RCodeAction(DNSRCode.NXDOMAIN)" in managed


def test_an_invalid_rule_is_not_saved(traffic_app, client, users, login):
    token = as_admin(client, login)
    client.post(
        "/traffic/rules/save",
        data={
            "csrf_token": token,
            "match_type_0": "client",
            "match_value_0": "not a network",
            "action": "drop",
        },
        follow_redirects=True,
    )
    with traffic_app.app_context():
        assert get_session().query(DnsdistRule).count() == 0


def test_backend_and_pool(traffic_app, client, users, login, tmp_path):
    token = as_admin(client, login)
    client.post(
        "/traffic/pools/save",
        data={
            "csrf_token": token,
            "name": "upstream",
            "policy": "firstAvailable",
            "cache_size": "100",
        },
    )
    client.post(
        "/traffic/backends/save",
        data={
            "csrf_token": token,
            "pool": "upstream",
            "address": "192.0.2.53:53",
            "health_mode": "auto",
            "transport": "plain",
            "tls_verify": "1",
        },
    )
    client.post(
        "/traffic/pools/save",
        data={
            "csrf_token": token,
            "original": "recursor",
            "name": "recursor",
            "policy": "leastOutstanding",
            "failover_pool": "upstream",
        },
    )
    with traffic_app.app_context():
        db = get_session()
        assert db.get(DnsdistPool, "recursor").failover_pool == "upstream"
        assert db.query(DnsdistBackend).one().address == "192.0.2.53:53"
    managed = (tmp_path / "managed.lua").read_text()
    assert 'PoolAction("upstream")' in managed
    assert 'pool="upstream"' in managed


def test_inline_blocklist(traffic_app, client, users, login, tmp_path):
    token = as_admin(client, login)
    client.post(
        "/traffic/blocklists/save",
        data={
            "csrf_token": token,
            "name": "ads",
            "kind": "block",
            "source": "inline",
            "entries": "ads.test\ntracker.test\n",
            "list_format": "domains",
            "action": "nxdomain",
        },
    )
    with traffic_app.app_context():
        item = get_session().query(DnsdistBlocklist).one()
        assert item.entry_count == 2
    assert (tmp_path / "blocklists" / f"{item.id}.cdb").exists()


def test_protection_settings(traffic_app, client, users, login):
    token = as_admin(client, login)
    client.post(
        "/traffic/protection",
        data={
            "csrf_token": token,
            "dyn_enabled": "1",
            "query_rate": "25",
            "window": "5",
            "duration": "120",
            "dyn_action": "refused",
            "exclude": "10.0.0.0/8",
            "ecs_v4": "24",
            "ecs_v6": "56",
        },
    )
    with traffic_app.app_context():
        settings = dm.load_settings()
    assert settings["dynblocks"]["query_rate"] == 25
    assert settings["dynblocks"]["action"] == "refused"
    assert settings["hardening"]["truncate_any_udp"] is False


def test_custom_lua_revisions(traffic_app, client, users, login, tmp_path):
    token = as_admin(client, login)
    client.post("/traffic/advanced", data={"csrf_token": token, "content": "setVerbose(true)"})
    assert (tmp_path / "managed.lua").read_text().rstrip().endswith("setVerbose(true)")


class TestMetrics:
    def test_needs_the_token(self, traffic_app, client):
        traffic_app.config["METRICS_TOKEN"] = "metrics-token-123"
        assert client.get("/metrics/dnsdist").status_code == 401
        assert (
            client.get("/metrics/dnsdist", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )

    def test_off_without_a_token(self, traffic_app, client):
        traffic_app.config["METRICS_TOKEN"] = ""
        assert (
            client.get("/metrics/dnsdist", headers={"Authorization": "Bearer "}).status_code == 401
        )

    def test_proxies_the_metrics(self, traffic_app, client, monkeypatch):
        traffic_app.config["METRICS_TOKEN"] = "metrics-token-123"

        class Response:
            text = "dnsdist_queries 7\n"

            def raise_for_status(self):
                pass

        seen = {}

        def fake_get(url, headers, timeout):
            seen["url"], seen["key"] = url, headers["X-API-Key"]
            return Response()

        monkeypatch.setattr("requests.get", fake_get)
        response = client.get(
            "/metrics/dnsdist", headers={"Authorization": "Bearer metrics-token-123"}
        )
        assert response.status_code == 200
        assert b"dnsdist_queries 7" in response.data
        assert seen == {"url": "http://dnsdist.test:8083/metrics", "key": "k" * 16}

    def test_unknown_target(self, traffic_app, client):
        traffic_app.config["METRICS_TOKEN"] = "metrics-token-123"
        headers = {"Authorization": "Bearer metrics-token-123"}
        assert client.get("/metrics/nope", headers=headers).status_code == 404


def test_dnscrypt_stamp_format():
    from app.views.traffic import _dnscrypt_stamp

    stamp = _dnscrypt_stamp("2.dnscrypt-cert.example.test", "192.0.2.1:8443", bytes(32))
    assert stamp.startswith("sdns://AQ")
    assert json.dumps(stamp)
