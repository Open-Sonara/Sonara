"""Storage credentials: create, resolve, rotate, describe. Values never leave the server.

* ``static``: the access key and secret are encrypted with ``core.crypto`` (and a session token, or a module
  adapter's secret fields, as encrypted JSON in ``extra_encrypted``). ``key_hint`` shows the access key's last
  four characters.
* ``env`` / ``file``: only the names of environment variables or the paths of files (Docker/Kubernetes secrets)
  are stored; values are read when used and never stored. Files must be under ``/run/secrets``, the config folder
  or ``SONARA_STORAGE_SECRET_PATHS``.
* ``none``: anonymous access (public buckets only; Sonara never makes a bucket public).
* ``module``: a module adapter's secret config fields, encrypted as JSON.
* ``gateway`` (Phase 34): the secret a location shares with its cloud gateway, encrypted in ``secret_encrypted``
  (``reference.location_id`` names the location). Never a provider's own credential: it isn't listed, tested or
  activated here (``services/storage/gateway.py`` manages it).

Rotation: add a credential (``pending``) and test it; :func:`activate` makes it active and retires the previous
one; a retired or pending credential can be deleted, the active one can't.

:func:`out` is the only shape that goes into API responses. Audit details carry ids, labels and kinds only.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import CredentialDecryptionError, decrypt_secret, encrypt_secret
from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.paths import is_within
from sonara.core.timeutil import utcnow
from sonara.models import StorageCredential, StorageProvider, User
from sonara.services import audit
from sonara.services.storage.base import AccessDenied

ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
DEFAULT_SECRET_DIRS = (Path("/run/secrets"),)
MAX_SECRET_FILE_BYTES = 64 * 1024


@dataclass(frozen=True)
class CredentialInput:
    """What a person typed (``POST /storage/providers`` ``credential``). Never logged or stored as is."""

    kind: str
    label: str = ""
    access_key_id: str | None = None
    secret_access_key: str | None = None
    session_token: str | None = None
    access_key_env: str | None = None
    secret_env: str | None = None
    access_key_file: str | None = None
    secret_file: str | None = None
    values: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:  # never print values
        return f"CredentialInput(kind={self.kind!r}, label={self.label!r})"


@dataclass(frozen=True)
class ResolvedCredential:
    """Usable values for one call path. Lives in memory only; ``repr`` hides everything."""

    id: Any
    kind: str
    access_key: str | None = None
    secret: str | None = None
    session_token: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:
        return f"ResolvedCredential(id={self.id!r}, kind={self.kind!r})"


def hint(access_key: str | None) -> str | None:
    if not access_key:
        return None
    return "…" + access_key[-4:] if len(access_key) > 4 else "…"


def secret_dirs() -> list[Path]:
    settings = get_settings()
    return [*DEFAULT_SECRET_DIRS, settings.resolved_config_dir, *settings.storage_secret_paths]


def _check_file(path: str, field_name: str) -> str:
    candidate = Path(path)
    if not path or "\x00" in path or not (candidate.is_absolute() or path.startswith("/")):
        raise ValidationFailed({field_name: ["must be an absolute path"]})
    real = Path(os.path.realpath(candidate))
    for base in secret_dirs():
        if is_within(real, Path(os.path.realpath(base))):
            return str(candidate)
    raise ValidationFailed(
        {field_name: ["must be under /run/secrets, the config folder or SONARA_STORAGE_SECRET_PATHS"]}
    )


def _check_env(name: str | None, field_name: str) -> str:
    if not name or not ENV_NAME.match(name):
        raise ValidationFailed({field_name: ["must be an environment variable name (letters, digits, _)"]})
    if name.upper().startswith("SONARA_") and not name.upper().startswith("SONARA_STORAGE_"):
        # Sonara's own settings (the secret key, the database password) aren't storage credentials; names like
        # SONARA_STORAGE_<anything> are fine.
        raise ValidationFailed({field_name: ["can't be one of Sonara's own settings"]})
    return name


def _required(value: str | None, field_name: str, limit: int = 4096) -> str:
    text = (value or "").strip()
    if not text:
        raise ValidationFailed({field_name: ["is required"]})
    if len(text) > limit or any(ord(c) < 0x20 for c in text):
        raise ValidationFailed({field_name: ["isn't valid"]})
    return text


def validate(spec: CredentialInput) -> None:
    """Check a credential's shape without storing it (``POST /storage/test`` and :func:`create`)."""
    if spec.kind == "static":
        _required(spec.access_key_id, "credential.access_key_id", 256)
        _required(spec.secret_access_key, "credential.secret_access_key")
    elif spec.kind == "env":
        _check_env(spec.access_key_env, "credential.access_key_env")
        _check_env(spec.secret_env, "credential.secret_env")
    elif spec.kind == "file":
        _check_file(spec.access_key_file or "", "credential.access_key_file")
        _check_file(spec.secret_file or "", "credential.secret_file")
    elif spec.kind == "module":
        if len(json.dumps(spec.values, default=str)) > 16 * 1024:
            raise ValidationFailed({"credential.values": ["are too large"]})
    elif spec.kind != "none":
        raise ValidationFailed({"credential.kind": ["must be static, env, file, none or module"]})


