"""Icon names: Font Awesome, with 1.x Tabler names still rendering."""

from __future__ import annotations

import pytest

from app.icons import DEFAULT_ICON, icon_class


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("ti-brand-github", "fa-brands fa-github"),
        ("ti-brand-windows", "fa-brands fa-microsoft"),
        ("ti-key", "fa-solid fa-key"),
        ("ti-shield-lock", "fa-solid fa-shield-halved"),
        ("ti-something-unknown", DEFAULT_ICON),
        ("fa-brands fa-gitlab", "fa-brands fa-gitlab"),
        ("fa-building", "fa-solid fa-building"),
        ("building", "fa-solid fa-building"),
        ("", DEFAULT_ICON),
        (None, DEFAULT_ICON),
        ('fa-key" onclick="x', DEFAULT_ICON),
    ],
)
def test_icon_class(stored, expected):
    assert icon_class(stored) == expected
