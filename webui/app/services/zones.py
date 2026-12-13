"""Zones: listing, creating, configuring and deleting them.

Every change goes through the PowerDNS API. Access is checked per zone: an
operator or admin sees all of them, everyone else only the zones granted to
them on the user administration page.

Reverse DNS is handled alongside the forward side rather than as a separate
chore: a zone can be created together with the reverse zones for its networks.
The arithmetic and the bookkeeping for that live in :mod:`app.reverse`; the
record-level side is in :mod:`app.services.records`.

The PowerDNS client is passed in rather than built here, so the caller decides
which server (and, in tests, which transport) is used. The recursor is reached
through ``recursor_factory``, called only when forwarding is configured.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from flask import current_app

from .. import audit, reverse
from .. import recursor as recursor_module
from ..dnsutil import (
    SOA_DEFAULTS,
    Soa,
    email_to_rname,
    parse_soa,
    validate_content,
    validate_email,
    validate_name,
    validate_ttl,
)
from ..models import User
from ..pdns import ZONE_KINDS, PdnsClient, PdnsError, canonical
from ..recursor import RecursorNotConfigured, local_zone_target
from ..recursor import is_configured as recursor_is_configured
from ._common import Notice, Outcome, require_operator, require_zone
from .errors import (
    UpstreamError,
    ValidationError,
    not_found_or_upstream,
)

log = logging.getLogger(__name__)

#: Record sets the UI does not let you edit by hand. PowerDNS maintains these.
MANAGED_TYPES = frozenset({"RRSIG", "NSEC", "NSEC3", "NSEC3PARAM", "DNSKEY", "CDS", "CDNSKEY"})

RecursorFactory = Callable[[Mapping], Any]


def _config():
    return current_app.config


# ---------------------------------------------------------------------------
# Side effects shared by several operations
# ---------------------------------------------------------------------------


def forward_locally(
    zone_name: str,
    *,
    remove: bool = False,
    recursor_factory: RecursorFactory | None = None,
) -> list[Notice]:
    """Keep the recursor's rule for one local zone in step.

    The recursor is the front door, so a zone the authoritative server has just
    started (or stopped) hosting is answered from the public internet until it
    learns about the change. Doing it here means a new zone resolves at once
    rather than at the next visit to the Forwarding page.

    Best effort on purpose: forwarding not being configured, or the recursor
    being down, must not fail a zone operation that already succeeded. A
    failure comes back as a warning notice.
    """
    config = _config()
    if not recursor_is_configured(config):
        return []
    factory = recursor_factory or recursor_module.client_from_config
    try:
        client = factory(config)
        target = local_zone_target(config)
        if remove:
            existing = client.get_forward_zone(zone_name)
            # Only ours to remove. A rule pointing elsewhere is an operator's
            # deliberate configuration that happens to share the name.
            if existing is None or tuple(existing.servers) != (target,):
                return []
            client.delete_forward_zone(zone_name)
        else:
            client.save_forward_zone(zone_name, [target], recursion_desired=False)
    except (PdnsError, RecursorNotConfigured, ValueError) as exc:
        log.warning("could not update recursor forwarding for %s: %s", zone_name, exc)
        return [
            (
                f"The zone was saved, but the resolver could not be told about it: {exc} "
                "Open Forwarding to retry.",
                "warning",
            )
        ]
    return []


def create_reverse_zone(
    client: PdnsClient,
    user: User,
    name: str,
    *,
    forward: str,
    via: str = audit.VIA_UI,
    recursor_factory: RecursorFactory | None = None,
    **zone_options,
) -> list[Notice]:
    """Create one reverse zone beside the forward zone just created.

    The forward zone already exists by the time this runs, so a failure here
    is reported and nothing is rolled back: an operator who has to retry wants
    the zone that did work to still be there. The reverse zone inherits the
    forward zone's kind, nameservers and DNSSEC setting, because a reverse zone
    served differently from the zone it belongs to is almost always a mistake.
    """
    try:
        zone = client.create_zone(name=name, **zone_options)
    except PdnsError as exc:
        log.error("could not create reverse zone %s: %s", name, exc)
        audit.record(
            "zone.create_reverse",
            target=name,
            detail=str(exc),
            actor=user,
            success=False,
            via=via,
        )
        return [(f"The reverse zone {name.rstrip('.')} could not be created: {exc}", "warning")]

    created = zone.get("name", canonical(name))
    audit.record(
        "zone.create_reverse", target=created, detail=f"for {forward}", actor=user, via=via
    )
    notices = forward_locally(created, recursor_factory=recursor_factory)
    notices.append((f"Reverse zone {created} has been created.", "success"))
    return notices


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def list_zones(user: User, client: PdnsClient, query: str = "") -> list[dict]:
    """The zones ``user`` may see, optionally filtered by a substring."""
    try:
        zones = client.list_zones()
    except PdnsError as exc:
        log.error("could not list zones: %s", exc)
        raise UpstreamError.from_pdns(exc) from exc

    visible = [zone for zone in zones if user.can_see_zone(zone.get("name", ""))]
    query = (query or "").strip().lower()
    if query:
        visible = [zone for zone in visible if query in zone.get("name", "").lower()]
    return visible


def load_zone(user: User, client: PdnsClient, zone_id: str) -> dict:
    """One zone with its record sets, after checking ``user`` may see it.

    Raises :class:`NotFound` when PowerDNS has no such zone.
    """
    require_zone(user, canonical(zone_id))
    try:
        return client.get_zone(zone_id)
    except PdnsError as exc:
        log.error("PowerDNS API error during loading zone %s: %s", zone_id, exc)
        raise not_found_or_upstream(exc) from exc


def _rrset_order(rrset: dict) -> tuple:
    # SOA and NS first, then alphabetically by name -- the order an operator
    # reads a zone file in.
    return (
        0 if rrset.get("type") == "SOA" else 1 if rrset.get("type") == "NS" else 2,
        rrset.get("name", ""),
        rrset.get("type", ""),
    )


@dataclass
class ZoneDetail:
    zone: dict
    zone_name: str
    #: Record sets an operator edits by hand, in zone-file order.
    rrsets: list[dict]
    #: Record sets PowerDNS maintains (DNSSEC), shown read-only.
    managed_rrsets: list[dict]
    #: ``(name, type)`` of every forward record set that owns a PTR.
    linked_forward: set[tuple[str, str]]
    #: PTR name -> the forward name it follows, for PTRs in this zone.
    linked_ptrs: dict[str, str]
    #: Reverse zones paired with this one.
    reverse_zones: list[str]
    #: Forward zones that use this one as their reverse zone.
    reverse_sources: list[str]


def zone_detail(user: User, client: PdnsClient, zone_id: str) -> ZoneDetail:
    """Everything the zone page shows."""
    zone_name = canonical(zone_id)
    zone = load_zone(user, client, zone_id)

    rrsets = sorted(zone.get("rrsets", []), key=_rrset_order)
    editable = [rrset for rrset in rrsets if rrset.get("type") not in MANAGED_TYPES]
    managed = [rrset for rrset in rrsets if rrset.get("type") in MANAGED_TYPES]

    # Which record sets on this page take part in a link, so the page can show
    # it and the editor can open with the box already ticked. Both directions
    # are looked up: a zone can hold forward records, PTRs, or both.
    links = reverse.links_for_zone(zone.get("name", zone_name))
    return ZoneDetail(
        zone=zone,
        zone_name=zone.get("name", zone_name),
        rrsets=editable,
        managed_rrsets=managed,
        linked_forward={(link.forward_name, link.forward_type) for link in links},
        linked_ptrs={
            link.ptr_name: link.forward_name for link in links if link.reverse_zone == zone_name
        },
        # The zone-level pairing, which decides whether the record editor
        # offers a reverse record by default and which zone it names.
        reverse_zones=reverse.linked_reverse_zones(zone_name),
        reverse_sources=reverse.linked_forward_zones(zone_name),
    )


def _apex(zone: dict, zone_name: str, rtype: str) -> dict | None:
    """The apex record set of one type, as the API returned it."""
    for rrset in zone.get("rrsets", []):
        if canonical(rrset.get("name", "")) == canonical(zone_name) and rrset.get("type") == rtype:
            return rrset
    return None


def _rrset_differs(existing: dict | None, ttl: int, contents: list[str]) -> bool:
    """Whether writing ``contents`` at ``ttl`` would change the record set.

    A settings save that touches neither the nameservers nor the SOA must not
    rewrite them: a write replaces the whole set, comments and disabled flags
    included.
    """
    if not existing:
        return True
    if int(existing.get("ttl") or 0) != int(ttl):
        return True
    current = sorted(
        (record.get("content") or "").strip().lower() for record in existing.get("records") or []
    )
    return current != sorted(content.strip().lower() for content in contents)


def _kept(existing: dict | None, *, single: bool = False) -> dict:
    """What a replaced record set should keep of its predecessor: which of its
    records were disabled (record by record, so a retained nameserver that was
    switched off stays off) and the first comment.

    ``single`` is for a set that is one record whatever its contents, the SOA:
    editing any field changes the string a per-record match would rely on, so
    the set keeps its disabled state as a whole."""
    if not existing:
        return {}
    kept: dict = {}
    disabled = frozenset(
        (record.get("content") or "").strip().lower()
        for record in existing.get("records") or []
        if record.get("disabled")
    )
    if single and existing.get("records") and len(disabled) == 1:
        kept["disabled"] = True
    elif disabled:
        kept["disabled_contents"] = disabled
    comments = existing.get("comments") or []
    if comments and comments[0].get("content"):
        kept["comment"] = comments[0]["content"]
    return kept


def settings_form(zone: dict, zone_name: str) -> dict:
    """The zone's current settings, flattened to the fields the form edits."""
    soa_rrset = _apex(zone, zone_name, "SOA")
    records = (soa_rrset or {}).get("records") or []
    soa = parse_soa(records[0].get("content", "")) if records else None
    ns_rrset = _apex(zone, zone_name, "NS")

    form = {
        "kind": zone.get("kind", "Native"),
        "masters": "\n".join(zone.get("masters") or []),
        "nameservers": "\n".join(
            record.get("content", "") for record in (ns_rrset or {}).get("records") or []
        ),
        "ns_ttl": (ns_rrset or {}).get("ttl", ""),
        "soa_ttl": (soa_rrset or {}).get("ttl", ""),
    }
    if soa is not None:
        form.update(
            {
                "mname": soa.mname,
                "email": soa.email,
                "refresh": soa.refresh,
                "retry": soa.retry,
                "expire": soa.expire,
                "minimum": soa.minimum,
            }
        )
    else:
        form.update(SOA_DEFAULTS)
    return form


