"""The gateway's log: secrets that clients send in the address are hidden (deploy/gateway/Caddyfile)."""

from __future__ import annotations

import re
from pathlib import Path

CADDYFILE = Path(__file__).parents[3] / "deploy" / "gateway" / "Caddyfile"


def _log_block() -> str:
    text = CADDYFILE.read_text(encoding="utf-8")
    start = text.index("\tlog {\n")
    return text[start : text.index("\n\t}\n", start)]


def test_secrets_in_the_address_are_not_logged() -> None:
    block = _log_block()
    assert "format filter {" in block
    hidden = set(re.findall(r"^\s+replace (\S+) REDACTED$", block, re.MULTILINE))
    # Subsonic sign-in (services/subsonic/auth.py), storage events, signed links, sign-in answers.
    assert {"p", "t", "s", "apiKey", "token", "sig", "code", "state"} <= hidden


def test_every_log_goes_through_the_filter() -> None:
    """No second log that would write whole addresses."""
    directives = re.findall(r"^\s*log\b.*$", CADDYFILE.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(directives) == 1
