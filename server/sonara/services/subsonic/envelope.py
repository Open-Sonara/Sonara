"""The ``subsonic-response`` document in XML, JSON and JSONP, from plain Python values.

Handlers return a payload such as ``{"album": {...}}``; this module adds the envelope (``status``, ``version``,
``type``, ``serverVersion``, ``openSubsonic``) and writes it out. The rules, the same for every endpoint:

- ``None`` is left out (in dicts and lists).
- A dict is a JSON object and an XML child element named after its key.
- A list of dicts is a JSON array and repeated XML elements named after the key (``"song": [...]`` → ``<song/>`` …).
- A list of scalars is a JSON array and repeated XML elements with text content (``"isrc": ["X"]`` →
  ``<isrc>X</isrc>``).
- A scalar is a JSON value and an XML attribute. Booleans are ``true``/``false``.
- The key ``value`` is the element's **text content** in XML for the elements ``lyrics``, ``line``, ``cue`` and
  ``genre`` (and an attribute elsewhere); in JSON it is a field like any other.
- In ``artistInfo``, ``artistInfo2`` and ``albumInfo`` the text fields (:data:`TEXT_FIELDS`: ``biography``,
  ``notes``, ``musicBrainzId``, ``lastFmUrl`` and the image links) are XML child elements with text, as Subsonic
  writes them (``<biography>…</biography>``), not attributes.
- Legacy clients (:func:`is_legacy_client`, DSub) don't get the OpenSubsonic fields that break their XML parsers
  (:data:`LEGACY_LEFT_OUT`: ``contributors``, whose nested ``<artist>`` elements DSub takes for the directory itself).
- An empty dict is an empty XML element (``<replayGain/>``); an empty list writes nothing in XML and ``[]`` in JSON.
- Datetimes become ISO 8601 UTC with ``Z``; UUIDs become strings.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from enum import Enum
from typing import Any
from xml.etree.ElementTree import Element, SubElement, tostring

from starlette.responses import Response

from sonara import __version__
from sonara.services.subsonic.errors import MISSING_PARAMETER, SubsonicError

PROTOCOL_VERSION = "1.16.1"
SERVER_TYPE = "sonara"
NAMESPACE = "http://subsonic.org/restapi"
FORMATS = ("xml", "json", "jsonp")
TEXT_ELEMENTS = frozenset({"lyrics", "line", "cue", "genre"})
_INFO_TEXT = frozenset({"musicBrainzId", "lastFmUrl", "smallImageUrl", "mediumImageUrl", "largeImageUrl"})
TEXT_FIELDS: dict[str, frozenset[str]] = {
    "artistInfo": _INFO_TEXT | {"biography"},
    "artistInfo2": _INFO_TEXT | {"biography"},
    "albumInfo": _INFO_TEXT | {"notes"},
}
# Apps (``c``, compared without case) whose parsers predate OpenSubsonic, as Navidrome's ``LegacyClients`` default.
LEGACY_CLIENTS = frozenset({"dsub"})
LEGACY_LEFT_OUT = frozenset({"contributors"})
CALLBACK = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.]{0,63}$")
CONTENT_TYPES = {"xml": "text/xml; charset=utf-8", "json": "application/json", "jsonp": "text/javascript"}

# Characters XML 1.0 can't carry (control characters from odd tags would make the whole document unreadable).
_NOT_XML = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def iso(value: datetime) -> str:
    """ISO 8601 in UTC with ``Z`` (milliseconds): ``2026-12-10T18:04:05.123Z``. A naive datetime is taken as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize(value: Any) -> Any:
    if value is None or isinstance(value, bool | str | int):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Enum):
        return _normalize(value.value)
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            normalized = _normalize(item)
            if normalized is not None:
                out[str(key)] = normalized
        return out
    if isinstance(value, list | tuple):
        return [n for n in (_normalize(item) for item in value) if n is not None]
    return str(value)


def is_legacy_client(client: str | None) -> bool:
    return (client or "").strip().lower() in LEGACY_CLIENTS


