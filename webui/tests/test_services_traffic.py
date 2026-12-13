"""The traffic (dnsdist) service, called directly with no request.

No dnsdist runs here, so validation with ``dnsdist --check-config`` is
skipped and the console is unreachable -- the same setup as test_traffic.py.
"""

from __future__ import annotations

import pytest

from app import dnsdist_managed as dm
from app.database import get_session
from app.models import (
    AuditLog,
    DnsdistBackend,
    DnsdistBlocklist,
    DnsdistPool,
    DnsdistRule,
    User,
)
from app.services import traffic as service
from app.services.errors import (
    ConfigError,
    Conflict,
    NotFound,
    PermissionDenied,
    UpstreamError,
    ValidationError,
)


@pytest.fixture
def ctx(app, users, tmp_path, monkeypatch):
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
        session = get_session()
        yield {name: session.get(User, user_id) for name, user_id in users.items()}


def test_operators_read_but_do_not_write(ctx):
    operator = ctx["operator"]
    assert service.overview(operator).error == ""
    assert service.pools(operator).pools
    with pytest.raises(PermissionDenied):
        service.save_pool(operator, name="upstream")
    with pytest.raises(PermissionDenied):
        service.overview(ctx["viewer"])


def test_save_pool_applies_and_audits(ctx, tmp_path):
    result = service.save_pool(ctx["admin"], name="upstream", policy="bogus", via="api")
    pool = get_session().get(DnsdistPool, "upstream")
    assert pool.policy == "leastOutstanding"
    assert result.notices[0][1] == "warning"  # saved, but dnsdist is not running here
    assert result.notices[0][0].startswith("Saved. ")
    assert (tmp_path / "managed.lua").exists()
    entry = get_session().query(AuditLog).filter_by(action="traffic.pool_save").one()
    assert entry.detail == "policy=leastOutstanding [via api]"


def test_pool_names_are_checked(ctx):
    with pytest.raises(ConfigError, match="not a valid pool name"):
        service.save_pool(ctx["admin"], name="no spaces")
    service.save_pool(ctx["admin"], name="upstream")
    with pytest.raises(Conflict, match="already exists"):
        service.save_pool(ctx["admin"], name="upstream")


def test_builtin_pools_stay(ctx):
    builtin = get_session().query(DnsdistPool).filter_by(builtin=True).first()
    with pytest.raises(Conflict):
        service.delete_pool(ctx["admin"], builtin.name)
    with pytest.raises(NotFound):
        service.delete_pool(ctx["admin"], "nope")


def test_a_rejected_change_is_rolled_back(ctx, monkeypatch):
    monkeypatch.setattr(dm, "apply", lambda config: dm.ApplyResult(False, "syntax error"))
    with pytest.raises(ConfigError) as caught:
        service.save_rule(ctx["admin"], matches=[], action="drop", description="all")
    assert str(caught.value) == "Not saved: syntax error"
    assert get_session().query(DnsdistRule).count() == 0


def test_rules_need_a_known_action_and_reorder(ctx):
    admin = ctx["admin"]
    with pytest.raises(ValidationError, match="Choose an action."):
        service.save_rule(admin, matches=[], action="explode")
    service.save_rule(admin, matches=[], action="drop", description="first")
    service.save_rule(admin, matches=[], action="drop", description="second")
    second = get_session().query(DnsdistRule).filter_by(description="second").one()
    service.rule_op(admin, second.id, "up")
    ordered = service.rules(admin).query_rules
    assert [rule.description for rule in ordered] == ["second", "first"]
    with pytest.raises(NotFound):
        service.rule_op(admin, second.id, "sideways")


def test_backend_needs_a_pool_and_an_address(ctx):
    admin = ctx["admin"]
    with pytest.raises(ValidationError, match="Choose a pool."):
        service.save_backend(admin, pool="nope", address="192.0.2.1")
    pool = get_session().query(DnsdistPool).first().name
    with pytest.raises(ConfigError):
        service.save_backend(admin, pool=pool, address="not an address")
    service.save_backend(admin, pool=pool, address="192.0.2.1:53", enabled=False)
    backend = service.pools(admin).backends[-1]
    assert backend.enabled is True  # a new backend always starts enabled
    service.backend_op(admin, backend.id, "toggle")
    assert backend.enabled is False


def test_blocklists(ctx, tmp_path):
    admin = ctx["admin"]
    with pytest.raises(ValidationError, match="Give the list a name."):
        service.save_blocklist(admin, name="")
    with pytest.raises(ValidationError, match="must start with https://"):
        service.save_blocklist(admin, name="remote", source="url", url="ftp://x")
    service.save_blocklist(admin, name="ads", entries="ads.test\ntracker.test\n")
    item = get_session().query(DnsdistBlocklist).one()
    assert item.entry_count == 2
    cdb = tmp_path / "blocklists" / f"{item.id}.cdb"
    assert cdb.exists()

    result = service.blocklist_op(admin, item.id, "refresh")
    assert result.notices[0][0].startswith("ads: 2 names.")
    service.blocklist_op(admin, item.id, "delete")
    assert not cdb.exists()


def test_protection_keeps_limits_not_given(ctx):
    before = dm.load_settings()["dynblocks"]
    service.save_protection(
        ctx["admin"], dyn_enabled=True, limits={"query_rate": 25}, dyn_action="nonsense"
    )
    after = dm.load_settings()["dynblocks"]
    assert after["query_rate"] == 25
    assert after["window"] == before["window"]
    assert after["action"] == "drop"


