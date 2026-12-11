"""Vault encryption keys (``vault_keys``) and destination naming keys, server side.

* A key is an age X25519 identity generated here; ``identity_encrypted`` is its secret encrypted with the instance
  secret (Fernet, ``core.crypto``). ``load_identity`` decrypts it for workers and the command line; it is never
  returned by the API except once in the recovery kit.
* A key has an **independent recovery path** (``has_independent_recovery``) when an offline recipient was added (an
  ``age1…`` public key whose private part Sonara never sees; the key file is written to destinations as
  ``keys/<key_id>.offline.age``), a recovery passphrase was set (``keys/<key_id>.pass.age``; the passphrase is never
  stored), or the recovery kit was downloaded. Until then the alert ``key_not_exported`` stays open and remote
  destinations can't use the key (``require_usable``).
* Each encrypted destination has its own naming key (32 random bytes, Fernet-encrypted in
  ``vault_destinations.naming_key_encrypted``) for HMAC object names.
* ``encryption_for(db, destination)`` is what the repository functions need.

Routes, texts and rotation jobs are the recovery builder's (BR); everything here is audited (``vault.key.*``) and
never logs key material.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import BadRequest, Conflict
from sonara.core.timeutil import utcnow
from sonara.models import User, VaultDestination, VaultKey
from sonara.services import audit
from sonara.services.vault import alerts, crypto
from sonara.services.vault.repository import NONE, Encryption

logger = logging.getLogger("sonara.vault.keys")

MAX_OFFLINE_RECIPIENTS = 10

__all__ = [
    "KeyUnavailable",
    "active_key",
    "add_offline_recipient",
    "all_identities",
    "create_key",
    "destinations_using",
    "encryption_for",
    "ensure_naming_key",
    "get_key",
    "has_independent_recovery",
    "key_file",
    "load_identity",
    "naming_key",
    "new_key_id",
    "publish_key_files",
    "recovery_kit",
    "recovery_paths",
    "remove_offline_recipient",
    "require_usable",
    "retire_key",
    "set_passphrase",
]


class KeyUnavailable(Exception):
    """The key a destination needs is missing or can't be decrypted (the instance secret changed)."""


def new_key_id() -> str:
    """A public key id: ``vk_`` and 10 hex characters."""
    return f"vk_{secrets.token_hex(5)}"


def _subject(key: VaultKey) -> tuple[str, str]:
    return ("vault_key", key.key_id)


def create_key(db: Session, *, label: str, actor: User | None = None) -> VaultKey:
    """Generate a new active key. It has no independent recovery path yet: the ``key_not_exported`` alert opens."""
    label = (label or "").strip()[:100] or "Vault key"
    generated = crypto.generate_identity()
    key = VaultKey(key_id=new_key_id(), label=label, recipient=generated.recipient,
                   identity_encrypted=encrypt_secret(generated.identity), status="active",
                   created_by_id=actor.id if actor else None)  # fmt: skip
    db.add(key)
    db.flush()
    audit.record(db, "vault.key.create", actor=actor, target_type="vault_key", target_id=key.key_id,
                 details={"label": label})  # fmt: skip
    alerts.open_alert(db, "key_not_exported", _subject(key),
                      f"The encryption key “{label}” has no copy outside Sonara yet. Download the recovery kit, set "
                      "a recovery passphrase or add an offline key, or encrypted backups can't be restored after "
                      "losing this server.", details={"key_id": key.key_id})  # fmt: skip
    return key


def active_key(db: Session) -> VaultKey | None:
    """The newest active key (None: no key yet)."""
    return db.scalar(
        select(VaultKey).where(VaultKey.status == "active").order_by(VaultKey.created_at.desc()).limit(1)
    )


def get_key(db: Session, key_id: str) -> VaultKey | None:
    """A key by its public id (``vk_…``)."""
    return db.scalar(select(VaultKey).where(VaultKey.key_id == key_id))


def load_identity(key: VaultKey) -> str:
    """The key's secret identity (``AGE-SECRET-KEY-1…``). Server side only: never log it or return it."""
    try:
        return decrypt_secret(key.identity_encrypted)
    except Exception as exc:
        raise KeyUnavailable(
            f"The encryption key {key.key_id} can't be decrypted (the instance secret changed?)."
        ) from exc


def all_identities(db: Session) -> list[str]:
    """Every key's identity, active first (to read objects written with retired keys). Unreadable keys are
    skipped and logged."""
    identities: list[str] = []
    for key in db.scalars(select(VaultKey).order_by(VaultKey.status, VaultKey.created_at.desc())):
        try:
            identities.append(load_identity(key))
        except KeyUnavailable:
            logger.warning("vault key %s can't be decrypted", key.key_id)
    return identities


