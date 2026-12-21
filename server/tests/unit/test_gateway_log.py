"""The gateway's log: secrets that clients send in the address or a header are hidden (deploy/gateway/Caddyfile)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

CADDYFILE = Path(__file__).parents[3] / "deploy" / "gateway" / "Caddyfile"


def _log_block() -> str:
    text = CADDYFILE.read_text(encoding="utf-8")
    start = text.index("\tlog {\n")
    return text[start : text.index("\n\t}\n", start)]


def test_secrets_in_the_address_are_not_logged() -> None:
    block = _log_block()
    assert "format filter {" in block
    hidden = set(re.findall(r"^\s+replace (\S+) REDACTED$", block, re.MULTILINE))
    # Subsonic sign-in (services/subsonic/auth.py), storage events, signed links, sign-in answers, widgets (/api/v1/events).
    assert {"p", "t", "s", "apiKey", "token", "sig", "code", "state", "widget"} <= hidden


def test_secrets_in_headers_are_not_logged() -> None:
    """Caddy hides Cookie and Authorization by itself; these it doesn't know."""
    from sonara.api.v1.blends_guests import GuestToken
    from sonara.services.insights import links
    from sonara.services.visualizer import overlays

    (_, header) = get_args(GuestToken)
    hidden = set(re.findall(r"^\s+request>headers>(\S+) delete$", _log_block(), re.MULTILINE))
    assert {"X-Csrf-Token", header.alias, "Referer"} <= hidden and header.alias == "X-Blend-Guest"
    assert {links.HEADER, overlays.HEADER} <= hidden


def test_every_log_goes_through_the_filter() -> None:
    """No second log that would write whole addresses."""
    directives = re.findall(r"^\s*log\b.*$", CADDYFILE.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(directives) == 1
