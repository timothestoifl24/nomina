"""DNSSEC: signing a zone and unsigning it again.

Operators only. Enabling creates a combined signing key when the zone has
none, so a zone is never signed without a key to sign with.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .. import audit
from ..models import User
from ..pdns import PdnsClient, PdnsError, canonical
from ._common import Outcome, require_operator
from .errors import UpstreamError, ValidationError, not_found_or_upstream

log = logging.getLogger(__name__)

ACTIONS = ("enable", "disable")


@dataclass
class DnssecState:
    zone: dict
    zone_name: str
    keys: list[dict]

    @property
    def enabled(self) -> bool:
        return bool(self.zone.get("dnssec"))


def dnssec_state(user: User, client: PdnsClient, zone_id: str) -> DnssecState:
    """The zone and its signing keys."""
    require_operator(user, "zone.dnssec")
    try:
        zone = client.get_zone(zone_id)
        keys = client.cryptokeys(zone_id)
    except PdnsError as exc:
        log.error("PowerDNS API error during loading DNSSEC state for %s: %s", zone_id, exc)
        raise not_found_or_upstream(exc) from exc
    return DnssecState(zone=zone, zone_name=canonical(zone_id), keys=keys)


def set_dnssec(
    user: User, client: PdnsClient, zone_id: str, action: str, *, via: str = audit.VIA_UI
) -> Outcome:
    """``action`` is ``"enable"`` or ``"disable"``."""
    require_operator(user, "zone.dnssec")
    zone_name = canonical(zone_id)
    if action not in ACTIONS:
        raise ValidationError("Unknown action.")

    result = Outcome()
    try:
        if action == "enable":
            client.set_zone_dnssec(zone_id, True)
            if not client.cryptokeys(zone_id):
                # A signed zone with no key serves broken answers; create a
                # combined signing key so enabling it is a single step.
                client.create_cryptokey(zone_id, keytype="csk", active=True)
            audit.record("zone.dnssec_enable", target=zone_name, actor=user, via=via)
            result.notice("DNSSEC has been enabled and a signing key created.")
        else:
            for key in client.cryptokeys(zone_id):
                client.delete_cryptokey(zone_id, key["id"])
            client.set_zone_dnssec(zone_id, False)
            audit.record("zone.dnssec_disable", target=zone_name, actor=user, via=via)
            result.notice("DNSSEC has been disabled and the signing keys removed.", "warning")
    except PdnsError as exc:
        log.error("DNSSEC change failed for %s: %s", zone_id, exc)
        audit.record(
            f"zone.dnssec_{action}",
            target=zone_name,
            detail=str(exc),
            actor=user,
            success=False,
            via=via,
        )
        raise UpstreamError.from_pdns(exc) from exc
    return result