def recovery_paths(key: VaultKey) -> list[str]:
    """The key's independent recovery paths: ``offline``, ``passphrase``, ``kit``."""
    found = []
    if key.offline_recipients:
        found.append("offline")
    if key.passphrase_set_at is not None:
        found.append("passphrase")
    if key.kit_exported_at is not None:
        found.append("kit")
    return found


def has_independent_recovery(key: VaultKey) -> bool:
    return bool(recovery_paths(key))


def require_usable(key: VaultKey, destination: VaultDestination) -> None:
    """Refuse encrypting a remote destination with a key that has no independent recovery path (``Conflict``,
    reason ``key_not_exported``). The built-in destination may use any key."""
    if key.status != "active":
        raise Conflict("Retired keys can't encrypt new backups.", details={"reason": "key_retired"})
    if destination.kind != "builtin" and not has_independent_recovery(key):
        raise Conflict(
            "Save a copy of the key first (recovery kit, recovery passphrase or offline key): otherwise these "
            "backups couldn't be restored after losing this server.",
            details={"reason": "key_not_exported", "key_id": key.key_id},
        )


def _recovered(db: Session, key: VaultKey) -> None:
    if has_independent_recovery(key):
        alerts.resolve(db, "key_not_exported", _subject(key))


# --- naming keys ---------------------------------------------------------------------------------------------------


def naming_key(destination: VaultDestination) -> bytes | None:
    """The destination's naming key (None while it has none)."""
    if destination.naming_key_encrypted is None:
        return None
    try:
        return bytes.fromhex(decrypt_secret(destination.naming_key_encrypted))
    except Exception as exc:
        raise KeyUnavailable("The destination's naming key can't be decrypted.") from exc


def ensure_naming_key(db: Session, destination: VaultDestination) -> bytes:
    """The destination's naming key, generated on first use."""
    existing = naming_key(destination)
    if existing is not None:
        return existing
    value = crypto.new_naming_key()
    destination.naming_key_encrypted = encrypt_secret(value.hex())
    db.flush()
    return value


def destinations_using(db: Session, key: VaultKey) -> list[VaultDestination]:
    return list(db.scalars(select(VaultDestination).where(VaultDestination.key_id == key.id,
                                                          VaultDestination.encryption == "age")
                           .order_by(VaultDestination.created_at)))  # fmt: skip


def encryption_for(db: Session, destination: VaultDestination, *, reading: bool = False) -> Encryption:
    """The encryption context of a destination's repository: its key's recipient (new data), every key's identity
    (reading) and its naming key. Unencrypted destinations get ``NONE``. Raises ``KeyUnavailable`` when an
    encrypted destination's key is missing, unless ``reading`` (then every known identity is tried)."""
    if destination.encryption != "age":
        return NONE
    key = db.get(VaultKey, destination.key_id) if destination.key_id else None
    if key is None and not reading:
        raise KeyUnavailable("The destination's encryption key is missing.")
    identities = tuple(all_identities(db))
    if not identities:
        raise KeyUnavailable("No encryption key is available.")
    return Encryption(key_id=key.key_id if key else None, recipient=key.recipient if key else None,
                      identities=identities, naming_key=naming_key(destination))  # fmt: skip


# --- key files and recovery paths ---------------------------------------------------------------------------------


def key_file(db: Session, key: VaultKey, destination: VaultDestination | None = None) -> bytes:
    """The key file JSON: the identity and, for ``destination``, its repository's naming key. Holds the secret:
    encrypt it before it leaves memory."""
    destinations = [destination] if destination is not None else destinations_using(db, key)
    return crypto.build_key_file(
        key_id=key.key_id, identity=load_identity(key),
        naming_key=naming_key(destination) if destination is not None else None,
        repository_ids=[str(d.repository_id) for d in destinations],
    )  # fmt: skip


def publish_key_files(
    db: Session, key: VaultKey, destinations: Iterable[VaultDestination] | None = None
) -> dict[str, int]:
    """Write the key's public info and its offline/passphrase key files to every destination using it (or the
    given ones) and list the key in their headers. Failures are counted and logged per destination, never raised.
    Small data: fine in a request."""
    from sonara.services.vault import repository
    from sonara.services.vault.store import StoreError, open_store

    result = {"written": 0, "failed": 0}
    offline = [str(r.get("recipient")) for r in key.offline_recipients or [] if r.get("recipient")]
    for destination in destinations if destinations is not None else destinations_using(db, key):
        try:
            store = open_store(db, destination)
            repository.write_key_files(store, key_id=key.key_id, recipient=key.recipient, created_at=key.created_at,
                                       key_file=key_file(db, key, destination) if offline else None,
                                       offline_recipients=offline, passphrase_blob=key.passphrase_wrapped)  # fmt: skip
            header = repository.read_header(store)
            if header is not None and key.key_id not in header.keys:
                header.keys.append(key.key_id)
                repository.write_header(store, header)
            result["written"] += 1
        except (StoreError, repository.RepositoryError, crypto.CryptoError, KeyUnavailable):
            logger.warning(
                "vault key files couldn't be written to destination %s", destination.id, exc_info=True
            )
            result["failed"] += 1
    return result