def selectable_reverse_zones(client: PdnsClient, user: User, zone_name: str) -> list[str]:
    """Reverse zones this user could pair the zone with.

    A zone cannot be its own reverse zone, and a zone the user cannot see is
    not offered -- picking it would only produce a PTR they are not allowed to
    write.
    """
    try:
        zones = client.list_zones()
    except PdnsError as exc:
        log.warning("could not list zones for the settings page: %s", exc)
        return []
    return [
        name
        for name in (entry.get("name", "") for entry in zones)
        if reverse.is_reverse_zone(name)
        and canonical(name) != canonical(zone_name)
        and user.can_see_zone(name)
    ]


@dataclass
class ZoneSettings:
    zone: dict
    zone_name: str
    is_slave: bool
    #: The current values, in the shape :func:`settings_form` gives.
    form: dict
    #: Reverse zones the user may pair this zone with.
    reverse_zones: list[str]
    linked_reverse: list[str]
    linked_forward: list[str]
    is_reverse: bool


def is_slave(zone: dict) -> bool:
    return (zone.get("kind") or "").lower() == "slave"


def zone_settings(user: User, client: PdnsClient, zone: dict, zone_id: str) -> ZoneSettings:
    """The settings page for a zone already loaded with :func:`load_zone`."""
    zone_name = zone.get("name", canonical(zone_id))
    require_zone(user, canonical(zone_name))
    return ZoneSettings(
        zone=zone,
        zone_name=zone_name,
        is_slave=is_slave(zone),
        form=settings_form(zone, zone_name),
        reverse_zones=selectable_reverse_zones(client, user, zone_name),
        linked_reverse=reverse.linked_reverse_zones(zone_name),
        linked_forward=reverse.linked_forward_zones(zone_name),
        is_reverse=reverse.is_reverse_zone(zone_name),
    )


