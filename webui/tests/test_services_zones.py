"""The zone, record and DNSSEC services, called directly with no request.

These are what a JSON API would call, so they are tested the way one would
use them: plain arguments in, a result or a typed exception out.
"""

from __future__ import annotations

import pytest

from app.database import get_session
from app.models import AuditLog, User, ZoneAccess
from app.services import dnssec as dnssec_service
from app.services import records as record_service
from app.services import zones as zone_service
from app.services.errors import (
    NotFound,
    PermissionDenied,
    ServiceError,
    UpstreamError,
    ValidationError,
)

NS = ["ns1.example.com", "ns2.example.com"]


@pytest.fixture
def ctx(app, users, pdns):
    """An app context, the users by role, and a client on the fake PowerDNS."""
    with app.app_context():
        session = get_session()
        people = {name: session.get(User, user_id) for name, user_id in users.items()}
        yield people, pdns.client_factory(app.config)


def grant(user: User, zone: str) -> None:
    user.zone_grants.append(ZoneAccess(zone=zone))
    get_session().commit()


def last_audit(action: str) -> AuditLog:
    return (
        get_session().query(AuditLog).filter_by(action=action).order_by(AuditLog.id.desc()).first()
    )


class TestErrors:
    def test_validation_error_keeps_every_message(self):
        exc = ValidationError(["one", "two"], form="x")
        assert exc.messages == ["one", "two"]
        assert exc.context == {"form": "x"}
        assert exc.category == "danger"

    def test_category_can_be_overridden(self):
        assert ValidationError("careful", category="warning").category == "warning"

    def test_every_error_is_a_service_error(self):
        for cls in (ValidationError, PermissionDenied, NotFound, UpstreamError):
            assert issubclass(cls, ServiceError)


