"""Record sets: saving and deleting them, and keeping linked PTRs in step.

An A/AAAA record can own a PTR that follows it for the rest of its life: when
it is renamed, readdressed, disabled or deleted, the PTR is rewritten or
retired with it. The bookkeeping for that lives in :mod:`app.reverse`; this
module decides when to call it and turns what it did into notices.
"""

from __future__ import annotations

import logging

from flask import current_app

from .. import audit, reverse
from ..dnsutil import validate_rrset, validate_ttl
from ..models import User
from ..pdns import PdnsClient, PdnsError, absolute_name, canonical, relative_name
from ._common import Notice, Outcome, require_zone
from .errors import UpstreamError, ValidationError
from .zones import MANAGED_TYPES

log = logging.getLogger(__name__)

#: How much of a record comment is kept.
COMMENT_MAX = 512


def sync_reverse(
    client: PdnsClient,
    user: User,
    *,
    zone: str,
    name: str,
    rtype: str,
    ttl: int,
    contents: list[str],
    enabled: bool,
    previous: tuple[str, str] | None = None,
    via: str = audit.VIA_UI,
) -> list[Notice]:
    """Bring the PTR side of a forward record up to date, and say what changed.

    ``previous`` is the (name, type) pair a rename replaced: its PTRs are
    retired first, otherwise a record renamed from ``old`` to ``new`` would
    leave ``old``'s PTR behind pointing at a name that no longer exists.

    Never raises. The forward record has already been written by the time this
    runs, and a reverse zone being unreachable is not a reason to report the
    save as failed -- it is a reason to say what did not happen.
    """
    notices: list[Notice] = []
    try:
        if previous is not None and previous != (canonical(name), rtype):
            stale = reverse.sync_record(
                client,
                user,
                zone=zone,
                name=previous[0],
                rtype=previous[1],
                ttl=ttl,
                addresses=[],
                enabled=False,
            )
            notices.extend(stale.messages())

        result = reverse.sync_record(
            client,
            user,
            zone=zone,
            name=name,
            rtype=rtype,
            ttl=ttl,
            addresses=contents,
            enabled=enabled,
        )
    except PdnsError as exc:
        log.error("reverse sync failed for %s %s: %s", name, rtype, exc)
        notices.append((f"The reverse record could not be updated: {exc}", "warning"))
        return notices

    notices.extend(result.messages())
    if result.changed:
        audit.record(
            "record.reverse_sync",
            target=f"{canonical(name)} {rtype}",
            detail=(
                f"written={len(result.written)} removed={len(result.removed)}"
                + (" stolen=" + ",".join(result.stolen) if result.stolen else "")
            ),
            actor=user,
            via=via,
        )
    return notices


def unlink_edited_ptr(name: str, contents: list[str]) -> list[Notice]:
    """Hand a linked PTR back when an operator edits it in the reverse zone.

    The panel only owns a PTR for as long as it answers with the forward name
    it was created from. Once someone points it somewhere else by hand, that
    is their record: the link goes, both records stay.
    """
    link = reverse.link_for_ptr(name)
    if link is None or [canonical(content) for content in contents] == [link.forward_name]:
        return []
    reverse.forget_ptr(name)
    return [
        (
            f"{name.rstrip('.')} is no longer linked to {link.forward_name.rstrip('.')}: "
            "it now answers with something else, so the panel will leave it alone.",
            "info",
        )
    ]


