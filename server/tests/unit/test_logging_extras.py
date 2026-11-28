"""Log calls never pass reserved LogRecord attributes in ``extra`` (logging raises KeyError for them)."""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import sonara

RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


def test_no_reserved_keys_in_log_extras() -> None:
    offenders = []
    for path in Path(sonara.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "extra" and isinstance(keyword.value, ast.Dict):
                    offenders += [f"{path.name}:{node.lineno} {key.value}" for key in keyword.value.keys
                                  if isinstance(key, ast.Constant) and key.value in RESERVED]  # fmt: skip
    assert offenders == []


def test_webhook_address_hints_hide_tokens() -> None:
    from sonara.services.webhooks import hint

    assert (
        hint("generic", "https://hooks.slack.com/services/T000/B000/XXXX")
        == "https://hooks.slack.com/services/…"
    )
    assert hint("generic", "https://example.org/hook?token=abc") == "https://example.org/hook?…"
    assert hint("generic", "http://10.0.0.5:8080/") == "http://10.0.0.5:8080"
