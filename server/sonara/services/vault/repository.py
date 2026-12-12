"""The ``sonara-vault`` repository format (v1, decisions §4): what a destination holds so that it can be read without
Sonara's database.

```
sonara-vault.json                        plaintext header (refused when its version is newer than 1)
keys/<key_id>.json                       public key info
keys/<key_id>.offline.age                the key file encrypted to offline recipients
keys/<key_id>.pass.age                   the key file encrypted with the recovery passphrase
objects/<2 hex>/<64 hex>[.gz]            content objects, written once under exact names (.gz: stored gzip-compressed)
points/<point id>.json[.age]             a recovery point's manifest (written last: no manifest, no point)
points/<point id>.files.jsonl.gz[.age]   its file entries
points/<point id>.catalog.jsonl.gz[.age] its catalog index (the Explorer)
deletions/<record id>.json[.age]         deletion records
```

A content object's name comes from its plaintext SHA-256 (``crypto.object_name``); one stored gzip-compressed (a
policy's ``compression``) adds ``.gz`` and is gunzipped after decryption by every reader (:func:`get_object`,
:func:`read_stream`); its ``plaintext_sha256``/``plaintext_size`` stay those of the original bytes and ``stored_*`` are
of what the destination holds. Content stays deduplicated per destination: :func:`put_object` reuses a present copy
whether it was stored compressed or not.

Everything streams: objects are hashed, encrypted and uploaded through files in the Vault work directory, never
held in memory; JSON-lines files are written and read line by line. Encryption and decryption of bulk data hold the
GIL (``crypto``): call ``put_object``/``get_object``/the JSON-lines helpers from Celery workers or the command line,
not from API request threads.

The database side: ``vault_objects`` rows record what each destination holds (``put_object`` reuses an object whose
plaintext SHA-256 is already stored there and not damaged); ``sync_from_destination`` registers points (and their
database, config, files and catalog objects) found on a destination but missing from the database, e.g. the
pre-upgrade point written before the Vault tables existed, or a destination connected after a disaster.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import logging
import os
import re
import uuid
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import VaultDestination, VaultObject, VaultPointCopy, VaultPolicy, VaultRecoveryPoint
from sonara.services.vault import crypto, paths
from sonara.services.vault.store import (
    ObjectExists,
    ObjectMissing,
    StoredObject,
    VaultStore,
)

logger = logging.getLogger("sonara.vault.repository")

HEADER = "sonara-vault.json"
FORMAT = "sonara-vault"
VERSION = 1
POINT_FORMAT = "sonara-vault-point"
POINT_VERSION = 1
KEY_INFO_FORMAT = "sonara-vault-key-info"
DELETION_FORMAT = "sonara-vault-deletion"
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_POINT_NAME = re.compile(r"^points/([0-9a-f-]{36})\.json(\.age)?$")
_DELETION_NAME = re.compile(r"^deletions/([0-9a-f-]{36})\.json(\.age)?$")
_KEY_ID = re.compile(r"^vk_[0-9a-f]{10}$")
_REUSABLE = ("present",)
COMPRESSED_SUFFIX = ".gz"  # content objects stored gzip-compressed (a policy's compression)
COMPRESS_LEVEL = 6
_CHUNK = 1024 * 1024
_DAMAGED = "The object doesn't decompress (damaged or altered data)."

__all__ = [
    "Encryption",
    "Header",
    "NotARepository",
    "PutResult",
    "RepositoryError",
    "RepositoryNewer",
    "cached_jsonl",
    "compressed",
    "deletion_record_name",
    "get_object",
    "init_repository",
    "list_deletion_records",
    "list_points",
    "object_name",
    "point_file_name",
    "point_manifest_name",
    "put_named",
    "put_object",
    "read_header",
    "read_jsonl",
    "read_key_info",
    "read_point_manifest",
    "read_stream",
    "sync_from_destination",
    "write_deletion_record",
    "write_header",
    "write_jsonl",
    "write_key_files",
    "write_point_manifest",
]


class RepositoryError(Exception):
    """The repository is missing, unreadable or inconsistent. Messages are safe to show."""


class NotARepository(RepositoryError):
    pass


class RepositoryNewer(RepositoryError):
    """Written by a newer Sonara (format version > 1): refused, never guessed at."""


# --- encryption context -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Encryption:
    """What a repository's reads and writes need: the recipient new data is encrypted to (None: unencrypted), every
    identity that may decrypt existing data (active and retired keys), the repository's naming key (HMAC object
    names) and the active key's public id. Build it with ``keys.encryption_for(db, destination)`` on the server or
    ``Encryption.from_key_file`` in the command line. Never log it."""

    key_id: str | None = None
    recipient: str | None = None
    identities: tuple[str, ...] = ()
    naming_key: bytes | None = field(default=None, repr=False)

    @property
    def encrypted(self) -> bool:
        return self.recipient is not None or bool(self.identities)

    @property
    def suffix(self) -> str:
        return ".age" if self.encrypted else ""

    def recipients(self) -> list[str] | None:
        return [self.recipient] if self.recipient else None

    def readers(self) -> list[str] | None:
        return list(self.identities) if self.encrypted else None

    @classmethod
    def from_key_file(cls, key_file: crypto.KeyFile, *, naming_key: bytes | None = None) -> Encryption:
        """For reading (and, with the naming key, writing) a repository with a recovery key file."""
        return cls(key_id=key_file.key_id, recipient=crypto.recipient_of(key_file.identity),
                   identities=(key_file.identity,), naming_key=naming_key or key_file.naming_key)  # fmt: skip

    def __repr__(self) -> str:  # never show key material
        return f"Encryption(key_id={self.key_id!r}, encrypted={self.encrypted})"


NONE = Encryption()


# --- header -------------------------------------------------------------------------------------------------------


@dataclass
class Header:
    repository_id: str
    created_at: str
    instance_id: str | None
    scheme: str  # age | none
    naming: str  # hmac-sha256 | sha256
    keys: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {"format": FORMAT, "version": VERSION, "repository_id": self.repository_id,
                "created_at": self.created_at, "instance_id": self.instance_id,
                "encryption": {"scheme": self.scheme, "naming": self.naming}, "keys": sorted(set(self.keys))}  # fmt: skip

    @property
    def encrypted(self) -> bool:
        return self.scheme == "age"


def _parse_header(data: bytes) -> Header:
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise NotARepository(
            "The destination doesn't hold a Sonara Vault repository (unreadable header)."
        ) from None
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise NotARepository("The destination doesn't hold a Sonara Vault repository.")
    version = document.get("version")
    if not isinstance(version, int) or version < 1:
        raise NotARepository("The repository header is invalid.")
    if version > VERSION:
        raise RepositoryNewer("This repository was written by a newer Sonara; update Sonara to read it.")
    encryption = document.get("encryption") or {}
    scheme = encryption.get("scheme") if isinstance(encryption, dict) else None
    if scheme not in ("age", "none") or not isinstance(document.get("repository_id"), str):
        raise NotARepository("The repository header is invalid.")
    keys = [k for k in document.get("keys") or [] if isinstance(k, str) and _KEY_ID.fullmatch(k)]
    return Header(repository_id=document["repository_id"], created_at=str(document.get("created_at") or ""),
                  instance_id=document.get("instance_id"), scheme=scheme,
                  naming=str(encryption.get("naming") or ("hmac-sha256" if scheme == "age" else "sha256")),
                  keys=keys)  # fmt: skip


def read_header(store: VaultStore) -> Header | None:
    """The repository header, or None when the destination holds no repository yet."""
    try:
        data = store.get_bytes(HEADER, max_bytes=1024 * 1024)
    except ObjectMissing:
        return None
    return _parse_header(data)


def write_header(store: VaultStore, header: Header) -> None:
    """Write (replace) the header. Only the key list changes after creation."""
    store.put_bytes(HEADER, json.dumps(header.to_dict(), indent=2).encode("utf-8"), if_none_match=False)


def init_repository(
    store: VaultStore,
    *,
    repository_id: uuid.UUID | str,
    encrypted: bool,
    instance_id: str | None,
    key_ids: Iterable[str] = (),
) -> Header:
    """Create the repository header, or return the existing one. An existing repository with another id is left
    alone (``RepositoryError``): the caller decides whether to adopt it (``Header.repository_id``)."""
    existing = read_header(store)
    if existing is not None:
        if existing.repository_id != str(repository_id):
            raise RepositoryError("The destination already holds another Sonara Vault repository.")
        missing = set(key_ids) - set(existing.keys)
        if missing:
            existing.keys = sorted(set(existing.keys) | missing)
            write_header(store, existing)
        return existing
    header = Header(repository_id=str(repository_id), created_at=utcnow().isoformat(), instance_id=instance_id,
                    scheme="age" if encrypted else "none", naming="hmac-sha256" if encrypted else "sha256",
                    keys=sorted(set(key_ids)))  # fmt: skip
    try:
        store.put_bytes(HEADER, json.dumps(header.to_dict(), indent=2).encode("utf-8"), if_none_match=True)
    except ObjectExists:  # someone else created it meanwhile
        return init_repository(store, repository_id=repository_id, encrypted=encrypted, instance_id=instance_id,
                               key_ids=key_ids)  # fmt: skip
    return header


# --- key files ----------------------------------------------------------------------------------------------------


def write_key_files(
    store: VaultStore,
    *,
    key_id: str,
    recipient: str,
    created_at: datetime,
    key_file: bytes | None = None,
    offline_recipients: Iterable[str] = (),
    passphrase_blob: bytes | None = None,
) -> list[str]:
    """Write ``keys/<key_id>.json`` (public info) and, when given, ``.offline.age`` (``key_file`` encrypted to the
    offline recipients) and ``.pass.age`` (an already passphrase-wrapped key file). Replaces earlier versions (the
    offline recipients may have changed). Returns the names written."""
    if not _KEY_ID.fullmatch(key_id):
        raise RepositoryError("Invalid key id.")
    offline = [crypto.parse_recipient(r) for r in offline_recipients]
    info = {"format": KEY_INFO_FORMAT, "version": 1, "key_id": key_id, "recipient": recipient,
            "created_at": created_at.isoformat(), "offline": bool(offline and key_file),
            "passphrase": passphrase_blob is not None}  # fmt: skip
    written = [f"keys/{key_id}.json"]
    store.put_bytes(written[0], json.dumps(info, indent=2).encode("utf-8"), if_none_match=False)
    if offline and key_file is not None:
        written.append(f"keys/{key_id}.offline.age")
        store.put_bytes(written[-1], crypto.wrap_key_file_recipients(key_file, offline), if_none_match=False)
    if passphrase_blob is not None:
        written.append(f"keys/{key_id}.pass.age")
        store.put_bytes(written[-1], passphrase_blob, if_none_match=False)
    return written


def read_key_info(store: VaultStore, key_id: str) -> dict[str, Any] | None:
    if not _KEY_ID.fullmatch(key_id):
        raise RepositoryError("Invalid key id.")
    try:
        document = json.loads(store.get_bytes(f"keys/{key_id}.json", max_bytes=64 * 1024))
    except ObjectMissing:
        return None
    except ValueError:
        raise RepositoryError("The key information is unreadable.") from None
    return document if isinstance(document, dict) and document.get("format") == KEY_INFO_FORMAT else None


# --- content objects ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PutResult:
    object: VaultObject
    reused: bool  # already stored on the destination (nothing uploaded)
    uploaded_bytes: int


def _hash_file(path: Path) -> tuple[bytes, int]:
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return digest.digest(), size


def _upsert_object(db: Session, destination: VaultDestination, *, name: str, kind: str, plaintext_sha256: bytes,
                   plaintext_size: int, stored: StoredObject | None, stored_sha256: bytes | None,
                   stored_size: int | None, key_id: str | None) -> VaultObject:  # fmt: skip
    now = utcnow()
    values = {"destination_id": destination.id, "name": name, "kind": kind, "plaintext_sha256": plaintext_sha256,
              "plaintext_size": plaintext_size, "stored_sha256": stored_sha256, "stored_size": stored_size,
              "key_id": key_id, "version_id": stored.version_id if stored else None, "state": "present",
              "last_seen_at": now, "retain_until": stored.retain_until if stored else None}  # fmt: skip
    base = insert(VaultObject).values(id=uuid.uuid4(), **values)
    updates: dict[str, Any] = {k: base.excluded[k] for k in values if k not in ("destination_id", "name")}
    # a lookup of an existing object doesn't know its lock: keep the retain-until recorded when it was written
    updates["retain_until"] = func.coalesce(base.excluded.retain_until, VaultObject.__table__.c.retain_until)
    stmt = base.on_conflict_do_update(constraint="uq_vault_objects_name", set_=updates).returning(
        VaultObject.id
    )
    object_id = db.execute(stmt).scalar_one()
    row = db.get(VaultObject, object_id, populate_existing=True)
    assert row is not None
    return row


def object_name(plaintext_sha256: bytes, encryption: Encryption = NONE, *, compress: bool = False) -> str:
    """The name of a content object: ``crypto.object_name`` of its plaintext SHA-256, with ``.gz`` when it is stored
    gzip-compressed."""
    name = crypto.object_name(plaintext_sha256, encryption.naming_key if encryption.encrypted else None)
    return name + COMPRESSED_SUFFIX if compress else name


def compressed(name: str) -> bool:
    """Whether a content object is stored gzip-compressed (its name ends in ``.gz``): readers gunzip it after
    decrypting; its plaintext SHA-256 and size are those of the original bytes."""
    return name.startswith("objects/") and name.endswith(COMPRESSED_SUFFIX)


def _gzip_file(source: Path, target: Path) -> crypto.StreamResult:
    """Compress ``source`` into ``target`` (gzip without a file name or time). Returns the SHA-256 and size of what
    was read (plaintext) and written (stored)."""
    read, written = hashlib.sha256(), hashlib.sha256()
    read_size = written_size = 0
    packer = zlib.compressobj(COMPRESS_LEVEL, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    with open(source, "rb") as src, open(target, "wb") as out:
        while True:
            chunk = src.read(_CHUNK)
            packed = packer.compress(chunk) if chunk else packer.flush()
            if chunk:
                read.update(chunk)
                read_size += len(chunk)
            written.update(packed)
            written_size += len(packed)
            out.write(packed)
            if not chunk:
                break
    return crypto.StreamResult(read.digest(), read_size, written.digest(), written_size)


def put_object(
    db: Session,
    store: VaultStore,
    destination: VaultDestination,
    source: Path,
    kind: str,
    encryption: Encryption = NONE,
    *,
    plaintext_sha256: bytes | None = None,
    work_dir: Path | None = None,
    compress: bool = False,
) -> PutResult:
    """Store a file as a content object on ``destination`` and record it in ``vault_objects``.

    Hashes ``source`` (unless ``plaintext_sha256`` is given), names it (:func:`object_name`), reuses the object
    when the destination already has it (``present``: stored compressed or not, whichever ``compress`` asks for, so
    content stays deduplicated across policies), else compresses (``compress``: gzip, the name ends in ``.gz``) and
    encrypts it into a partial file in ``work_dir`` (default: a scratch folder in the Vault work area), uploads it
    with ``if_none_match`` and records it. An object found on the destination but not in the database (after a
    database restore) is referenced, never overwritten. A ``damaged``/``missing``/``deleted`` object is written
    again. Workers and the command line only (encryption).
    """
    if plaintext_sha256 is None:
        plaintext_sha256, size = _hash_file(source)
    else:
        size = source.stat().st_size
    if encryption.encrypted and encryption.naming_key is None:
        raise RepositoryError("An encrypted repository needs its naming key to store objects.")
    name = object_name(plaintext_sha256, encryption, compress=compress)
    other = object_name(plaintext_sha256, encryption, compress=not compress)
    rows = {row.name: row for row in db.scalars(select(VaultObject).where(
        VaultObject.destination_id == destination.id, VaultObject.name.in_((name, other))))}  # fmt: skip
    for candidate in (name, other):
        found_row = rows.get(candidate)
        if found_row is not None and found_row.state in _REUSABLE:
            found_row.last_seen_at = utcnow()
            return PutResult(found_row, True, 0)
    existing = rows.get(name)
    overwrite = existing is not None  # damaged, missing or deleted: write it again
    if existing is not None and existing.state == "damaged":
        store.delete(name, size=existing.stored_size)
    with _WorkDir(work_dir) as folder:
        upload, stored_sha, stored_size = source, plaintext_sha256, size
        if compress:
            packed = folder / f"{uuid.uuid4().hex}.gz"
            gz = _gzip_file(source, packed)
            if gz.plaintext_sha256 != plaintext_sha256 or gz.plaintext_size != size:
                packed.unlink(missing_ok=True)
                raise RepositoryError("The file changed while it was being backed up.")
            upload, stored_sha, stored_size = packed, gz.stored_sha256, gz.stored_size
        try:
            if encryption.encrypted:
                partial = folder / f"{uuid.uuid4().hex}.age"
                result = crypto.encrypt_file(upload, partial, encryption.recipients())
                if not compress and (
                    result.plaintext_sha256 != plaintext_sha256 or result.plaintext_size != size
                ):
                    raise RepositoryError("The file changed while it was being backed up.")
                if upload is not source:
                    upload.unlink(missing_ok=True)
                upload, stored_sha, stored_size = partial, result.stored_sha256, result.stored_size
            try:
                stored = store.put_file(
                    name, upload, size=stored_size, sha256=stored_sha, if_none_match=not overwrite
                )
            except ObjectExists:
                found = store.head(name)
                if found is None:
                    raise
                if (
                    not encryption.encrypted
                    and not compress
                    and (found.size != size or (found.sha256 and found.sha256 != plaintext_sha256))
                ):
                    raise RepositoryError(
                        "The destination holds a different object under this content's name."
                    ) from None
                row = _upsert_object(db, destination, name=name, kind=kind, plaintext_sha256=plaintext_sha256,
                                     plaintext_size=size, stored=found, stored_sha256=found.sha256,
                                     stored_size=found.size, key_id=encryption.key_id)  # fmt: skip
                return PutResult(row, True, 0)
        finally:
            if upload is not source:
                upload.unlink(missing_ok=True)
    row = _upsert_object(db, destination, name=name, kind=kind, plaintext_sha256=plaintext_sha256,
                         plaintext_size=size, stored=stored, stored_sha256=stored_sha, stored_size=stored_size,
                         key_id=encryption.key_id)  # fmt: skip
    return PutResult(row, False, stored_size)


class _Inflate:
    """A writer that gunzips what it is given into ``target`` and hashes the result, refusing more than ``limit``
    bytes (a damaged or hostile object can't fill the disk). Errors are ``crypto.DecryptFailed``."""

    def __init__(self, target: Any, limit: int | None) -> None:
        self._target, self._limit = target, limit
        self._unpack = zlib.decompressobj(16 + zlib.MAX_WBITS)
        self._hash = hashlib.sha256()
        self.size = 0

    def _emit(self, data: bytes) -> None:
        if not data:
            return
        self.size += len(data)
        if self._limit is not None and self.size > self._limit:
            raise crypto.DecryptFailed("The restored data doesn't have its recorded size.")
        self._hash.update(data)
        self._target.write(data)

    def write(self, data: bytes, /) -> int:
        pending = bytes(data)
        try:
            while pending:
                if self._unpack.eof:
                    raise crypto.DecryptFailed(_DAMAGED)
                self._emit(self._unpack.decompress(pending, _CHUNK))
                pending = self._unpack.unconsumed_tail
                if self._unpack.eof and self._unpack.unused_data:
                    raise crypto.DecryptFailed(_DAMAGED)
        except zlib.error as exc:
            raise crypto.DecryptFailed(_DAMAGED) from exc
        return len(data)

    def flush(self) -> None:
        flush = getattr(self._target, "flush", None)
        if flush is not None:
            flush()

    def finish(self) -> tuple[bytes, int]:
        """The end of the stored bytes: the gzip stream must be complete. Returns the plaintext's SHA-256 and size."""
        try:
            self._emit(self._unpack.flush())
        except zlib.error as exc:
            raise crypto.DecryptFailed(_DAMAGED) from exc
        if not self._unpack.eof or self._unpack.unused_data:
            raise crypto.DecryptFailed(_DAMAGED)
        return self._hash.digest(), self.size


def read_stream(
    source: Any, target: Any, encryption: Encryption, *, compressed_object: bool, limit: int | None = None
) -> crypto.StreamResult:
    """Stream a stored object from ``source`` (``read(n)``) into ``target`` (``write(b)``): decrypted when the
    repository is encrypted, gunzipped when the object is stored compressed (at most ``limit`` bytes then). The
    result's plaintext is what the object holds, its stored side what was read."""
    readers = encryption.readers()
    sink = _Inflate(target, limit) if compressed_object else target
    result = (
        crypto.decrypt_stream(source, sink, readers)
        if readers is not None
        else crypto.copy_stream(source, sink)
    )
    if not isinstance(sink, _Inflate):
        return result
    sha, size = sink.finish()
    return crypto.StreamResult(sha, size, result.stored_sha256, result.stored_size)


def get_object(
    store: VaultStore,
    name: str,
    target: Path,
    encryption: Encryption = NONE,
    *,
    plaintext_sha256: bytes | None = None,
    plaintext_size: int | None = None,
) -> crypto.StreamResult:
    """Fetch an object into ``target``: download, decrypt, gunzip (an object stored compressed), check the plaintext
    SHA-256 and size (when given), then promote ``<target>.partial`` to ``target``. ``target`` never holds
    unverified bytes. ``name`` is the object name (``VaultObject.name``); pass the row's
    ``plaintext_sha256``/``plaintext_size``. Raises ``crypto.DecryptFailed`` on a wrong key, tampering, damage or a
    mismatch, and store errors."""
    readers = encryption.readers()
    local = store.local_path(name)
    if local is not None and not local.is_file():
        raise ObjectMissing("The object isn't there.")
    if not compressed(name):
        if local is not None:
            return crypto.decrypt_file(local, target, readers, expected_sha256=plaintext_sha256,
                                       expected_size=plaintext_size)  # fmt: skip
        with store.open(name) as handle:
            return crypto.decrypt_file(handle, target, readers, expected_sha256=plaintext_sha256,
                                       expected_size=plaintext_size)  # fmt: skip
    partial = target.with_name(target.name + ".partial")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with contextlib.ExitStack() as stack:
            source: Any = (
                stack.enter_context(open(local, "rb"))
                if local is not None
                else stack.enter_context(store.open(name))
            )
            out = stack.enter_context(open(partial, "wb"))
            result = read_stream(source, out, encryption, compressed_object=True, limit=plaintext_size)
        if plaintext_sha256 is not None and not crypto.constant_time_equal(result.plaintext_sha256,
                                                                           plaintext_sha256):  # fmt: skip
            raise crypto.DecryptFailed("The restored data doesn't match its recorded SHA-256.")
        if plaintext_size is not None and result.plaintext_size != plaintext_size:
            raise crypto.DecryptFailed("The restored data doesn't have its recorded size.")
        with open(partial, "rb+") as promoted:
            promoted.flush()
            os.fsync(promoted.fileno())
        os.replace(partial, target)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    return result


class _WorkDir:
    """A work folder: the given one, or a scratch folder removed afterwards."""

    def __init__(self, folder: Path | None) -> None:
        self.folder = folder
        self._scratch: Any = None

    def __enter__(self) -> Path:
        if self.folder is not None:
            self.folder.mkdir(parents=True, exist_ok=True)
            return self.folder
        self._scratch = paths.scratch("object")
        return Path(self._scratch.__enter__())

    def __exit__(self, *exc: object) -> None:
        if self._scratch is not None:
            self._scratch.__exit__(*exc)


def put_named(
    db: Session,
    store: VaultStore,
    destination: VaultDestination,
    name: str,
    source: Path,
    kind: str,
    encryption: Encryption = NONE,
    *,
    work_dir: Path | None = None,
) -> VaultObject:
    """Store a file under a fixed name (point files lists and catalogs: ``point_file_name``), encrypted when the
    repository is, and record it in ``vault_objects``. Written once (``if_none_match``)."""
    plaintext_sha, size = _hash_file(source)
    with _WorkDir(work_dir) as folder:
        upload, stored_sha, stored_size = source, plaintext_sha, size
        if encryption.encrypted:
            partial = folder / f"{uuid.uuid4().hex}.age"
            result = crypto.encrypt_file(source, partial, encryption.recipients())
            upload, stored_sha, stored_size = partial, result.stored_sha256, result.stored_size
        stored = store.put_file(name, upload, size=stored_size, sha256=stored_sha, if_none_match=True)
    return _upsert_object(db, destination, name=name, kind=kind, plaintext_sha256=plaintext_sha,
                          plaintext_size=size, stored=stored, stored_sha256=stored_sha, stored_size=stored_size,
                          key_id=encryption.key_id)  # fmt: skip


# --- JSON lines (files lists and catalogs) ------------------------------------------------------------------------


def point_file_name(point_id: uuid.UUID | str, part: str, encryption: Encryption = NONE) -> str:
    """``points/<id>.files.jsonl.gz[.age]`` or ``points/<id>.catalog.jsonl.gz[.age]``."""
    if part not in ("files", "catalog"):
        raise ValueError("part is files or catalog")
    return f"points/{uuid.UUID(str(point_id))}.{part}.jsonl.gz{encryption.suffix}"


def write_jsonl(
    records: Iterable[dict[str, Any]], target: Path, *, level: int = COMPRESS_LEVEL
) -> tuple[int, bytes]:
    """Write records as gzip JSON lines to ``target`` (a local work file, streaming) at gzip ``level`` (0: stored,
    nothing compressed). Returns (count, SHA-256 of the gzip file)."""
    count = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with (
        open(target, "wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=level, mtime=0) as out,
    ):
        for record in records:
            out.write(
                json.dumps(record, separators=(",", ":"), default=_json_default).encode("utf-8") + b"\n"
            )
            count += 1
    return count, _hash_file(target)[0]


def read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Read a local gzip JSON-lines file line by line."""
    with gzip.open(path, "rb") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def cached_jsonl(
    store: VaultStore,
    destination_id: uuid.UUID | str,
    name: str,
    encryption: Encryption = NONE,
    *,
    plaintext_sha256: bytes | None = None,
) -> Path:
    """A point's files list or catalog as a local plaintext gzip file in the manifest cache
    (``cache/<destination id>/``), downloaded and decrypted once (they never change). Read it with ``read_jsonl``."""
    target = paths.cache_dir(destination_id) / name.replace("/", "_").removesuffix(".age")
    if target.is_file():
        if plaintext_sha256 is None or _hash_file(target)[0] == plaintext_sha256:
            return target
        target.unlink()
    get_object(store, name, target, encryption, plaintext_sha256=plaintext_sha256)
    return target


def _json_default(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    raise TypeError(f"not JSON serializable: {type(value).__name__}")


# --- point manifests ----------------------------------------------------------------------------------------------


def point_manifest_name(point_id: uuid.UUID | str, encryption: Encryption = NONE) -> str:
    return f"points/{uuid.UUID(str(point_id))}.json{encryption.suffix}"


def write_point_manifest(
    store: VaultStore, manifest: dict[str, Any], encryption: Encryption = NONE
) -> tuple[StoredObject, bytes]:
    """Write a point's manifest (last: a point without its manifest doesn't exist). ``manifest`` needs ``id``;
    ``format`` and ``version`` are set here. Returns the stored object and the SHA-256 of the plaintext JSON. Written
    once: writing the same manifest again (a resumed job) returns the existing one."""
    document = {**manifest, "format": POINT_FORMAT, "version": POINT_VERSION}
    point_id = str(uuid.UUID(str(document["id"])))
    document["id"] = point_id
    data = json.dumps(document, indent=1, default=_json_default).encode("utf-8")
    if len(data) > MAX_MANIFEST_BYTES:
        raise RepositoryError("The point manifest is too large.")
    digest = hashlib.sha256(data).digest()
    payload = crypto.encrypt_bytes(data, encryption.recipients() or []) if encryption.encrypted else data
    name = point_manifest_name(point_id, encryption)
    try:
        stored = store.put_bytes(name, payload, if_none_match=True)
    except ObjectExists:
        plain = _manifest_bytes(store, name, encryption)
        if _parse_manifest(plain).get("id") != point_id:
            raise RepositoryError("Another manifest occupies this point's name.") from None
        head = store.head(name)
        assert head is not None
        return head, hashlib.sha256(plain).digest()
    return stored, digest


def _manifest_bytes(store: VaultStore, name: str, encryption: Encryption) -> bytes:
    data = store.get_bytes(name, max_bytes=MAX_MANIFEST_BYTES + 4096)
    if name.endswith(".age"):
        data = crypto.decrypt_bytes(data, encryption.readers() or [])
    return data


def _parse_manifest(data: bytes) -> dict[str, Any]:
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RepositoryError("The point manifest is unreadable.") from None
    if not isinstance(document, dict) or document.get("format") != POINT_FORMAT:
        raise RepositoryError("That is not a recovery point manifest.")
    version = document.get("version")
    if not isinstance(version, int) or version < 1:
        raise RepositoryError("The point manifest is invalid.")
    if version > POINT_VERSION:
        raise RepositoryNewer("This recovery point was written by a newer Sonara; update Sonara to read it.")
    return document


def read_point_manifest(
    store: VaultStore, point_id: uuid.UUID | str, encryption: Encryption = NONE
) -> dict[str, Any]:
    """Read and check a point's manifest (refuses versions newer than 1)."""
    return _parse_manifest(_manifest_bytes(store, point_manifest_name(point_id, encryption), encryption))


def list_points(store: VaultStore) -> Iterator[tuple[uuid.UUID, str, bool]]:
    """Every point manifest on the destination: (point id, manifest name, encrypted)."""
    for item in store.list("points/"):
        match = _POINT_NAME.fullmatch(item.name)
        if match:
            yield uuid.UUID(match.group(1)), item.name, bool(match.group(2))


# --- deletion records ---------------------------------------------------------------------------------------------


def deletion_record_name(record_id: uuid.UUID | str, encryption: Encryption = NONE) -> str:
    return f"deletions/{uuid.UUID(str(record_id))}.json{encryption.suffix}"


def write_deletion_record(
    store: VaultStore, record: dict[str, Any], encryption: Encryption = NONE
) -> StoredObject:
    """Mirror a deletion record (``record["id"]`` required) to the destination. Idempotent."""
    document = {**record, "format": DELETION_FORMAT, "version": 1}
    data = json.dumps(document, default=_json_default).encode("utf-8")
    payload = crypto.encrypt_bytes(data, encryption.recipients() or []) if encryption.encrypted else data
    name = deletion_record_name(document["id"], encryption)
    try:
        return store.put_bytes(name, payload, if_none_match=True)
    except ObjectExists:
        head = store.head(name)
        assert head is not None
        return head


def list_deletion_records(store: VaultStore, encryption: Encryption = NONE) -> Iterator[dict[str, Any]]:
    """Every deletion record on the destination (unreadable ones are skipped and logged)."""
    for item in store.list("deletions/"):
        match = _DELETION_NAME.fullmatch(item.name)
        if not match or bool(match.group(2)) != encryption.encrypted:
            continue
        try:
            data = store.get_bytes(item.name, max_bytes=1024 * 1024)
            if encryption.encrypted:
                data = crypto.decrypt_bytes(data, encryption.readers() or [])
            document = json.loads(data)
        except (crypto.CryptoError, ValueError, ObjectMissing):
            logger.warning("deletion record %s is unreadable", match.group(1))
            continue
        if isinstance(document, dict) and document.get("format") == DELETION_FORMAT:
            yield document


# --- registering what a destination holds -------------------------------------------------------------------------


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _hex(value: Any) -> bytes | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value):
        return bytes.fromhex(value)
    return None