def _without(value: Any, keys: frozenset[str]) -> Any:
    if isinstance(value, dict):
        return {k: _without(v, keys) for k, v in value.items() if k not in keys}
    if isinstance(value, list):
        return [_without(item, keys) for item in value]
    return value


def document(
    payload: Mapping[str, Any] | None = None, *, error: SubsonicError | None = None, legacy: bool = False
) -> dict[str, Any]:
    """The ``subsonic-response`` object (normalized): the envelope, then the payload or the error. ``legacy``: leave
    out :data:`LEGACY_LEFT_OUT`."""
    doc: dict[str, Any] = {
        "status": "failed" if error is not None else "ok",
        "version": PROTOCOL_VERSION,
        "type": SERVER_TYPE,
        "serverVersion": __version__,
        "openSubsonic": True,
    }
    if error is not None:
        doc["error"] = error.body()
    elif payload:
        normalized = _normalize(payload)
        for key in ("status", "version", "type", "serverVersion", "openSubsonic", "error"):
            normalized.pop(key, None)  # a payload never overrides the envelope
        doc.update(_without(normalized, LEGACY_LEFT_OUT) if legacy else normalized)
    return doc


def to_json(doc: Mapping[str, Any]) -> bytes:
    return json.dumps(
        {"subsonic-response": doc}, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8", "replace")


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return _NOT_XML.sub("", str(value))


def _fill(element: Element, tag: str, mapping: Mapping[str, Any]) -> None:
    for key, value in mapping.items():
        if isinstance(value, Mapping):
            _fill(SubElement(element, key), key, value)
        elif isinstance(value, list):
            for item in value:
                child = SubElement(element, key)
                if isinstance(item, Mapping):
                    _fill(child, key, item)
                else:
                    child.text = _text(item)
        elif key == "value" and tag in TEXT_ELEMENTS:
            element.text = _text(value)
        elif key in TEXT_FIELDS.get(tag, ()):
            SubElement(element, key).text = _text(value)
        else:
            element.set(key, _text(value))


def to_xml(doc: Mapping[str, Any]) -> bytes:
    root = Element("subsonic-response")
    root.set("xmlns", NAMESPACE)
    _fill(root, "subsonic-response", doc)
    return ('<?xml version="1.0" encoding="UTF-8"?>' + tostring(root, encoding="unicode")).encode(
        "utf-8", "replace"
    )


def check_format(fmt: str | None, callback: str | None) -> str:
    """The response format from ``f`` (``xml`` when missing or unknown). JSONP needs a ``callback`` that is a plain
    JavaScript name (letters, digits, ``_``, ``$`` and dots, at most 64 characters): otherwise code 10 (rendered as
    JSON by the router, since there is no callback to wrap it in)."""
    value = (fmt or "xml").strip().lower()
    if value not in FORMATS:
        return "xml"
    if value == "jsonp" and (not callback or not CALLBACK.match(callback)):
        raise SubsonicError(
            MISSING_PARAMETER, "Parameter callback must be a JavaScript function name for f=jsonp."
        )
    return value


def render(
    fmt: str,
    payload: Mapping[str, Any] | None = None,
    *,
    error: SubsonicError | None = None,
    callback: str | None = None,
    status_code: int = 200,
    legacy: bool = False,
) -> Response:
    """The response for ``fmt`` (``xml``, ``json``, ``jsonp`` with a checked ``callback``). Errors carry their
    ``headers`` (``Retry-After``). ``legacy``: for a legacy client (:func:`is_legacy_client`)."""
    doc = document(payload, error=error, legacy=legacy)
    if fmt == "json" or (fmt == "jsonp" and not callback):
        body, media = to_json(doc), CONTENT_TYPES["json"]
    elif fmt == "jsonp":
        body, media = f"{callback}(".encode() + to_json(doc) + b");", CONTENT_TYPES["jsonp"]
    else:
        body, media = to_xml(doc), CONTENT_TYPES["xml"]
    headers = dict(error.headers) if error is not None and error.headers else None
    return Response(content=body, status_code=status_code, media_type=media, headers=headers)