# ---------------------------------------------------------------------------
# Creating
# ---------------------------------------------------------------------------


@dataclass
class ZoneCreated(Outcome):
    zone: dict = field(default_factory=dict)
    #: The id to address the new zone by in later calls.
    zone_id: str = ""


def create_zone(
    user: User,
    client: PdnsClient,
    *,
    name: str,
    kind: str = "Native",
    nameservers: list[str] | None = None,
    masters: list[str] | None = None,
    dnssec: bool = False,
    with_reverse: bool = False,
    reverse_networks: str = "",
    via: str = audit.VIA_UI,
    recursor_factory: RecursorFactory | None = None,
) -> ZoneCreated:
    """Create a zone, and optionally the reverse zones for its networks.

    ``kind`` is one of :data:`~app.pdns.ZONE_KINDS`. Every input problem is
    reported at once as a :class:`ValidationError`; a refusal from PowerDNS is
    an :class:`UpstreamError`. A reverse zone that cannot be created is a
    warning notice, not a failure: the forward zone exists by then.
    """
    require_operator(user, "zone.create")
    name = (name or "").strip()
    nameservers = list(nameservers or [])
    masters = list(masters or [])

    problems: list[str] = []
    if not name:
        problems.append("Enter a zone name.")
    if kind not in ("Native", "Master", "Slave"):
        problems.append("Choose a valid zone kind.")
    if kind == "Slave" and not masters:
        problems.append("A slave zone needs at least one master address.")
    if kind != "Slave" and not nameservers:
        problems.append("Add at least one nameserver, or the zone will not resolve.")

    # Worked out before anything is created, so a mistyped network is a form
    # error rather than a forward zone with no reverse beside it.
    reverse_zones: list[str] = []
    if with_reverse:
        reverse_zones, reverse_problems = reverse.reverse_zones_for_networks(reverse_networks or "")
        problems.extend(reverse_problems)
        if not reverse_zones and not reverse_problems:
            problems.append("Enter the network the reverse zone is for, for example 192.0.2.0/24.")

    if problems:
        raise ValidationError(problems)

    soa_edit_api = _config()["DEFAULT_SOA_EDIT_API"]
    try:
        zone = client.create_zone(
            name=name,
            kind=kind,
            nameservers=nameservers,
            masters=masters,
            soa_edit_api=soa_edit_api,
            dnssec=dnssec,
        )
    except PdnsError as exc:
        log.error("could not create zone %s: %s", name, exc)
        audit.record(
            "zone.create", target=name, detail=str(exc), actor=user, success=False, via=via
        )
        raise UpstreamError.from_pdns(exc) from exc

    result = ZoneCreated(zone=zone, zone_id=zone.get("id") or canonical(name))
    audit.record(
        "zone.create",
        target=zone.get("name", name),
        detail=f"kind={kind} dnssec={dnssec}",
        actor=user,
        via=via,
    )
    result.extend(
        forward_locally(zone.get("name") or canonical(name), recursor_factory=recursor_factory)
    )
    result.notice(f"Zone {zone.get('name', name)} has been created.")

    for reverse_zone in reverse_zones:
        result.extend(
            create_reverse_zone(
                client,
                user,
                reverse_zone,
                forward=zone.get("name", canonical(name)),
                via=via,
                recursor_factory=recursor_factory,
                kind=kind,
                nameservers=nameservers,
                masters=masters,
                soa_edit_api=soa_edit_api,
                dnssec=dnssec,
            )
        )
    return result


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def save_zone_settings(
    user: User,
    client: PdnsClient,
    zone: dict,
    zone_id: str,
    *,
    kind: str | None = None,
    masters: list[str] | None = None,
    nameservers: list[str] | None = None,
    ns_ttl: str | int | None = None,
    soa_ttl: str | int | None = None,
    email: str = "",
    mname: str = "",
    refresh: str | int | None = None,
    retry: str | int | None = None,
    expire: str | int | None = None,
    minimum: str | int | None = None,
    reverse_zones: list[str] | None = None,
    reverse_networks: str = "",
    via: str = audit.VIA_UI,
    recursor_factory: RecursorFactory | None = None,
) -> Outcome:
    """Save a zone's own configuration, as opposed to the records in it.

    Everything here is stored by PowerDNS as a record or a zone property --
    nameservers are the apex NS set, the administrator's address is the SOA's
    RNAME field. The exception is ``reverse_zones``, the panel's own pairing,
    which replaces the current one. ``reverse_networks`` asks for new reverse
    zones to be created and paired (operators only).

    ``kind`` and ``masters`` are only honoured for operators; for anyone else
    the zone's current values are kept. TTLs and SOA timers left empty fall
    back to the defaults.

    On a :class:`ValidationError`, ``context`` carries ``reverse_zones`` (the
    selectable ones, sorted), ``linked_reverse`` (the ones asked for),
    ``linked_forward`` and ``is_reverse``, to render the form again without
    another API call.
    """
    zone_name = zone.get("name", canonical(zone_id))
    require_zone(user, canonical(zone_name))
    default_ttl = _config()["DEFAULT_TTL"]
    problems: list[str] = []

    # The kind and its masters decide how the zone is served rather than what
    # it answers, so they stay with the operators who can create and delete
    # zones. Everything below is editable by anyone who can edit the records,
    # because the record editor already reaches the same NS and SOA sets.
    if user.is_operator:
        kind = (kind or zone.get("kind") or "Native").strip().title()
        masters = list(masters or [])
    else:
        kind = (zone.get("kind") or "Native").strip().title()
        masters = list(zone.get("masters") or [])

    if kind not in ZONE_KINDS:
        problems.append("Choose a valid zone kind.")
    if kind == "Slave" and not masters:
        problems.append("A slave zone needs at least one master address.")

    # A slave's NS and SOA come from its master, so the form does not offer
    # them and a posted value is ignored rather than written over the transfer.
    editing_content = kind != "Slave"
    nameservers = list(nameservers or []) if editing_content else []
    valid_ns_ttl = valid_soa_ttl = default_ttl
    soa: Soa | None = None

    if editing_content:
        if not nameservers:
            problems.append("Add at least one nameserver, or the zone will not resolve.")
        for nameserver in nameservers:
            problem = validate_content("NS", canonical(nameserver))
            if problem:
                problems.append(problem)

        valid_ns_ttl, error = validate_ttl(ns_ttl or default_ttl)
        if error:
            problems.append(f"Nameserver TTL: {error}")
        valid_soa_ttl, error = validate_ttl(soa_ttl or default_ttl)
        if error:
            problems.append(f"SOA TTL: {error}")

        email_error = validate_email(email or "")
        if email_error:
            problems.append(email_error)
        mname = canonical(mname or "")
        if not mname:
            problems.append("Enter the primary nameserver for the SOA record.")
        else:
            problem = validate_name(mname)
            if problem:
                problems.append(problem)

        raw_timers = {"refresh": refresh, "retry": retry, "expire": expire, "minimum": minimum}
        timers: dict[str, int] = {}
        for timer, label in (
            ("refresh", "Refresh"),
            ("retry", "Retry"),
            ("expire", "Expire"),
            ("minimum", "Negative TTL"),
        ):
            value, error = validate_ttl(raw_timers[timer] or SOA_DEFAULTS[timer])
            if error:
                problems.append(f"{label}: {error}")
            timers[timer] = value

        if not problems:
            existing = _apex(zone, zone_name, "SOA")
            records = (existing or {}).get("records") or []
            current = parse_soa(records[0].get("content", "")) if records else None
            soa = Soa(
                mname=mname,
                rname=email_to_rname(email or ""),
                # PowerDNS bumps the serial itself on every change, so the
                # existing value is carried across rather than edited here.
                serial=current.serial if current else 1,
                **timers,
            )

    # Reverse zones: existing ones ticked on the form, plus any the operator
    # asked to create from a network.
    wanted_reverse = [canonical(name) for name in reverse_zones or []]
    selectable = {canonical(name) for name in selectable_reverse_zones(client, user, zone_name)}
    unknown = [name for name in wanted_reverse if name not in selectable]
    if unknown:
        problems.append(
            f"{', '.join(name.rstrip('.') for name in unknown)} is not a reverse zone "
            "you can use here."
        )

    new_reverse: list[str] = []
    networks = (reverse_networks or "").strip()
    if networks:
        if not user.is_operator:
            problems.append("Only an operator can create a new reverse zone.")
        else:
            new_reverse, network_problems = reverse.reverse_zones_for_networks(networks)
            problems.extend(network_problems)

    if problems:
        raise ValidationError(
            problems,
            reverse_zones=sorted(selectable),
            linked_reverse=wanted_reverse,
            linked_forward=reverse.linked_forward_zones(zone_name),
            is_reverse=reverse.is_reverse_zone(zone_name),
        )

    changes: list[str] = []
    try:
        if kind != zone.get("kind") or (kind == "Slave" and masters != (zone.get("masters") or [])):
            update: dict = {"kind": kind}
            if kind == "Slave":
                update["masters"] = masters
            client.update_zone(zone_id, update)
            changes.append(f"kind={kind}")

        if editing_content:
            existing_ns = _apex(zone, zone_name, "NS")
            new_ns = [canonical(nameserver) for nameserver in nameservers]
            if _rrset_differs(existing_ns, valid_ns_ttl, new_ns):
                client.replace_rrset(
                    zone_id,
                    name=zone_name,
                    rtype="NS",
                    ttl=valid_ns_ttl,
                    contents=new_ns,
                    account=user.username,
                    **_kept(existing_ns),
                )
                changes.append(f"nameservers={len(nameservers)}")
            if soa is not None:
                existing_soa = _apex(zone, zone_name, "SOA")
                if _rrset_differs(existing_soa, valid_soa_ttl, [soa.to_content()]):
                    client.replace_rrset(
                        zone_id,
                        name=zone_name,
                        rtype="SOA",
                        ttl=valid_soa_ttl,
                        contents=[soa.to_content()],
                        account=user.username,
                        **_kept(existing_soa, single=True),
                    )
                    changes.append("soa")
    except PdnsError as exc:
        log.error("could not save settings for %s: %s", zone_id, exc)
        audit.record(
            "zone.settings", target=zone_name, detail=str(exc), actor=user, success=False, via=via
        )
        raise UpstreamError.from_pdns(exc) from exc

    result = Outcome()
    for name in new_reverse:
        if name in selectable:
            continue  # Already there; ticking it is enough.
        result.extend(
            create_reverse_zone(
                client,
                user,
                name,
                forward=zone_name,
                via=via,
                recursor_factory=recursor_factory,
                kind=kind,
                nameservers=nameservers,
                masters=masters,
                soa_edit_api=_config()["DEFAULT_SOA_EDIT_API"],
                dnssec=bool(zone.get("dnssec")),
            )
        )

    added, removed = reverse.set_linked_reverse_zones(zone_name, [*wanted_reverse, *new_reverse])
    if added:
        changes.append("linked=" + ",".join(name.rstrip(".") for name in added))
    if removed:
        changes.append("unlinked=" + ",".join(name.rstrip(".") for name in removed))

    audit.record("zone.settings", target=zone_name, detail=" ".join(changes), actor=user, via=via)
    result.notice("The zone settings have been saved.")
    return result


