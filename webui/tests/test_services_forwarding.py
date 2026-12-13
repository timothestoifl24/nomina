"""The forwarding service, called directly with no request."""

from __future__ import annotations

import pytest

from app.database import get_session
from app.models import AuditLog, User
from app.pdns import PdnsError
from app.services import forwarding as service
from app.services import zones as zone_service
from app.services.errors import NotFound, PermissionDenied, UpstreamError, ValidationError

LOCAL_TARGET = "172.29.0.10:53"


@pytest.fixture
def app(forwarding_app):
    """The shared fixtures (``users``) work on the app with a recursor."""
    return forwarding_app


@pytest.fixture
def ctx(forwarding_app, users, pdns, recursor):
    with forwarding_app.app_context():
        session = get_session()
        people = {name: session.get(User, user_id) for name, user_id in users.items()}
        yield (
            people,
            recursor.client_factory(forwarding_app.config),
            pdns.client_factory(forwarding_app.config),
        )


def test_save_validates_everything_at_once(ctx):
    people, recursor_client, _ = ctx
    with pytest.raises(ValidationError) as caught:
        service.save_forward_zone(people["operator"], recursor_client, name="", servers="not an ip")
    assert len(caught.value.messages) == 2


def test_save_and_rename(ctx, recursor):
    people, recursor_client, _ = ctx
    service.save_forward_zone(
        people["operator"], recursor_client, name="corp.example", servers="10.0.0.1"
    )
    assert recursor.forwarded["corp.example."] == ["10.0.0.1:53"]

    result = service.save_forward_zone(
        people["operator"],
        recursor_client,
        name="lan.example",
        servers="10.0.0.2:5353",
        original_name="corp.example.",
        via="api",
    )
    assert "corp.example." not in recursor.forwarded
    assert recursor.forwarded["lan.example."] == ["10.0.0.2:5353"]
    assert result.notices == [("lan.example. saved.", "success")]
    entry = get_session().query(AuditLog).filter_by(action="forwarding.save").all()[-1]
    assert entry.detail.endswith("[via api]")


def test_a_failed_rename_keeps_the_working_rule(ctx, recursor, monkeypatch):
    people, recursor_client, _ = ctx
    service.save_forward_zone(
        people["operator"], recursor_client, name="corp.example", servers="10.0.0.1"
    )

    def refuse(*args, **kwargs):
        raise PdnsError("Unprocessable Entity: name rejected", 422)

    monkeypatch.setattr(recursor_client, "save_forward_zone", refuse)
    with pytest.raises(UpstreamError):
        service.save_forward_zone(
            people["operator"],
            recursor_client,
            name="lan.example",
            servers="10.0.0.2",
            original_name="corp.example.",
        )
    # The rule that was working before is still working.
    assert recursor.forwarded == {"corp.example.": ["10.0.0.1:53"]}


def test_viewers_cannot_forward(ctx):
    people, recursor_client, _ = ctx
    with pytest.raises(PermissionDenied):
        service.save_global_forwarders(people["viewer"], recursor_client, "9.9.9.9")


def test_global_forwarders_set_and_clear(ctx, recursor):
    people, recursor_client, _ = ctx
    service.save_global_forwarders(people["operator"], recursor_client, "9.9.9.9")
    assert recursor.forwarded["."] == ["9.9.9.9:53"]
    result = service.save_global_forwarders(people["operator"], recursor_client, "  ")
    assert "." not in recursor.forwarded
    assert result.notices[0][0].startswith("Global forwarders cleared.")


def test_a_missing_zone_is_a_warning(ctx):
    people, recursor_client, _ = ctx
    with pytest.raises(NotFound) as caught:
        service.get_forward_zone(people["operator"], recursor_client, "nowhere.example.")
    assert caught.value.category == "warning"


def test_an_unreachable_recursor_is_an_upstream_error(ctx, recursor):
    people, recursor_client, _ = ctx
    recursor.unreachable = True
    with pytest.raises(UpstreamError):
        service.delete_forward_zone(people["operator"], recursor_client, "corp.example.")


def test_resync_forwards_local_zones(ctx, recursor, pdns):
    people, recursor_client, pdns_client = ctx
    pdns.add_zone("example.org")
    result = service.resync(people["operator"], recursor_client, pdns_client)
    assert recursor.forwarded["example.org."] == [LOCAL_TARGET]
    assert result.summary == "started forwarding example.org."
    assert result.notices == [
        ("Local zone forwarding updated: started forwarding example.org..", "success")
    ]

    again = service.resync(people["operator"], recursor_client, pdns_client)
    assert again.summary == ""
    assert again.notices[-1][0] == "Local zone forwarding was already up to date."


def test_overview_survives_an_unreachable_recursor(ctx, recursor):
    people, recursor_client, pdns_client = ctx
    recursor.unreachable = True
    page = service.overview(people["operator"], recursor_client, pdns_client)
    assert page.reachable is False
    assert page.error
    assert page.local_target == LOCAL_TARGET


def test_a_new_zone_is_forwarded_at_once(ctx, recursor):
    people, _, pdns_client = ctx
    zone_service.create_zone(
        people["operator"], pdns_client, name="example.org", nameservers=["ns1.example.com"]
    )
    assert recursor.forwarded["example.org."] == [LOCAL_TARGET]
    zone_service.delete_zone(
        people["operator"], pdns_client, "example.org.", confirmation="example.org."
    )
    assert "example.org." not in recursor.forwarded
