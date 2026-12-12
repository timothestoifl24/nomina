"""dnsdist, the front door on port 53 -- only as far as the panel needs it.

The panel does not configure dnsdist; the container renders its configuration
from the environment. It only asks dnsdist's API whether it is up and how much
it has answered, for the dashboard.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DnsdistStatus:
    ok: bool
    detail: str
    queries: int | None = None


def is_configured(config) -> bool:
    return bool(config.get("DNSDIST_API_URL") and config.get("DNSDIST_API_KEY"))


def status(config, timeout: float = 3.0) -> DnsdistStatus:
    """Ask dnsdist for its statistics; never raises."""
    url = f"{config['DNSDIST_API_URL']}/api/v1/servers/localhost/statistics"
    try:
        response = requests.get(
            url, headers={"X-API-Key": config["DNSDIST_API_KEY"]}, timeout=timeout
        )
        response.raise_for_status()
        stats = {item.get("name"): item.get("value") for item in response.json()}
    except (requests.RequestException, ValueError, AttributeError) as exc:
        log.warning("dnsdist is not reachable: %s", exc)
        return DnsdistStatus(ok=False, detail=str(exc))
    queries = stats.get("queries")
    return DnsdistStatus(
        ok=True,
        detail=f"{queries} queries" if queries is not None else "front door",
        queries=int(queries) if isinstance(queries, (int, float)) else None,
    )


def api_get(config, path: str, timeout: float = 5.0):
    """GET a dnsdist API path (``/api/v1/...`` or ``/jsonstat?...``); JSON or text."""
    response = requests.get(
        f"{config['DNSDIST_API_URL']}{path}",
        headers={"X-API-Key": config["DNSDIST_API_KEY"]},
        timeout=timeout,
    )
    response.raise_for_status()
    if "json" in response.headers.get("content-type", ""):
        return response.json()
    return response.text