def create(
    db: Session,
    provider: StorageProvider,
    spec: CredentialInput,
    *,
    actor: User | None,
    state: str = "pending",
) -> StorageCredential:
    validate(spec)
    label = (spec.label or "").strip()[:100]
    cred = StorageCredential(provider_id=provider.id, kind=spec.kind, state=state, label=label,
                             created_by_id=actor.id if actor else None)  # fmt: skip
    if spec.kind == "static":
        access_key = _required(spec.access_key_id, "credential.access_key_id", 256)
        cred.access_key_encrypted = encrypt_secret(access_key)
        cred.secret_encrypted = encrypt_secret(
            _required(spec.secret_access_key, "credential.secret_access_key")
        )
        if spec.session_token:
            cred.extra_encrypted = encrypt_secret(json.dumps({"session_token": spec.session_token.strip()}))
        cred.key_hint = hint(access_key)
    elif spec.kind == "env":
        cred.reference = {"access_key_env": spec.access_key_env, "secret_env": spec.secret_env}
        cred.key_hint = hint(os.environ.get(spec.access_key_env or ""))
    elif spec.kind == "file":
        cred.reference = {"access_key_file": spec.access_key_file, "secret_file": spec.secret_file}
    elif spec.kind == "module":
        cred.extra_encrypted = encrypt_secret(json.dumps(spec.values, default=str))
    if state == "active":
        cred.activated_at = utcnow()
    db.add(cred)
    db.flush()
    return cred


def _read_env(name: str | None) -> str:
    value = os.environ.get(name or "")
    if not value:
        raise AccessDenied(f"The environment variable {name} isn't set.")
    return value.strip()


def _read_file(path: str | None) -> str:
    if not path:
        raise AccessDenied("No secret file is configured.")
    try:
        real = Path(os.path.realpath(path))
        if not any(is_within(real, Path(os.path.realpath(b))) for b in secret_dirs()):
            raise AccessDenied(f"The secret file {path} isn't in an allowed folder.")
        if real.stat().st_size > MAX_SECRET_FILE_BYTES:
            raise AccessDenied(f"The secret file {path} is too large.")
        value = real.read_text(encoding="utf-8").strip()
    except OSError:
        raise AccessDenied(f"The secret file {path} can't be read.") from None
    if not value:
        raise AccessDenied(f"The secret file {path} is empty.")
    return value


def resolve(cred: StorageCredential | None) -> ResolvedCredential | None:
    """The usable values of a credential (env and file values are read now). Raises :class:`AccessDenied` when
    they can't be read; the message names the variable or file, never a value."""
    if cred is None:
        return None
    try:
        if cred.kind == "static":
            extra = json.loads(decrypt_secret(cred.extra_encrypted)) if cred.extra_encrypted else {}
            return ResolvedCredential(
                id=cred.id,
                kind=cred.kind,
                access_key=decrypt_secret(cred.access_key_encrypted) if cred.access_key_encrypted else None,
                secret=decrypt_secret(cred.secret_encrypted) if cred.secret_encrypted else None,
                session_token=extra.get("session_token"),
                extra=extra,
            )
        if cred.kind == "module":
            extra = json.loads(decrypt_secret(cred.extra_encrypted)) if cred.extra_encrypted else {}
            return ResolvedCredential(id=cred.id, kind=cred.kind, extra=extra)
        if cred.kind == "gateway":
            secret = decrypt_secret(cred.secret_encrypted) if cred.secret_encrypted else None
            return ResolvedCredential(id=cred.id, kind=cred.kind, secret=secret)
    except (CredentialDecryptionError, ValueError):
        raise AccessDenied("The stored credentials can't be decrypted (was the secret key changed?). "
                           "Add them again.") from None  # fmt: skip
    ref = cred.reference or {}
    if cred.kind == "env":
        return ResolvedCredential(id=cred.id, kind=cred.kind, access_key=_read_env(ref.get("access_key_env")),
                                  secret=_read_env(ref.get("secret_env")))  # fmt: skip
    if cred.kind == "file":
        return ResolvedCredential(id=cred.id, kind=cred.kind, access_key=_read_file(ref.get("access_key_file")),
                                  secret=_read_file(ref.get("secret_file")))  # fmt: skip
    return ResolvedCredential(id=cred.id, kind="none")


