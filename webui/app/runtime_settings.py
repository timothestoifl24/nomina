"""Settings an administrator can change in the panel, stored in app_settings.

The environment stays the place for anything that needs a restart to apply.
These are the few values the setup wizard asks for -- the instance name and
the default nameservers -- which are better chosen in the browser than in an
.env file. A value stored here wins over the environment default.
"""

from __future__ import annotations

from flask import current_app, g

from .database import get_session
from .models import AppSetting

SITE_NAME = "site.name"
DEFAULT_NAMESERVERS = "zones.default_nameservers"


def _cache() -> dict[str, str | None]:
    if "runtime_settings" not in g:
        g.runtime_settings = {}
    return g.runtime_settings


def get(key: str) -> str | None:
    cache = _cache()
    if key not in cache:
        row = get_session().get(AppSetting, key)
        cache[key] = row.value if row is not None else None
    return cache[key]


def put(key: str, value: str) -> None:
    db = get_session()
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value
    db.commit()
    _cache()[key] = value


def site_name() -> str:
    return get(SITE_NAME) or current_app.config["SITE_NAME"]


def default_nameservers() -> list[str]:
    stored = get(DEFAULT_NAMESERVERS)
    if stored is None:
        return list(current_app.config["DEFAULT_NAMESERVERS"])
    return [item.strip() for item in stored.split(",") if item.strip()]