def sync_from_destination(
    db: Session,
    destination: VaultDestination,
    *,
    store: VaultStore | None = None,
    encryption: Encryption | None = None,
) -> dict[str, int]:
    """Register points found on ``destination`` but missing from the database (and their copy on it, and the
    database, config, files and catalog objects their manifests name). Points already known only gain the copy.
    Unreadable manifests are counted, logged and skipped. Returns ``{found, registered, copies, unreadable}``."""
    from sonara.services.vault import keys
    from sonara.services.vault.store import open_store

    store = store or open_store(db, destination)
    encryption = encryption if encryption is not None else keys.encryption_for(db, destination, reading=True)
    known = set(
        db.scalars(select(VaultPointCopy.point_id).where(VaultPointCopy.destination_id == destination.id))
    )
    counts = {"found": 0, "registered": 0, "copies": 0, "unreadable": 0}
    for point_id, name, encrypted in list_points(store):
        counts["found"] += 1
        if point_id in known:
            continue
        try:
            if encrypted and not encryption.encrypted:
                raise RepositoryError("no key for an encrypted point")
            plain = _manifest_bytes(store, name, encryption)
            manifest = _parse_manifest(plain)
        except (RepositoryError, crypto.CryptoError, ObjectMissing):
            logger.warning("recovery point %s on a destination is unreadable", point_id)
            counts["unreadable"] += 1
            continue
        point = db.get(VaultRecoveryPoint, point_id)
        if point is None:
            point = _point_from_manifest(db, point_id, manifest)
            db.add(point)
            db.flush()
            counts["registered"] += 1
        db.add(VaultPointCopy(point_id=point_id, destination_id=destination.id, state="stored", manifest_name=name,
                              manifest_sha256=hashlib.sha256(plain).digest()))  # fmt: skip
        counts["copies"] += 1
        _register_manifest_objects(db, destination, manifest, encryption)
        db.flush()
    return counts


