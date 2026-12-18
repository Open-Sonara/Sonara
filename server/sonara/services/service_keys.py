"""API keys for other services (Last.fm, AcoustID, AudD, ACRCloud, Jamendo, TIDAL, SoundCloud, MusicBrainz and the
single sign-on client secret), set by administrators in Settings → Integrations → API keys.

Each key can also come from its environment variable (``SONARA_LASTFM_API_KEY`` …). The environment wins, and the
page shows such a key as set by the server's environment, which the page can't change. Keys saved on the page live in
``system_settings`` (``service_keys``); secrets there are encrypted with a key derived from Sonara's secret key and
are never sent back to the browser. ``get(name)`` serves both to the rest of the server, from a short per-process
cache (``CACHE_S``), so a key saved in the API process reaches the workers within that time.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import CredentialDecryptionError, decrypt_secret, encrypt_secret
from sonara.core.errors import ValidationFailed
from sonara.services.settings import ServiceKeyStore, get_group, put_group

CACHE_S = 15.0
GROUP = "service_keys"

Source = Literal["environment", "settings"]

ACR_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.acrcloud\.(com|cn)$")
_COUNTRY = re.compile(r"^[A-Za-z]{2}$")
_PRINTABLE = re.compile(r"^[\x21-\x7e]+$")  # keys and ids: no spaces or control characters


@dataclass(frozen=True)
class KeyField:
    name: str  # the setting's name, also the environment variable without SONARA_ (upper-cased)
    label: str
    secret: bool
    required: bool = True
    max_length: int = 200
    hint: str | None = None
    placeholder: str | None = None
    pattern: re.Pattern[str] | None = _PRINTABLE
    pattern_message: str = "can't contain spaces"
    lower: bool = False
    upper: bool = False

    @property
    def env(self) -> str:
        return "SONARA_" + self.name.upper()


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    description: str
    url: str | None  # where to get the key
    fields: tuple[KeyField, ...]


SERVICES: tuple[Service, ...] = (
    Service(
        "lastfm",
        "Last.fm",
        "Last.fm tags fill in genres and suggest moods (with Last.fm ticked under Server settings → Library), and power "
        "Discover sections such as Similar to Your Favorite Songs. With the shared secret, people can send their plays "
        "to Last.fm.",
        "https://www.last.fm/api/account/create",
        (
            KeyField("lastfm_api_key", "API key", secret=True, max_length=64),
            KeyField(
                "lastfm_api_secret",
                "Shared secret",
                secret=True,
                required=False,
                max_length=64,
                hint="Only for scrobbling: with it, people can connect their Last.fm accounts under Settings → "
                "Integrations → Scrobbling. Last.fm shows it next to the API key.",
            ),
        ),
    ),
    Service(
        "acoustid",
        "AcoustID",
        "Looks up unidentified tracks by their fingerprint (Settings → Recognition). Free for non-commercial use.",
        "https://acoustid.org/new-application",
        (KeyField("acoustid_api_key", "Application key", secret=True, max_length=64),),
    ),
    Service(
        "audd",
        "AudD",
        "Paid recognition: gets a 15-second clip when your fingerprint database and AcoustID weren't conclusive.",
        "https://dashboard.audd.io",
        (KeyField("audd_api_token", "API token", secret=True, max_length=200),),
    ),
    Service(
        "acrcloud",
        "ACRCloud",
        "Paid recognition, asked after AudD under the same rule. Use an Audio & Video Recognition project.",
        "https://console.acrcloud.com",
        (
            KeyField(
                "acrcloud_host",
                "Host",
                secret=False,
                max_length=120,
                placeholder="identify-eu-west-1.acrcloud.com",
                pattern=ACR_HOST,
                pattern_message="a host name like identify-eu-west-1.acrcloud.com",
                lower=True,
            ),
            KeyField("acrcloud_access_key", "Access key", secret=False, max_length=100),
            KeyField("acrcloud_access_secret", "Access secret", secret=True, max_length=200),
        ),
    ),
    Service(
        "jamendo",
        "Jamendo",
        "Search, imports and downloads of Jamendo's Creative Commons music. The API is free for non-commercial use.",
        "https://devportal.jamendo.com",
        (KeyField("jamendo_client_id", "Client ID", secret=False, max_length=64),),
    ),
    Service(
        "tidal",
        "TIDAL",
        "TIDAL's catalog (search, links, playlists to import) and connecting TIDAL accounts. Metadata only: TIDAL's "
        "audio is never streamed or downloaded. Register an app at developer.tidal.com.",
        "https://developer.tidal.com/dashboard",
        (
            KeyField("tidal_client_id", "Client ID", secret=False, max_length=100),
            KeyField("tidal_client_secret", "Client secret", secret=True, max_length=200),
            KeyField(
                "tidal_country",
                "Catalog country",
                secret=False,
                required=False,
                max_length=2,
                placeholder="US",
                hint="Two letters (ISO 3166). Empty: US.",
                pattern=_COUNTRY,
                pattern_message="two letters, like US",
                upper=True,
            ),
        ),
    ),
    Service(
        "soundcloud",
        "SoundCloud",
        "Search, playlists and artists' tracks, and downloads of tracks their artists made downloadable. Without it, "
        "single track links are still described. SoundCloud issues apps to Artist Pro subscribers.",
        "https://soundcloud.com/you/apps",
        (
            KeyField("soundcloud_client_id", "Client ID", secret=False, max_length=100),
            KeyField("soundcloud_client_secret", "Client secret", secret=True, max_length=200),
        ),
    ),
    Service(
        "musicbrainz",
        "MusicBrainz",
        "MusicBrainz asks applications to say how to reach their operator. Sent with every request; empty, the "
        "project's page is sent.",
        None,
        (
            KeyField(
                "musicbrainz_contact",
                "Contact",
                secret=False,
                required=False,
                max_length=200,
                placeholder="you@example.com or https://example.com",
                pattern=None,
            ),
        ),
    ),
    Service(
        "oidc",
        "Single sign-on",
        "The client secret of the single sign-on application, if your provider gives you one (Settings → Single "
        "sign-on).",
        None,
        (KeyField("oidc_client_secret", "Client secret", secret=True, required=False, max_length=500),),
    ),
)
FIELDS: dict[str, KeyField] = {f.name: f for s in SERVICES for f in s.fields}

_cache: tuple[float, dict[str, str], set[str]] | None = None
_lock = threading.Lock()


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def from_environment(name: str) -> str | None:
    """The key's environment variable, if it has a value."""
    raw: Any = getattr(get_settings(), name, None)
    if raw is not None and hasattr(raw, "get_secret_value"):
        raw = raw.get_secret_value()
    text = str(raw).strip() if raw is not None else ""
    return text or None


