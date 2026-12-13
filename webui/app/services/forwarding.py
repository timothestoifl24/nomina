"""Forward zones, global forwarders, and forwarding for the local zones.

Forwarding is a Recursor feature -- the Authoritative Server has had no
``recursor=`` setting since 4.1 -- so everything here drives the recursor's HTTP
API. The recursor stores the zones itself, so the panel keeps no copy and there
is nothing that can drift out of step with what the resolver is doing.

Operator or admin only: a forward zone redirects a whole namespace, which is a
stronger power than editing records inside one zone.

The clients are passed in. Whether a recursor is configured at all is the
caller's to check (:func:`app.recursor.is_configured`) before building one.

Audit entries here carry no actor, as they always have; ``user`` is checked
for its role.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from flask import current_app

from .. import audit
from ..models import User
from ..pdns import PdnsClient, PdnsError, canonical
from ..recursor import (
    ROOT_ZONE,
    ForwardZone,
    RecursorClient,
    RecursorNotConfigured,
    local_zone_target,
    parse_servers,
    previous_targets,
    sync_local_zones,
)
from ._common import Notice, Outcome, require_operator
from .errors import NotFound, UpstreamError, ValidationError

log = logging.getLogger(__name__)


@dataclass
class SyncOutcome(Outcome):
    #: What changed, in words; empty when nothing did or the sync failed.
    summary: str = ""


def sync_local(
    user: User,
    recursor: RecursorClient,
    pdns: PdnsClient,
    *,
    via: str = audit.VIA_UI,
) -> SyncOutcome:
    """Reconcile the local-zone forward rules, reporting what changed.

    Meant to run whenever forwarding is looked at, not only when a zone is
    created: the authoritative zone list can change through the PowerDNS API
    directly, and a rule that is merely stale is invisible until someone
    queries the name and gets the wrong answer.

    Never raises for a backend failure -- the operator may well be opening the
    page to fix the very thing that is broken. A failed sync is a warning.
    """
    require_operator(user, "forwarding.sync")
    config = current_app.config
    try:
        target = local_zone_target(config)
        names = [zone.get("name", "") for zone in pdns.list_zones()]
    except (PdnsError, RecursorNotConfigured, ValueError) as exc:
        log.warning("could not work out the local zones to forward: %s", exc)
        return SyncOutcome()

    try:
        result = sync_local_zones(names, recursor, target, previous_targets(config))
    except PdnsError as exc:
        log.warning("could not sync local zones to the recursor: %s", exc)
        return SyncOutcome(
            notices=[
                (f"The local zone forwarding could not be brought up to date: {exc}", "warning")
            ]
        )

    if result.changed:
        audit.record("forwarding.sync", target="local zones", detail=result.summary(), via=via)
    return SyncOutcome(summary=result.summary() if result.changed else "")


@dataclass
class ForwardingOverview:
    #: Forward zones other than the root.
    zones: list[ForwardZone] = field(default_factory=list)
    #: The root forward zone, when global forwarders are set.
    global_forwarders: ForwardZone | None = None
    reachable: bool = True
    error: str | None = None
    #: What the local-zone sync changed on the way in, if anything.
    synced: str = ""
    #: Where local zones are forwarded to, when that is configured.
    local_target: str = ""
    notices: list[Notice] = field(default_factory=list)


def overview(user: User, recursor: RecursorClient, pdns: PdnsClient) -> ForwardingOverview:
    """Every forward zone, after bringing the local-zone rules up to date."""
    require_operator(user, "forwarding.view")
    page = ForwardingOverview()
    zones: list[ForwardZone] = []
    try:
        zones = recursor.forward_zones()
    except PdnsError as exc:
        page.reachable, page.error = False, str(exc)
        log.error("could not list forward zones: %s", exc)

    if page.reachable:
        synced = sync_local(user, recursor, pdns)
        page.synced = synced.summary
        page.notices.extend(synced.notices)
        if page.synced:
            try:
                zones = recursor.forward_zones()
            except PdnsError:  # pragma: no cover - already reported above
                pass

    try:
        page.local_target = local_zone_target(current_app.config)
    except (RecursorNotConfigured, ValueError):
        pass

    page.zones = [zone for zone in zones if not zone.is_global]
    page.global_forwarders = next((zone for zone in zones if zone.is_global), None)
    return page


def get_forward_zone(user: User, recursor: RecursorClient, name: str) -> ForwardZone:
    require_operator(user, "forwarding.view")
    try:
        zone = recursor.get_forward_zone(name)
    except PdnsError as exc:
        raise UpstreamError.from_pdns(exc) from exc
    if zone is None:
        raise NotFound(f"There is no forward zone for {name}.", category="warning")
    return zone


def save_forward_zone(
    user: User,
    recursor: RecursorClient,
    *,
    name: str,
    servers: str,
    recursion_desired: bool = False,
    original_name: str = "",
    via: str = audit.VIA_UI,
) -> Outcome:
    """Create or replace one forward zone.

    ``servers`` is the text an operator types: addresses separated by commas
    or new lines, each with an optional port. ``original_name`` is the zone
    being edited; when ``name`` differs, the old zone is removed.
    """
    require_operator(user, "forwarding.save")
    name = (name or "").strip()

    problems: list[str] = []
    if not name:
        problems.append("Enter the zone to forward.")
    parsed: list[str] = []
    try:
        parsed = parse_servers(servers or "")
    except ValueError as exc:
        problems.append(str(exc))
    if problems:
        raise ValidationError(problems)

    canonical_name = canonical(name)
    try:
        # Save the new rule before anything is removed: if the new name or the
        # servers are rejected, the working rule must still be in place.
        recursor.save_forward_zone(canonical_name, parsed, recursion_desired=recursion_desired)
        # A rename is a different zone, so the old one has to go or both stay
        # in effect and the more specific one silently wins.
        if original_name and canonical(original_name) != canonical_name:
            recursor.delete_forward_zone(original_name)
    except PdnsError as exc:
        raise UpstreamError.from_pdns(exc) from exc

    audit.record(
        "forwarding.save",
        target=canonical_name,
        detail=f"servers={', '.join(parsed)} recursion_desired={recursion_desired}",
        via=via,
    )
    label = "Global forwarders" if canonical_name == ROOT_ZONE else canonical_name
    return Outcome(notices=[(f"{label} saved.", "success")])


def save_global_forwarders(
    user: User, recursor: RecursorClient, servers: str, *, via: str = audit.VIA_UI
) -> Outcome:
    """Global forwarders: a forward zone for the root, so anything with no more
    specific rule and no local zone goes upstream. Empty ``servers`` clears them."""
    require_operator(user, "forwarding.save")

    if not (servers or "").strip():
        try:
            recursor.delete_forward_zone(ROOT_ZONE)
        except PdnsError as exc:
            if not exc.is_not_found:
                raise UpstreamError.from_pdns(exc) from exc
        audit.record("forwarding.save", target=ROOT_ZONE, detail="cleared", via=via)
        return Outcome(
            notices=[
                (
                    "Global forwarders cleared. The resolver now answers from the root "
                    "servers itself for anything with no forward zone.",
                    "success",
                )
            ]
        )

    try:
        parsed = parse_servers(servers)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    try:
        # Recursion desired: upstream resolvers expect to be asked to recurse,
        # and without the bit set most of them refuse the query outright.
        recursor.save_forward_zone(ROOT_ZONE, parsed, recursion_desired=True)
    except PdnsError as exc:
        raise UpstreamError.from_pdns(exc) from exc

    audit.record(
        "forwarding.save", target=ROOT_ZONE, detail=f"servers={', '.join(parsed)}", via=via
    )
    return Outcome(notices=[("Global forwarders saved.", "success")])


def delete_forward_zone(
    user: User, recursor: RecursorClient, name: str, *, via: str = audit.VIA_UI
) -> Outcome:
    require_operator(user, "forwarding.delete")
    try:
        recursor.delete_forward_zone(name)
    except PdnsError as exc:
        raise UpstreamError.from_pdns(exc) from exc
    audit.record("forwarding.delete", target=canonical(name), via=via)
    return Outcome(notices=[(f"Forwarding for {canonical(name)} has been removed.", "success")])


def resync(
    user: User, recursor: RecursorClient, pdns: PdnsClient, *, via: str = audit.VIA_UI
) -> SyncOutcome:
    """Re-apply the local-zone forward rules on demand."""
    result = sync_local(user, recursor, pdns, via=via)
    result.notice(
        f"Local zone forwarding updated: {result.summary}."
        if result.summary
        else "Local zone forwarding was already up to date."
    )
    return result