def test_logging_sample_is_clamped(ctx):
    service.save_logging(ctx["admin"], sample=500, identity="")
    logging = dm.load_settings()["logging"]
    assert logging["sample"] == 100
    assert logging["identity"] == "powerdns"


def test_console_failures(ctx):
    operator = ctx["operator"]
    with pytest.raises(ValidationError):
        service.console_view(operator, "search", "bad query!")
    with pytest.raises(NotFound):
        service.console_view(operator, "nothing")
    with pytest.raises(UpstreamError):
        service.console_view(operator, "clients")
    with pytest.raises(ConfigError, match="is not a network"):
        service.add_dynblock(ctx["admin"], "nonsense")


def test_acme_renewal_needs_acme(ctx, monkeypatch, tmp_path):
    monkeypatch.delenv("ACME_DOMAINS", raising=False)
    with pytest.raises(Conflict) as caught:
        service.request_acme_renewal(ctx["admin"])
    assert caught.value.category == "warning"

    monkeypatch.setenv("ACME_DOMAINS", "dns.example.test")
    (tmp_path / "tls").mkdir()
    service.request_acme_renewal(ctx["admin"])
    assert (tmp_path / "tls" / "renew-now").exists()


def test_lua_revisions(ctx, tmp_path):
    admin = ctx["admin"]
    service.save_lua(admin, "setVerbose(true)", note="first")
    service.save_lua(admin, "-- nothing")
    first = service.advanced(admin).revisions[-1]
    assert first.author == "admin"
    service.restore_lua(admin, first.id)
    page = service.advanced(admin)
    assert page.current == "setVerbose(true)"
    assert page.revisions[0].note == f"restored revision {first.id}"
    with pytest.raises(NotFound):
        service.restore_lua(admin, 9999)


def test_renaming_a_pool_moves_everything_that_names_it(ctx):
    admin = ctx["admin"]
    service.save_pool(admin, name="upstream")
    service.save_pool(admin, name="spare", failover_pool="upstream")
    service.save_backend(admin, pool="upstream", address="192.0.2.1")
    service.save_rule(admin, matches=[], action="pool", action_value="upstream", description="x")

    service.save_pool(admin, name="primary", original="upstream", policy="roundrobin")

    db = get_session()
    assert db.get(DnsdistPool, "upstream") is None
    assert db.get(DnsdistPool, "primary").policy == "roundrobin"
    assert db.get(DnsdistPool, "spare").failover_pool == "primary"
    assert [b.pool for b in db.query(DnsdistBackend)] == ["primary"]
    assert db.query(DnsdistRule).one().action_value == "primary"


def test_a_pool_cannot_be_renamed_onto_another_or_a_builtin(ctx):
    admin = ctx["admin"]
    service.save_pool(admin, name="one")
    service.save_pool(admin, name="two")
    with pytest.raises(Conflict, match="already exists"):
        service.save_pool(admin, name="two", original="one")
    builtin = get_session().query(DnsdistPool).filter_by(builtin=True).first().name
    with pytest.raises(Conflict, match="built-in"):
        service.save_pool(admin, name="renamed", original=builtin)
    assert get_session().get(DnsdistPool, builtin) is not None


def test_changes_are_serialized_across_workers(ctx, monkeypatch):
    """On PostgreSQL every change takes the advisory lock before it reads anything."""
    statements = []
    db = get_session()
    monkeypatch.setattr(db.get_bind().dialect, "name", "postgresql")
    monkeypatch.setattr(
        db, "execute", lambda stmt, params=None: statements.append((str(stmt), params))
    )
    service._serialize()
    assert statements == [("SELECT pg_advisory_xact_lock(:key)", {"key": service._CONFIG_LOCK_KEY})]


def test_a_list_is_downloaded_before_the_lock_and_before_any_row_is_written(ctx, monkeypatch):
    """A stalled remote list server must not hold up every other change, nor
    sit on a row lock that another change then waits for."""
    order = []
    db = get_session()

    def download(url):
        order.append(("download", db.query(DnsdistBlocklist).count(), bool(db.new)))
        return "ads.example\n"

    monkeypatch.setattr(service, "_download_blocklist", download)
    monkeypatch.setattr(service, "_serialize", lambda: order.append("lock"))
    service.save_blocklist(
        ctx["admin"], name="remote", source="url", url="https://lists.example/names.txt"
    )
    assert order == [("download", 0, False), "lock"]
    item = db.query(DnsdistBlocklist).filter_by(name="remote").one()
    assert item.entry_count == 1 and item.last_error == "" and item.last_fetched_at

    order.clear()
    monkeypatch.setattr(service, "_fetch_blocklist", lambda item: order.append("fetch") or 3)
    service.blocklist_op(ctx["admin"], item.id, "refresh")
    assert order == ["fetch"]  # a refresh renders nothing, so it takes no lock


def test_a_failed_download_saves_nothing(ctx, monkeypatch):
    def download(url):
        raise ValueError("no route")

    monkeypatch.setattr(service, "_download_blocklist", download)
    with pytest.raises(UpstreamError, match="no route"):
        service.save_blocklist(
            ctx["admin"], name="remote", source="url", url="https://lists.example/x"
        )
    assert get_session().query(DnsdistBlocklist).count() == 0


def test_a_rename_follows_references_written_with_spaces(ctx):
    admin = ctx["admin"]
    service.save_pool(admin, name="upstream")
    service.save_rule(admin, matches=[], action="pool", action_value=" upstream ", description="x")
    service.save_pool(admin, name="primary", original="upstream")
    assert get_session().query(DnsdistRule).one().action_value == "primary"