# ---------------------------------------------------------------------------
# Deleting and zone-level operations
# ---------------------------------------------------------------------------


def delete_zone(
    user: User,
    client: PdnsClient,
    zone_id: str,
    *,
    confirmation: str,
    via: str = audit.VIA_UI,
    recursor_factory: RecursorFactory | None = None,
) -> Outcome:
    """Delete a zone and every record in it.

    ``confirmation`` must be the zone's name: deleting a zone removes every
    record in it, so the caller has to say which one it means rather than
    trusting a single click.
    """
    require_operator(user, "zone.delete")
    zone_name = canonical(zone_id)
    if canonical(confirmation or "") != zone_name:
        raise ValidationError("Type the zone name exactly to confirm deletion.")

    try:
        client.delete_zone(zone_id)
    except PdnsError as exc:
        log.error("could not delete zone %s: %s", zone_id, exc)
        audit.record(
            "zone.delete", target=zone_name, detail=str(exc), actor=user, success=False, via=via
        )
        raise UpstreamError.from_pdns(exc) from exc

    audit.record("zone.delete", target=zone_name, actor=user, via=via)
    # Both sides of any link through this zone are gone with it; keeping the
    # rows would only let the panel write to records that no longer exist.
    reverse.forget_zone(zone_name)
    result = Outcome(
        notices=forward_locally(zone_name, remove=True, recursor_factory=recursor_factory)
    )
    result.notice(f"Zone {zone_name} and all of its records have been deleted.")
    return result


