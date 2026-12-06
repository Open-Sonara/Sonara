"""Structured logging with secret redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

_SENSITIVE_KEYS = re.compile(
    r"(pass(word)?|secret|token|api[_-]?key|authorization|cookie|credential|session)", re.IGNORECASE
)
# Keys too short to search for inside other names, redacted only when they are the whole key: the Subsonic API's
# salted token (t), salt (s) and password (p) parameters (Phase 38, Sonara Migration).
_SENSITIVE_EXACT_KEYS = frozenset({"t", "s", "p"})
# Values that look like credentials embedded in strings: "password=...", "Bearer xyz", URLs with userinfo.
_INLINE_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1[REDACTED]"),
    (
        re.compile(r"(?i)((?:password|passwd|secret|token|api_key|apikey)\s*[=:]\s*)[^\s&,;]+"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(?i)([a-z][a-z0-9+.-]*://[^:/@\s]+:)[^@/\s]+(@)"), r"\1[REDACTED]\2"),
    # Temporary (presigned) links: their signature, credential and session token are bearer credentials until the
    # link expires. S3 (SigV4 and V2), Google Cloud Storage, Azure SAS, CloudFront and B2 query parameters.
    (
        re.compile(
            r"(?i)([?&](?:x-amz-signature|x-amz-credential|x-amz-security-token|x-goog-signature|x-goog-credential"
            r"|awsaccesskeyid|signature|sig|key-pair-id|policy|authorization)=)[^&\s\"'<>]+"
        ),
        r"\1[REDACTED]",
    ),
    # Phase 38 (Sonara Migration): credentials other music servers take in the query string or a header: Subsonic's
    # t, s and p and OpenSubsonic's apiKey, Plex's X-Plex-Token, Jellyfin's and Emby's api_key and X-Emby-Token.
    (
        re.compile(
            r"(?i)([?&](?:t|s|p|apikey|api_key|x-plex-token|x-emby-token|x-mediabrowser-token|token)=)[^&\s\"'<>]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)((?:x-plex-token|x-emby-token|x-mediabrowser-token|x-emby-authorization|authorization)\s*:\s*)"
            r"[^\s,;]+"
        ),
        r"\1[REDACTED]",
    ),
]

_STANDARD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__.keys()) | {
    "message",
    "asctime",
    "taskName",
}


def redact_text(text: str) -> str:
    for pattern, replacement in _INLINE_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any, key: str | None = None) -> Any:
    """Recursively redact sensitive values in structures destined for logs or audit details."""
    if key is not None and (_SENSITIVE_KEYS.search(key) or key in _SENSITIVE_EXACT_KEYS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Format first, then redact: scrubbing the template alone could swallow "%s" placeholders and
        # leave arguments (possibly secrets) un-redacted or break formatting.
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            message = str(record.msg)
        record.msg = redact_text(message)
        record.args = None
        for attr in list(record.__dict__):
            if attr not in _STANDARD_ATTRS:
                record.__dict__[attr] = redact(record.__dict__[attr], attr)
        rid = request_id_var.get()
        if rid and not hasattr(record, "request_id"):
            record.request_id = rid
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat().replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for attr, value in record.__dict__.items():
            if attr not in _STANDARD_ATTRS and not attr.startswith("_"):
                payload[attr] = value
        if record.exc_info:
            payload["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


class ConsoleFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = {
            k: v for k, v in record.__dict__.items() if k not in _STANDARD_ATTRS and not k.startswith("_")
        }
        if extras:
            base += " " + " ".join(f"{k}={v}" for k, v in extras.items())
        return base


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt == "json" else ConsoleFormatter())
    handler.addFilter(RedactionFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # httpx logs every request URL at INFO; webhook URLs carry their secret in the path. boto3/botocore log signed
    # requests (headers, presigned URLs) at DEBUG.
    for noisy in ("uvicorn.access", "httpx", "httpcore", "boto3", "botocore", "s3transfer", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error", "celery", "alembic"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