def save_record(
    user: User,
    client: PdnsClient,
    zone_id: str,
    *,
    rtype: str,
    name: str = "@",
    contents: list[str],
    ttl: str | int | None = None,
    disabled: bool = False,
    comment: str = "",
    sync_ptr: bool = False,
    original_name: str = "",
    original_type: str = "",
    via: str = audit.VIA_UI,
) -> Outcome:
    """Create or replace one record set.

    ``name`` is relative to the zone (``@`` for the apex) or absolute.
    ``original_name``/``original_type`` name the set being replaced when the
    record is renamed: PowerDNS has no rename, so the old set is deleted.

    ``sync_ptr`` says whether an A/AAAA set should own its PTRs. Off on a set
    that has them is how the link is broken, so it matters even when false.
    """
    zone_name = canonical(zone_id)
    require_zone(user, zone_name)

    rtype = (rtype or "").upper().strip()
    name = absolute_name(name or "@", zone_name)
    original_type = (original_type or "").upper().strip()
    comment = (comment or "").strip()[:COMMENT_MAX]
    default_ttl = current_app.config["DEFAULT_TTL"]

    if rtype in MANAGED_TYPES:
        raise ValidationError(
            f"{rtype} records are maintained by PowerDNS and cannot be edited here.",
            category="warning",
        )

    valid_ttl, ttl_error = validate_ttl(ttl or default_ttl)
    problems = [ttl_error] if ttl_error else []

    # Existing types at this name, so CNAME conflicts are caught before the API
    # rejects them with a less helpful message.
    existing_types: set[str] = set()
    try:
        for rrset in client.zone_rrsets(zone_id):
            if canonical(rrset.name) == name and rrset.type != rtype:
                existing_types.add(rrset.type)
    except PdnsError as exc:
        log.warning("could not pre-check zone %s: %s", zone_id, exc)

    problems.extend(validate_rrset(name, rtype, contents, zone_name, existing_types))
    if problems:
        raise ValidationError(problems)

    # The (name, type) a rename leaves behind, so its PTRs can be retired
    # after the write succeeds.
    previous_pair: tuple[str, str] | None = None

    try:
        # A rename is a delete of the old set plus a write of the new one;
        # PowerDNS has no rename operation. Both go in one PATCH so a rejected
        # write leaves the original set in place.
        if original_name and original_type:
            original_absolute = absolute_name(original_name, zone_name)
            if (original_absolute, original_type) != (name, rtype):
                previous_pair = (original_absolute, original_type)

        client.replace_rrset(
            zone_id,
            name=name,
            rtype=rtype,
            ttl=valid_ttl,
            contents=contents,
            disabled=disabled,
            comment=comment,
            account=user.username,
            replaces=previous_pair,
        )
    except PdnsError as exc:
        log.error("could not save %s %s in %s: %s", rtype, name, zone_id, exc)
        audit.record(
            "record.save",
            target=f"{name} {rtype}",
            detail=str(exc),
            actor=user,
            success=False,
            via=via,
        )
        raise UpstreamError.from_pdns(exc) from exc

    audit.record(
        "record.save",
        target=f"{name} {rtype}",
        detail=f"ttl={valid_ttl} records={len(contents)}" + (" disabled" if disabled else ""),
        actor=user,
        via=via,
    )
    result = Outcome()
    result.notice(f"{relative_name(name, zone_name)} {rtype} has been saved.")

    if rtype in reverse.ADDRESS_TYPES or previous_pair is not None:
        result.extend(
            sync_reverse(
                client,
                user,
                zone=zone_name,
                name=name,
                rtype=rtype,
                ttl=valid_ttl,
                contents=contents,
                # A disabled record answers nothing, so a PTR pointing at it
                # would be a dangling answer; it is retired until it comes back.
                enabled=sync_ptr and not disabled,
                previous=previous_pair,
                via=via,
            )
        )
    if rtype == "PTR":
        result.extend(unlink_edited_ptr(name, contents))
    if previous_pair is not None and previous_pair[1] == "PTR":
        reverse.forget_ptr(previous_pair[0])
    return result


def delete_record(
    user: User,
    client: PdnsClient,
    zone_id: str,
    *,
    rtype: str,
    name: str,
    via: str = audit.VIA_UI,
) -> Outcome:
    """Delete one record set, and any PTRs it owned."""
    zone_name = canonical(zone_id)
    require_zone(user, zone_name)

    rtype = (rtype or "").upper().strip()
    name = absolute_name(name or "", zone_name)

    if rtype == "SOA":
        raise ValidationError(
            "The SOA record cannot be deleted; edit it instead.", category="warning"
        )
    if rtype in MANAGED_TYPES:
        raise ValidationError(f"{rtype} records are maintained by PowerDNS.", category="warning")

    try:
        client.delete_rrset(zone_id, name, rtype)
    except PdnsError as exc:
        log.error("could not delete %s %s from %s: %s", rtype, name, zone_id, exc)
        audit.record(
            "record.delete",
            target=f"{name} {rtype}",
            detail=str(exc),
            actor=user,
            success=False,
            via=via,
        )
        raise UpstreamError.from_pdns(exc) from exc

    audit.record("record.delete", target=f"{name} {rtype}", actor=user, via=via)
    result = Outcome()
    result.notice(f"{relative_name(name, zone_name)} {rtype} has been deleted.")

    if rtype in reverse.ADDRESS_TYPES:
        # The forward record is gone, so any PTR the panel created for it now
        # answers with a name that resolves to nothing.
        result.extend(
            sync_reverse(
                client,
                user,
                zone=zone_name,
                name=name,
                rtype=rtype,
                ttl=current_app.config["DEFAULT_TTL"],
                contents=[],
                enabled=False,
                via=via,
            )
        )
    elif rtype == "PTR":
        reverse.forget_ptr(name)
    return result