def _decode(store: ServiceKeyStore) -> tuple[dict[str, str], set[str]]:
    """The saved keys in plain text, and the names of secrets that can't be decrypted (the secret key changed)."""
    values = {k: v for k, v in store.values.items() if k in FIELDS and not FIELDS[k].secret and v}
    broken: set[str] = set()
    for name, token in store.secrets.items():
        if name not in FIELDS or not token:
            continue
        try:
            values[name] = decrypt_secret(token.encode("ascii"))
        except (CredentialDecryptionError, UnicodeError, ValueError):
            broken.add(name)
    return values, broken


def _saved() -> tuple[dict[str, str], set[str]]:
    global _cache
    now = time.monotonic()
    cached = _cache
    if cached is not None and now - cached[0] < CACHE_S:
        return cached[1], cached[2]
    from sonara.db.session import session_scope

    with session_scope() as db:
        values, broken = _decode(get_group(db, GROUP, ServiceKeyStore))
    with _lock:
        _cache = (now, values, broken)
    return values, broken


def get(name: str) -> str | None:
    """A key's value: its environment variable, else what an administrator saved, else None."""
    if name not in FIELDS:
        raise KeyError(name)
    env = from_environment(name)
    if env is not None:
        return env
    return _saved()[0].get(name)


def _complete(service: Service, has: Any) -> bool:
    """Every required key has a value (a service with none required: any of its keys)."""
    required = [f for f in service.fields if f.required]
    return all(has(f.name) for f in required) if required else any(has(f.name) for f in service.fields)


