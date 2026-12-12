"""Icon names: Font Awesome Free, with the Tabler names of 1.x still accepted.

The panel used Tabler icons until 2.0. Sign-in providers stored their icon as a
Tabler class name (``ti-brand-github``) in the database and in
``OAUTH_<NAME>_ICON``, so a 1.x configuration has to keep rendering after the
upgrade. ``icon_class`` turns whatever was stored into a complete Font Awesome
class string.
"""

from __future__ import annotations

import re

DEFAULT_ICON = "fa-solid fa-key"

# Tabler name (without "ti-") -> Font Awesome class string. Covers every icon
# the 1.x templates used plus the ones an administrator was likely to pick for
# a sign-in button.
TABLER_TO_FA: dict[str, str] = {
    "key": "fa-solid fa-key",
    "lock": "fa-solid fa-lock",
    "lock-open": "fa-solid fa-lock-open",
    "shield-lock": "fa-solid fa-shield-halved",
    "server": "fa-solid fa-server",
    "user": "fa-solid fa-user",
    "users": "fa-solid fa-users",
    "login": "fa-solid fa-right-to-bracket",
    "world": "fa-solid fa-globe",
    "world-www": "fa-solid fa-globe",
    "building": "fa-solid fa-building",
    "id": "fa-solid fa-id-card",
    "id-badge": "fa-solid fa-id-badge",
    "fingerprint": "fa-solid fa-fingerprint",
    "cloud": "fa-solid fa-cloud",
}

# Tabler's brand icons are "ti-brand-<name>"; Font Awesome's are
# "fa-brands fa-<name>". The names mostly agree; these are the exceptions.
BRAND_RENAMES: dict[str, str] = {
    "windows": "microsoft",
    "azure": "microsoft",
    "office": "microsoft",
    "gitlab": "gitlab",
    "okta": "okta",
    "auth0": "lock",
}

_SAFE = re.compile(r"^[a-z0-9 -]+$")
_STYLES = ("fa-solid", "fa-regular", "fa-brands")


def icon_class(value: str | None) -> str:
    """Return a full Font Awesome class string for a stored icon name.

    Accepted forms: ``fa-brands fa-github`` (used as is), ``fa-github`` or
    ``github`` (solid style assumed, brands detected for ``ti-brand-*``), and
    any 1.x Tabler name such as ``ti-brand-github`` or ``ti-key``. Anything
    unrecognised, or containing characters that do not belong in a class
    attribute, falls back to a key.
    """
    raw = (value or "").strip().lower()
    if not raw or not _SAFE.match(raw):
        return DEFAULT_ICON

    if raw.startswith("ti-"):
        name = raw[3:]
        if name.startswith("brand-"):
            brand = name[len("brand-") :]
            brand = BRAND_RENAMES.get(brand, brand)
            if brand == "lock":
                return "fa-solid fa-lock"
            return f"fa-brands fa-{brand}"
        return TABLER_TO_FA.get(name, DEFAULT_ICON)

    parts = raw.split()
    if any(part in _STYLES for part in parts):
        return raw
    if raw.startswith("fa-"):
        return f"fa-solid {raw}"
    return f"fa-solid fa-{raw}"