def _point_from_manifest(db: Session, point_id: uuid.UUID, manifest: dict[str, Any]) -> VaultRecoveryPoint:
    from sonara.services.vault.registry import POINT_KINDS, POINT_STATUSES

    policy = manifest.get("policy") or {}
    policy_id = None
    if isinstance(policy, dict) and policy.get("id"):
        try:
            candidate = uuid.UUID(str(policy["id"]))
        except ValueError:
            candidate = None
        if candidate is not None and db.get(VaultPolicy, candidate) is not None:
            policy_id = candidate
    kind = manifest.get("kind") if manifest.get("kind") in POINT_KINDS else "full"
    status = manifest.get("status") if manifest.get("status") in POINT_STATUSES else "partial"
    if status in ("creating", "deleted"):
        status = "partial"
    categories = [c for c in manifest.get("categories") or [] if isinstance(c, str)][:20]
    created = _parse_time(manifest.get("created_at")) or utcnow()
    return VaultRecoveryPoint(
        id=point_id, policy_id=policy_id, kind=kind, status=status, categories=categories,
        coverage=manifest.get("coverage") if isinstance(manifest.get("coverage"), dict) else {},
        instance_complete=bool(manifest.get("instance_complete")),
        boundary=manifest.get("boundary") if isinstance(manifest.get("boundary"), dict) else {},
        counts=manifest.get("counts") if isinstance(manifest.get("counts"), dict) else {},
        verification="uploaded", created_at=created, completed_at=_parse_time(manifest.get("completed_at")),
        note=manifest.get("note") if isinstance(manifest.get("note"), str) else None,
    )  # fmt: skip


def _register_manifest_objects(
    db: Session, destination: VaultDestination, manifest: dict[str, Any], encryption: Encryption
) -> None:
    for part, kind in (
        ("database", "database"),
        ("config", "config"),
        ("files", "manifest"),
        ("catalog", "catalog"),
    ):
        entry = manifest.get(part)
        if not isinstance(entry, dict) or not isinstance(entry.get("object"), str):
            continue
        sha = _hex(entry.get("sha256"))
        if sha is None:
            continue
        name = entry["object"]
        exists = db.scalar(select(VaultObject.id).where(VaultObject.destination_id == destination.id,
                                                        VaultObject.name == name))  # fmt: skip
        if exists is not None:
            continue
        _upsert_object(db, destination, name=name, kind=kind, plaintext_sha256=sha,
                       plaintext_size=int(entry.get("size") or 0), stored=None,
                       stored_sha256=_hex(entry.get("stored_sha256")), stored_size=entry.get("stored_size"),
                       key_id=manifest.get("key_id") if encryption.encrypted else None)  # fmt: skip
