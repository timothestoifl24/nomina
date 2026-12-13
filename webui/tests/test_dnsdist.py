"""dnsdist health on the dashboard."""

from __future__ import annotations

import requests

from app import dnsdist

CONFIG = {"DNSDIST_API_URL": "http://dnsdist.test:8083", "DNSDIST_API_KEY": "k" * 16}


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def json(self):
        return self.payload


def test_not_configured_without_url_and_key():
    assert not dnsdist.is_configured({})
    assert not dnsdist.is_configured({"DNSDIST_API_URL": "http://x"})
    assert dnsdist.is_configured(CONFIG)


def test_reports_queries(monkeypatch):
    seen = {}

    def fake_get(url, headers, timeout):
        seen["url"], seen["key"] = url, headers["X-API-Key"]
        return FakeResponse([{"name": "queries", "type": "StatisticItem", "value": 42}])

    monkeypatch.setattr(dnsdist.requests, "get", fake_get)
    result = dnsdist.status(CONFIG)
    assert result.ok and result.queries == 42
    assert seen["url"].endswith("/api/v1/servers/localhost/statistics")
    assert seen["key"] == CONFIG["DNSDIST_API_KEY"]


def test_unreachable_is_down_not_an_error(monkeypatch):
    def fake_get(*args, **kwargs):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(dnsdist.requests, "get", fake_get)
    result = dnsdist.status(CONFIG)
    assert not result.ok
    assert "refused" in result.detail


def test_dashboard_lists_dnsdist(app, client, pdns, users, login, monkeypatch):
    monkeypatch.setattr(
        dnsdist.requests,
        "get",
        lambda *a, **k: FakeResponse([{"name": "queries", "value": 7}]),
    )
    app.config.update(CONFIG)
    login("admin")
    page = client.get("/").data
    assert b"dnsdist" in page
    assert b"All healthy" in page