def configured(service_id: str) -> bool:
    service = next(s for s in SERVICES if s.id == service_id)
    return _complete(service, get)


# --- the settings page -----------------------------------------------------------------------------------------


def notice(service_id: str) -> str | None:
    """Something the page should say about a service beyond its keys (Last.fm: error 33, the key's owner needs
    Last.fm Pro since 1 December 2026); None when there's nothing."""
    if service_id == "lastfm":
        from sonara.providers.metadata import lastfm

        return lastfm.status_notice()
    return None


def listing(db: Session) -> dict[str, Any]:
    values, broken = _decode(get_group(db, GROUP, ServiceKeyStore))
    services = []
    for service in SERVICES:
        fields = []
        for f in service.fields:
            env = from_environment(f.name)
            saved = values.get(f.name)
            source: Source | None = "environment" if env is not None else "settings" if saved else None
            effective = env if env is not None else saved
            fields.append({
                "name": f.name, "label": f.label, "secret": f.secret, "required": f.required, "env": f.env,
                "source": source, "value": None if f.secret else effective, "hint": f.hint,
                "placeholder": f.placeholder, "max_length": f.max_length,
                "error": "Saved, but it can't be read anymore: Sonara's secret key changed since. Enter it again."
                if f.name in broken and env is None else None,
            })  # fmt: skip
        has = {fl["name"] for fl in fields if fl["source"] is not None}
        services.append({
            "id": service.id, "name": service.name, "description": service.description, "url": service.url,
            "configured": _complete(service, has.__contains__), "fields": fields, "notice": notice(service.id),
        })  # fmt: skip
    return {"services": services}


def _clean(f: KeyField, raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("must be text")
    value = raw.strip()
    if not value:
        return None
    if f.lower:
        value = value.lower()
    if f.upper:
        value = value.upper()
    if len(value) > f.max_length:
        raise ValueError(f"at most {f.max_length} characters")
    if f.pattern is not None and not f.pattern.fullmatch(value):
        raise ValueError(f.pattern_message)
    return value


def update(db: Session, changes: dict[str, Any], *, actor: Any = None) -> list[str]:
    """Save or remove keys (``None`` or empty removes one); returns the names that changed. Keys set by the
    environment can't be changed here."""
    errors: dict[str, list[str]] = {}
    cleaned: dict[str, str | None] = {}
    for name, raw in changes.items():
        f = FIELDS.get(name)
        if f is None:
            errors[f"values.{name}"] = ["not a key Sonara knows"]
            continue
        if from_environment(name) is not None:
            errors[f"values.{name}"] = [
                f"set by {f.env} in the server's environment; change or remove it there"
            ]
            continue
        try:
            cleaned[name] = _clean(f, raw)
        except ValueError as exc:
            errors[f"values.{name}"] = [str(exc)]
    if errors:
        raise ValidationFailed(errors)
    store = get_group(db, GROUP, ServiceKeyStore)
    current, _broken = _decode(store)
    plain = dict(store.values)
    secrets = dict(store.secrets)
    changed: list[str] = []
    for name, value in cleaned.items():
        f = FIELDS[name]
        target = secrets if f.secret else plain
        if value is None:
            if name in target:
                target.pop(name)
                changed.append(name)
            continue
        if current.get(name) == value and name in target:
            continue
        target[name] = encrypt_secret(value).decode("ascii") if f.secret else value
        changed.append(name)
    if changed:
        put_group(db, GROUP, ServiceKeyStore(values=plain, secrets=secrets), actor=actor)
        invalidate()
        _forget_tokens(changed)
    return changed


def _forget_tokens(changed: list[str]) -> None:
    """Access tokens fetched with the old app credentials belong to that app."""
    if any(n.startswith("tidal_client") for n in changed):
        from sonara.providers.catalog import tidal

        tidal.forget_token()
    if any(n.startswith("soundcloud_client") for n in changed):
        from sonara.providers.catalog import soundcloud

        soundcloud.forget_token()


__all__ = ["CACHE_S", "FIELDS", "SERVICES", "KeyField", "Service", "configured", "from_environment", "get", "invalidate",
           "listing", "update"]  # fmt: skip