def resolve_input(spec: CredentialInput) -> ResolvedCredential:
    """Values of a credential that isn't saved (``POST /storage/test``)."""
    validate(spec)
    if spec.kind == "static":
        return ResolvedCredential(id=None, kind="static", access_key=(spec.access_key_id or "").strip(),
                                  secret=(spec.secret_access_key or "").strip(),
                                  session_token=(spec.session_token or "").strip() or None)  # fmt: skip
    if spec.kind == "env":
        return ResolvedCredential(id=None, kind="env", access_key=_read_env(spec.access_key_env),
                                  secret=_read_env(spec.secret_env))  # fmt: skip
    if spec.kind == "file":
        return ResolvedCredential(id=None, kind="file", access_key=_read_file(spec.access_key_file),
                                  secret=_read_file(spec.secret_file))  # fmt: skip
    if spec.kind == "module":
        return ResolvedCredential(id=None, kind="module", extra=dict(spec.values))
    return ResolvedCredential(id=None, kind="none")


def active(db: Session, provider: StorageProvider) -> StorageCredential | None:
    return db.get(StorageCredential, provider.credential_id) if provider.credential_id else None


def list_for(db: Session, provider: StorageProvider) -> list[StorageCredential]:
    """The provider's own credentials (gateway secrets belong to locations and aren't listed)."""
    return list(db.scalars(select(StorageCredential)
                           .where(StorageCredential.provider_id == provider.id, StorageCredential.kind != "gateway")
                           .order_by(StorageCredential.created_at, StorageCredential.id)))  # fmt: skip


def get(db: Session, provider: StorageProvider, credential_id: Any) -> StorageCredential:
    from sonara.core.errors import NotFound

    cred = db.get(StorageCredential, credential_id)
    if cred is None or cred.provider_id != provider.id or cred.kind == "gateway":
        raise NotFound("Credential not found.")
    return cred


def activate(
    db: Session,
    provider: StorageProvider,
    cred: StorageCredential,
    *,
    actor: User | None,
    ip_address: str | None = None,
) -> StorageCredential:
    """Make ``cred`` the provider's credential and retire the previous one. Cached clients are dropped."""
    if cred.state == "retired":
        raise Conflict("A retired credential can't be used again. Add it as a new credential.")
    now = utcnow()
    previous = active(db, provider)
    if previous is not None and previous.id != cred.id:
        previous.state, previous.retired_at = "retired", now
        db.flush()  # the partial unique index allows one active credential per provider
    cred.state, cred.activated_at = "active", now
    provider.credential_id = cred.id
    provider.updated_at = now
    db.flush()
    from sonara.services.storage import registry

    registry.forget(provider.id)
    audit.record(db, "storage.credential.activate", actor=actor, target_type="storage_provider",
                 target_id=provider.id, ip_address=ip_address,
                 details={"provider": provider.name, "credential_id": str(cred.id), "label": cred.label,
                          "kind": cred.kind,
                          "retired_credential_id": str(previous.id) if previous and previous.id != cred.id else None})  # fmt: skip
    return cred


def delete(
    db: Session,
    provider: StorageProvider,
    cred: StorageCredential,
    *,
    actor: User | None,
    ip_address: str | None = None,
) -> None:
    if cred.state == "active" or provider.credential_id == cred.id:
        raise Conflict("The active credential can't be deleted. Activate another credential first.")
    audit.record(db, "storage.credential.delete", actor=actor, target_type="storage_provider", target_id=provider.id,
                 ip_address=ip_address, details={"provider": provider.name, "credential_id": str(cred.id),
                                                 "label": cred.label, "kind": cred.kind, "state": cred.state})  # fmt: skip
    db.delete(cred)
    db.flush()


def mark_used(db: Session, cred_id: Any) -> None:
    """Record that a credential was used (at most once an hour, so reads stay cheap)."""
    cred = db.get(StorageCredential, cred_id)
    now = utcnow()
    if cred is not None and (cred.last_used_at is None or (now - cred.last_used_at).total_seconds() > 3600):
        cred.last_used_at = now


def out(cred: StorageCredential) -> dict[str, Any]:
    """The credential as API responses show it: no value, only safe descriptions."""
    ref = {k: v for k, v in (cred.reference or {}).items()
           if k in ("access_key_env", "secret_env", "access_key_file", "secret_file") and v}  # fmt: skip
    return {"id": cred.id, "label": cred.label, "kind": cred.kind, "state": cred.state, "key_hint": cred.key_hint,
            "reference": ref, "created_at": cred.created_at, "activated_at": cred.activated_at,
            "last_used_at": cred.last_used_at}  # fmt: skip