def add_offline_recipient(db: Session, key: VaultKey, *, label: str, recipient: str,
                          actor: User | None = None) -> dict[str, Any]:  # fmt: skip
    """Add an offline recipient (``age1…`` from ``age-keygen``; Sonara never sees its private part) and write
    ``keys/<key_id>.offline.age`` to the key's destinations. Returns the stored entry."""
    try:
        parsed = crypto.parse_recipient(recipient)
    except crypto.CryptoError as exc:
        raise BadRequest(str(exc), details={"field": "recipient"}) from None
    current = list(key.offline_recipients or [])
    if any(r.get("recipient") == parsed for r in current):
        raise Conflict("This offline key is already added.")
    if len(current) >= MAX_OFFLINE_RECIPIENTS:
        raise Conflict(f"A key can have at most {MAX_OFFLINE_RECIPIENTS} offline keys.")
    entry = {"label": (label or "").strip()[:100] or "Offline key", "recipient": parsed,
             "added_at": utcnow().isoformat()}  # fmt: skip
    key.offline_recipients = [*current, entry]
    db.flush()
    audit.record(db, "vault.key.offline_added", actor=actor, target_type="vault_key", target_id=key.key_id,
                 details={"label": entry["label"]})  # fmt: skip
    _recovered(db, key)
    publish_key_files(db, key)
    return entry


def remove_offline_recipient(
    db: Session, key: VaultKey, recipient: str, *, actor: User | None = None
) -> None:
    current = list(key.offline_recipients or [])
    kept = [r for r in current if r.get("recipient") != recipient]
    if len(kept) == len(current):
        raise BadRequest("This offline key isn't added.")
    key.offline_recipients = kept
    db.flush()
    audit.record(db, "vault.key.offline_removed", actor=actor, target_type="vault_key", target_id=key.key_id)
    if not has_independent_recovery(key):
        alerts.open_alert(db, "key_not_exported", _subject(key),
                          f"The encryption key “{key.label}” has no copy outside Sonara anymore.",
                          details={"key_id": key.key_id})  # fmt: skip
    publish_key_files(db, key)


def set_passphrase(db: Session, key: VaultKey, passphrase: str, *, actor: User | None = None) -> None:
    """Set (or replace) the recovery passphrase: the key file without naming keys is wrapped with it (age scrypt,
    about a second of work) and written to the key's destinations as ``keys/<key_id>.pass.age``. The passphrase is
    never stored or logged. Recovery doesn't need naming keys (they only name new objects)."""
    try:
        blob = crypto.wrap_key_file_passphrase(key_file(db, key), passphrase)
    except crypto.CryptoError as exc:
        raise BadRequest(str(exc), details={"field": "passphrase"}) from None
    key.passphrase_wrapped = blob
    key.passphrase_set_at = utcnow()
    db.flush()
    audit.record(db, "vault.key.passphrase_set", actor=actor, target_type="vault_key", target_id=key.key_id)
    _recovered(db, key)
    publish_key_files(db, key)


def recovery_kit(db: Session, key: VaultKey, *, actor: User | None = None) -> str:
    """The recovery kit text (identity and every destination's naming key) and mark it exported. The caller sends
    it once and never stores it."""
    repositories: list[tuple[str, str, bytes | None]] = []
    for destination in destinations_using(db, key):
        try:
            repositories.append((str(destination.repository_id), destination.name, naming_key(destination)))
        except KeyUnavailable:
            continue
    text = crypto.build_recovery_kit(key_id=key.key_id, label=key.label, created_at=key.created_at.isoformat(),
                                     identity=load_identity(key), repositories=repositories)  # fmt: skip
    key.kit_exported_at = utcnow()
    db.flush()
    audit.record(db, "vault.key.kit_exported", actor=actor, target_type="vault_key", target_id=key.key_id)
    _recovered(db, key)
    return text


def retire_key(db: Session, key: VaultKey, *, actor: User | None = None) -> None:
    """Retire a key: it no longer encrypts new data but still decrypts what it wrote. Destinations using it must
    move to another key first (``Conflict``)."""
    if key.status == "retired":
        return
    if destinations_using(db, key):
        raise Conflict("Move the destinations that use this key to another key first.",
                       details={"reason": "key_in_use"})  # fmt: skip
    key.status = "retired"
    key.retired_at = utcnow()
    db.flush()
    alerts.resolve(db, "key_not_exported", _subject(key))
    audit.record(db, "vault.key.retire", actor=actor, target_type="vault_key", target_id=key.key_id)