class TestCreateZone:
    def test_reports_every_problem_at_once(self, ctx):
        people, client = ctx
        with pytest.raises(ValidationError) as caught:
            zone_service.create_zone(people["operator"], client, name="", kind="Bogus")
        assert "Enter a zone name." in caught.value.messages
        assert "Choose a valid zone kind." in caught.value.messages
        assert len(caught.value.messages) == 3

    def test_needs_an_operator(self, ctx):
        people, client = ctx
        with pytest.raises(PermissionDenied):
            zone_service.create_zone(people["viewer"], client, name="example.org", nameservers=NS)

    def test_creates_audits_and_reports(self, ctx, pdns):
        people, client = ctx
        result = zone_service.create_zone(
            people["operator"], client, name="example.org", nameservers=NS, via="api"
        )
        assert "example.org." in pdns.zones
        assert result.zone_id == "example.org."
        assert result.notices == [("Zone example.org. has been created.", "success")]
        entry = last_audit("zone.create")
        assert entry.actor_name == "operator"
        assert entry.detail == "kind=Native dnssec=False [via api]"

    def test_the_ui_is_not_marked_in_the_audit(self, ctx):
        people, client = ctx
        zone_service.create_zone(people["operator"], client, name="example.org", nameservers=NS)
        assert last_audit("zone.create").detail == "kind=Native dnssec=False"

    def test_a_refusal_is_an_upstream_error_and_audited(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("example.org")
        with pytest.raises(UpstreamError) as caught:
            zone_service.create_zone(people["operator"], client, name="example.org", nameservers=NS)
        assert caught.value.status_code == 409
        assert last_audit("zone.create").success is False

    def test_reverse_zones_are_created_alongside(self, ctx, pdns):
        people, client = ctx
        result = zone_service.create_zone(
            people["operator"],
            client,
            name="example.org",
            nameservers=NS,
            with_reverse=True,
            reverse_networks="192.0.2.0/24",
        )
        assert "2.0.192.in-addr.arpa." in pdns.zones
        assert ("Reverse zone 2.0.192.in-addr.arpa. has been created.", "success") in (
            result.notices
        )

    def test_a_failed_reverse_zone_is_a_warning_not_a_failure(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("2.0.192.in-addr.arpa")
        result = zone_service.create_zone(
            people["operator"],
            client,
            name="example.org",
            nameservers=NS,
            with_reverse=True,
            reverse_networks="192.0.2.0/24",
        )
        assert "example.org." in pdns.zones
        assert result.notices[-1][1] == "warning"


class TestReading:
    def test_a_user_sees_only_granted_zones(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("mine.org")
        pdns.add_zone("theirs.org")
        viewer = people["viewer"]
        grant(viewer, "mine.org.")
        assert [z["name"] for z in zone_service.list_zones(viewer, client)] == ["mine.org."]
        assert len(zone_service.list_zones(people["operator"], client)) == 2
        assert zone_service.list_zones(people["operator"], client, "THEIRS") == [
            z for z in client.list_zones() if z["name"] == "theirs.org."
        ]

    def test_an_ungranted_zone_is_denied_before_it_is_fetched(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("theirs.org")
        before = len(pdns.requests)
        with pytest.raises(PermissionDenied):
            zone_service.load_zone(people["viewer"], client, "theirs.org.")
        assert len(pdns.requests) == before

    def test_a_missing_zone_is_not_found(self, ctx):
        people, client = ctx
        with pytest.raises(NotFound):
            zone_service.zone_detail(people["operator"], client, "nowhere.org.")

    def test_detail_puts_soa_and_ns_first_and_separates_managed_sets(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone(
            "example.org",
            rrsets=[
                {"name": "a.example.org.", "type": "A", "ttl": 60, "records": []},
                {"name": "example.org.", "type": "DNSKEY", "ttl": 60, "records": []},
                {"name": "example.org.", "type": "NS", "ttl": 60, "records": []},
                {"name": "example.org.", "type": "SOA", "ttl": 60, "records": []},
            ],
        )
        page = zone_service.zone_detail(people["operator"], client, "example.org.")
        assert [r["type"] for r in page.rrsets] == ["SOA", "NS", "A"]
        assert [r["type"] for r in page.managed_rrsets] == ["DNSKEY"]

    def test_export(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("example.org")
        exported = zone_service.export_zone(people["operator"], client, "example.org.")
        assert exported.filename == "example.org.zone"


class TestSettings:
    def test_validation_carries_what_the_form_needs(self, ctx):
        people, client = ctx
        zone_service.create_zone(people["operator"], client, name="example.org", nameservers=NS)
        zone = zone_service.load_zone(people["operator"], client, "example.org.")
        with pytest.raises(ValidationError) as caught:
            zone_service.save_zone_settings(
                people["operator"], client, zone, "example.org.", nameservers=[], mname=""
            )
        assert set(caught.value.context) == {
            "reverse_zones",
            "linked_reverse",
            "linked_forward",
            "is_reverse",
        }

    def test_only_an_operator_changes_the_kind(self, ctx, pdns):
        people, client = ctx
        zone_service.create_zone(people["operator"], client, name="example.org", nameservers=NS)
        viewer = people["viewer"]
        grant(viewer, "example.org.")
        zone = zone_service.load_zone(viewer, client, "example.org.")
        zone_service.save_zone_settings(
            viewer,
            client,
            zone,
            "example.org.",
            kind="Master",
            nameservers=NS,
            mname="ns1.example.com",
            email="hostmaster@example.org",
        )
        assert pdns.zones["example.org."]["kind"] == "Native"
        assert last_audit("zone.settings").actor_name == "viewer"


class TestDeleteAndOperations:
    def test_delete_needs_the_name_typed(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("example.org")
        with pytest.raises(ValidationError):
            zone_service.delete_zone(people["operator"], client, "example.org.", confirmation="x")
        assert "example.org." in pdns.zones
        result = zone_service.delete_zone(
            people["operator"], client, "example.org.", confirmation="example.org"
        )
        assert "example.org." not in pdns.zones
        assert result.notices[-1][1] == "success"

    def test_notify_and_retrieve(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("example.org")
        zone_service.notify_zone(people["operator"], client, "example.org.")
        zone_service.retrieve_zone(people["operator"], client, "example.org.")
        assert pdns.notified == ["example.org."]
        assert pdns.retrieved == ["example.org."]
        with pytest.raises(PermissionDenied):
            zone_service.notify_zone(people["viewer"], client, "example.org.")


class TestRecords:
    @pytest.fixture
    def zone(self, ctx):
        people, client = ctx
        zone_service.create_zone(people["operator"], client, name="example.org", nameservers=NS)
        return "example.org."

    def test_managed_types_are_refused_as_a_warning(self, ctx, zone):
        people, client = ctx
        with pytest.raises(ValidationError) as caught:
            record_service.save_record(
                people["operator"], client, zone, rtype="dnskey", contents=["x"]
            )
        assert caught.value.category == "warning"

    def test_a_cname_beside_other_data_is_refused(self, ctx, zone):
        people, client = ctx
        record_service.save_record(
            people["operator"], client, zone, rtype="A", name="www", contents=["192.0.2.1"]
        )
        with pytest.raises(ValidationError):
            record_service.save_record(
                people["operator"], client, zone, rtype="CNAME", name="www", contents=["x.org."]
            )

    def test_save_writes_and_reports(self, ctx, zone, pdns):
        people, client = ctx
        result = record_service.save_record(
            people["operator"],
            client,
            zone,
            rtype="a",
            name="www",
            contents=["192.0.2.1"],
            comment="  web  ",
            via="api",
        )
        assert pdns.rrset(zone, "www.example.org.", "A")["records"][0]["content"] == "192.0.2.1"
        assert result.notices[0] == ("www A has been saved.", "success")
        assert last_audit("record.save").detail.endswith("[via api]")

    def test_an_address_record_owns_its_ptr(self, ctx, zone, pdns):
        people, client = ctx
        zone_service.create_zone(
            people["operator"], client, name="2.0.192.in-addr.arpa", nameservers=NS
        )
        result = record_service.save_record(
            people["operator"],
            client,
            zone,
            rtype="A",
            name="www",
            contents=["192.0.2.1"],
            sync_ptr=True,
        )
        assert pdns.rrset("2.0.192.in-addr.arpa.", "1.2.0.192.in-addr.arpa.", "PTR")
        assert any("Reverse record" in message for message, _ in result.notices)

        record_service.delete_record(people["operator"], client, zone, rtype="A", name="www")
        assert pdns.rrset("2.0.192.in-addr.arpa.", "1.2.0.192.in-addr.arpa.", "PTR") is None

    def test_the_soa_cannot_be_deleted(self, ctx, zone):
        people, client = ctx
        with pytest.raises(ValidationError) as caught:
            record_service.delete_record(people["operator"], client, zone, rtype="SOA", name="@")
        assert caught.value.category == "warning"

    def test_an_ungranted_zone_is_denied(self, ctx, zone):
        people, client = ctx
        with pytest.raises(PermissionDenied):
            record_service.save_record(
                people["viewer"], client, zone, rtype="A", contents=["192.0.2.1"]
            )

    def test_a_backend_failure_is_audited(self, ctx):
        people, client = ctx
        with pytest.raises(UpstreamError):
            record_service.save_record(
                people["operator"], client, "nowhere.org.", rtype="A", contents=["192.0.2.1"]
            )
        assert last_audit("record.save").success is False


class TestDnssec:
    def test_enable_creates_a_key_and_disable_removes_it(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("example.org")
        dnssec_service.set_dnssec(people["operator"], client, "example.org.", "enable")
        state = dnssec_service.dnssec_state(people["operator"], client, "example.org.")
        assert state.enabled and len(state.keys) == 1

        result = dnssec_service.set_dnssec(people["operator"], client, "example.org.", "disable")
        assert result.notices[0][1] == "warning"
        assert pdns.cryptokeys["example.org."] == []

    def test_unknown_action(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("example.org")
        with pytest.raises(ValidationError, match="Unknown action."):
            dnssec_service.set_dnssec(people["operator"], client, "example.org.", "rotate")

    def test_operators_only(self, ctx, pdns):
        people, client = ctx
        pdns.add_zone("example.org")
        with pytest.raises(PermissionDenied):
            dnssec_service.dnssec_state(people["viewer"], client, "example.org.")
