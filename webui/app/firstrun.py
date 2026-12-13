"""First-run state: is there anyone yet, and the token that guards setup.

A fresh install has no users. Until the first administrator exists the panel
sends every request to the setup wizard (``views/setup.py``) rather than to a
sign-in page nobody can get past.

The wizard is unauthenticated by necessity, so whoever reaches it first could
claim the instance. The setup token closes that window: the container prints a
one-time token in its log at start-up, and the first step will not create an
account without it. Only someone who can read the container's log -- which is
to say whoever runs it -- can finish setup.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets

from sqlalchemy import func, select

from .database import get_session
from .models import AppSetting, User

log = logging.getLogger(__name__)

SETUP_TOKEN_KEY = "setup.token_sha256"


def user_count() -> int:
    return get_session().scalar(select(func.count()).select_from(User)) or 0


def setup_required() -> bool:
    """True while nobody can sign in with a local account yet."""
    return user_count() == 0


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_setup_token() -> str:
    """Create, store and return a fresh setup token.

    ``SETUP_TOKEN`` in the environment is used verbatim when set, so automated
    installs (CI, configuration management) can complete setup without
    scraping the log. Each call replaces the previous token: a restart before
    setup is finished invalidates the token printed by the last start.
    """
    token = (os.environ.get("SETUP_TOKEN") or "").strip() or secrets.token_urlsafe(18)
    db = get_session()
    row = db.get(AppSetting, SETUP_TOKEN_KEY)
    if row is None:
        row = AppSetting(key=SETUP_TOKEN_KEY, value=_digest(token))
        db.add(row)
    else:
        row.value = _digest(token)
    db.commit()
    return token


def ensure_setup_token() -> str | None:
    """Issue a token if none is stored yet; return it only when newly issued."""
    if get_session().get(AppSetting, SETUP_TOKEN_KEY) is not None:
        return None
    return issue_setup_token()


def verify_setup_token(candidate: str) -> bool:
    row = get_session().get(AppSetting, SETUP_TOKEN_KEY)
    if row is None or not candidate:
        return False
    return hmac.compare_digest(row.value, _digest(candidate.strip()))


def clear_setup_token() -> None:
    db = get_session()
    row = db.get(AppSetting, SETUP_TOKEN_KEY)
    if row is not None:
        db.delete(row)
        db.commit()


def announce_setup_token(token: str, base_url: str = "") -> None:
    """Log the token where an operator running `docker compose logs` sees it."""
    where = f"{base_url.rstrip('/')}/setup" if base_url else "http://<this host>:9191/setup"
    bar = "=" * 64
    log.warning(
        "\n%s\n  Nomina has no administrator yet.\n"
        "  Open %s and enter this setup token:\n\n      %s\n\n"
        "  The token changes every time the container starts until setup is done.\n%s",
        bar,
        where,
        token,
        bar,
    )