def notify_zone(
    user: User, client: PdnsClient, zone_id: str, *, via: str = audit.VIA_UI
) -> Outcome:
    """Send NOTIFY to the zone's secondaries."""
    require_operator(user, "zone.notify")
    try:
        client.notify_zone(zone_id)
    except PdnsError as exc:
        raise UpstreamError.from_pdns(exc) from exc
    audit.record("zone.notify", target=canonical(zone_id), actor=user, via=via)
    return Outcome(notices=[("Notifications have been sent to the secondaries.", "success")])


def retrieve_zone(
    user: User, client: PdnsClient, zone_id: str, *, via: str = audit.VIA_UI
) -> Outcome:
    """Ask a slave zone to transfer from its master now."""
    require_operator(user, "zone.retrieve")
    try:
        client.retrieve_zone(zone_id)
    except PdnsError as exc:
        raise UpstreamError.from_pdns(exc) from exc
    audit.record("zone.retrieve", target=canonical(zone_id), actor=user, via=via)
    return Outcome(notices=[("A transfer from the master has been requested.", "success")])


@dataclass
class ZoneExport:
    content: str
    #: A file name for it, without a directory.
    filename: str


def export_zone(user: User, client: PdnsClient, zone_id: str) -> ZoneExport:
    """The zone in BIND zone-file format."""
    zone_name = canonical(zone_id)
    require_zone(user, zone_name)
    try:
        content = client.export_zone(zone_id)
    except PdnsError as exc:
        raise UpstreamError.from_pdns(exc) from exc
    return ZoneExport(content=content, filename=f"{zone_name.rstrip('.') or 'zone'}.zone")
