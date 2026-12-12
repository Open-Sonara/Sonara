"""Reading a ``sonara-vault`` repository without Sonara's database, and refusing what isn't safe to trust (owner:
the recovery builder, decisions §11). The command-line recovery (``sonara vault``), verification and restore tests
read through here.

* **Opening**: :func:`open_repository` (a local folder, read-only, or ``s3://bucket/prefix``), :func:`require_header`.
* **Keys** without a database: a recovery kit or key file (:func:`keys_from_file`), the recovery passphrase
  (``keys/<key_id>.pass.age``, :func:`keys_from_passphrase`) or an offline identity (``keys/<key_id>.offline.age``,
  :func:`keys_from_identity_file`), merged into an ``Encryption`` by :func:`encryption_from`.
* **Checks before anything is trusted**: manifests (:func:`parse_point`) may only name ``objects/<2 hex>/<64 hex>``
  objects (``.gz`` when stored gzip-compressed: ``repository.get_object`` gunzips them) and their own ``points/<id>.files|catalog.jsonl.gz`` lists; file entries (:func:`parse_entry`) carry
  relative paths without ``..``, drive letters or backslashes; JSON lines are read with a cap per line; chains of
  incremental points are resolved oldest first with a length cap and no cycles. Messages are safe to show: they never
  carry key material and name objects only by their kind.
* **Archives**: :func:`check_database_archive` validates a database archive (the backup engine's members, revision,
  per-member SHA-256 when recorded, CSV row counts) under the restore limits.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sonara.services.vault import crypto
from sonara.services.vault.repository import (
    Encryption,
    Header,
    NotARepository,
    RepositoryError,
    _manifest_bytes,
    _parse_manifest,
    get_object,
    read_header,
)
from sonara.services.vault.store import LocalStore, ObjectMissing, StoreError, VaultStore

OBJECT_NAME = re.compile(r"^objects/([0-9a-f]{2})/([0-9a-f]{64})(?:\.gz)?$")  # .gz: stored gzip-compressed
POINT_FILE = re.compile(r"^points/([0-9a-f-]{36})\.(files|catalog)\.jsonl\.gz(\.age)?$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID = re.compile(r"^vk_[0-9a-f]{10}$")
MAX_LINE_BYTES = 1024 * 1024
MAX_CHAIN = 1000
MAX_PATH = 4096
KEY_FILE_MAX = 64 * 1024
ENTRY_TYPES = ("audio", "video", "artwork", "file")
ENTRY_STATES = ("stored", "missing_at_capture", "changed_at_capture", "skipped_budget")

__all__ = [
    "FileEntry",
    "KeyMaterial",
    "PartRef",
    "PointInfo",
    "Unsafe",
    "chain",
    "check_database_archive",
    "check_object_name",
    "encryption_from",
    "iter_entries",
    "iter_jsonl",
    "keys_from_file",
    "keys_from_identity_file",
    "keys_from_passphrase",
    "list_point_infos",
    "open_repository",
    "parse_entry",
    "parse_point",
    "read_point",
    "relative_path",
    "require_header",
]


class Unsafe(RepositoryError):
    """The repository holds something Sonara refuses to follow (a name outside ``objects/``, a path that climbs out
    of its folder, an oversized line, a cycle). Messages are safe to show."""


# --- names and paths ----------------------------------------------------------------------------------------------


def check_object_name(name: Any) -> str:
    """An object name a manifest may point at: ``objects/<2 hex>/<64 hex>`` (``.gz`` when stored compressed) whose
    folder is its first two characters. Anything else (``..``, other folders, absolute paths) is refused."""
    match = OBJECT_NAME.fullmatch(name) if isinstance(name, str) else None
    if match is None or match.group(1) != match.group(2)[:2]:
        raise Unsafe("A manifest names an object outside the repository's objects folder: refused.")
    return str(name)


def check_point_file(name: Any, point_id: uuid.UUID, part: str) -> str:
    """The point's own files list or catalog (``points/<id>.<part>.jsonl.gz[.age]``)."""
    match = POINT_FILE.fullmatch(name) if isinstance(name, str) else None
    if match is None or match.group(1) != str(point_id) or match.group(2) != part:
        raise Unsafe(f"A manifest names another point's {part} list: refused.")
    return str(name)


def relative_path(value: Any) -> str:
    """A file entry's path: relative POSIX, no empty, ``.`` or ``..`` parts, no drive letters, backslashes or control
    characters. Refused otherwise (it could write outside its folder)."""
    if not isinstance(value, str) or not value or len(value) > MAX_PATH:
        raise Unsafe("A file entry has no usable path: refused.")
    if value.startswith("/") or "\\" in value or re.match(r"^[A-Za-z]:", value):
        raise Unsafe("A file entry has an absolute path: refused.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise Unsafe("A file entry's path holds control characters: refused.")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise Unsafe("A file entry's path leaves its folder: refused.")
    return value


def _hex(value: Any, what: str) -> bytes:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise Unsafe(f"The {what} has no valid SHA-256: refused.")
    return bytes.fromhex(value)


def _opt_hex(value: Any) -> bytes | None:
    return bytes.fromhex(value) if isinstance(value, str) and _HEX64.fullmatch(value) else None


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _opt_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, dict):
        value = value.get("id")
    if value in (None, ""):
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise Unsafe("A manifest names an invalid parent point: refused.") from None


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# --- manifests ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PartRef:
    """A part of a point (its database archive, config snapshot, files list or catalog)."""

    object: str
    sha256: bytes
    size: int | None
    stored_size: int | None
    stored_sha256: bytes | None
    extra: dict[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class PointInfo:
    """A validated point manifest."""

    id: uuid.UUID
    kind: str
    status: str
    created_at: datetime | None
    completed_at: datetime | None
    parent: uuid.UUID | None
    base: uuid.UUID | None
    categories: list[str]
    counts: dict[str, Any]
    key_id: str | None
    sonara_version: str | None
    database: PartRef | None
    config: PartRef | None
    files: PartRef | None
    catalog: PartRef | None
    manifest: dict[str, Any] = field(repr=False)

    def parts(self) -> list[tuple[str, PartRef]]:
        return [(name, ref) for name, ref in (("database", self.database), ("config", self.config),
                                              ("files", self.files), ("catalog", self.catalog)) if ref is not None]  # fmt: skip

    @property
    def alembic_revision(self) -> str | None:
        value = (self.database.extra.get("alembic_revision") if self.database else None) or (
            self.manifest.get("boundary") or {}
        ).get("alembic_revision")
        return str(value) if isinstance(value, str) and value else None

    def summary(self) -> dict[str, Any]:
        """What the command line prints about a point (no object names)."""
        return {"id": str(self.id), "kind": self.kind, "status": self.status,
                "created_at": self.created_at.isoformat() if self.created_at else None,
                "completed_at": self.completed_at.isoformat() if self.completed_at else None,
                "parent": str(self.parent) if self.parent else None, "categories": self.categories,
                "counts": {k: v for k, v in self.counts.items() if isinstance(v, int | float)},
                "key_id": self.key_id, "sonara_version": self.sonara_version,
                "alembic_revision": self.alembic_revision, "database": self.database is not None,
                "files": self.files.extra.get("entries") if self.files else None,
                "note": self.manifest.get("note") if isinstance(self.manifest.get("note"), str) else None}  # fmt: skip


def _part(manifest: dict[str, Any], key: str, point_id: uuid.UUID) -> PartRef | None:
    entry = manifest.get(key)
    if entry is None:
        return None
    if not isinstance(entry, dict):
        raise Unsafe(f"The point's {key} entry is invalid: refused.")
    name = entry.get("object")
    if key in ("database", "config"):
        check_object_name(name)
    else:
        check_point_file(name, point_id, key)
    return PartRef(object=str(name), sha256=_hex(entry.get("sha256"), f"point's {key}"), size=_opt_int(entry.get("size")),
                   stored_size=_opt_int(entry.get("stored_size")), stored_sha256=_opt_hex(entry.get("stored_sha256")),
                   extra={k: v for k, v in entry.items() if k not in ("object", "sha256", "size", "stored_size",
                                                                      "stored_sha256")})  # fmt: skip


def parse_point(manifest: dict[str, Any], point_id: uuid.UUID) -> PointInfo:
    """Validate a point manifest (already parsed by ``repository``): its id, parts and names."""
    from sonara.services.vault.registry import POINT_KINDS, POINT_STATUSES

    if str(manifest.get("id")) != str(point_id):
        raise Unsafe("The point manifest belongs to another point: refused.")
    key_id = manifest.get("key_id")
    if key_id is not None and not (isinstance(key_id, str) and _KEY_ID.fullmatch(key_id)):
        raise Unsafe("The point manifest names an invalid key: refused.")
    kind = manifest.get("kind") if manifest.get("kind") in POINT_KINDS else "full"
    status = manifest.get("status") if manifest.get("status") in POINT_STATUSES else "partial"
    raw_counts = manifest.get("counts")
    counts: dict[str, Any] = raw_counts if isinstance(raw_counts, dict) else {}
    return PointInfo(
        id=point_id, kind=str(kind), status=str(status), created_at=_time(manifest.get("created_at")),
        completed_at=_time(manifest.get("completed_at")), parent=_opt_uuid(manifest.get("parent")),
        base=_opt_uuid(manifest.get("base")),
        categories=[c for c in manifest.get("categories") or [] if isinstance(c, str)][:20], counts=counts,
        key_id=key_id, sonara_version=manifest.get("sonara_version") if isinstance(manifest.get("sonara_version"),
                                                                                   str) else None,
        database=_part(manifest, "database", point_id), config=_part(manifest, "config", point_id),
        files=_part(manifest, "files", point_id), catalog=_part(manifest, "catalog", point_id), manifest=manifest,
    )  # fmt: skip


def read_point(
    store: VaultStore, point_id: uuid.UUID, encryption: Encryption, *, encrypted: bool | None = None
) -> PointInfo:
    """Read and validate a point's manifest. ``encrypted`` says which name to read (``points/<id>.json.age`` or
    ``.json``); by default the encrypted one when a key is given, then the plain one."""
    plain, sealed = f"points/{point_id}.json", f"points/{point_id}.json.age"
    if encrypted is None:
        names = [sealed, plain] if encryption.encrypted else [plain, sealed]
    else:
        names = [sealed if encrypted else plain]
    for name in names:
        if name == sealed and not encryption.encrypted:
            if store.exists(sealed):
                raise RepositoryError("This recovery point is encrypted: give its key.")
            continue
        try:
            data = _manifest_bytes(store, name, encryption)
        except ObjectMissing:
            continue
        return parse_point(_parse_manifest(data), point_id)
    raise ObjectMissing("The recovery point's manifest isn't in the repository.")


def list_point_infos(
    store: VaultStore, encryption: Encryption
) -> list[tuple[uuid.UUID, PointInfo | None, str | None]]:
    """Every point on the repository, oldest first: (id, info, None) or (id, None, why it can't be read)."""
    from sonara.services.vault.repository import list_points

    found: list[tuple[uuid.UUID, PointInfo | None, str | None]] = []
    for point_id, _name, encrypted in list_points(store):
        try:
            if encrypted and not encryption.encrypted:
                raise RepositoryError("encrypted: give its key")
            found.append((point_id, read_point(store, point_id, encryption, encrypted=encrypted), None))
        except crypto.DecryptFailed:
            found.append((point_id, None, "the key doesn't open it"))
        except (RepositoryError, crypto.CryptoError, StoreError) as exc:
            found.append((point_id, None, str(exc)[:200]))
    found.sort(key=lambda item: (item[1].created_at if item[1] and item[1].created_at else datetime.min.replace(
        tzinfo=UTC), str(item[0])))  # fmt: skip
    return found


def chain(store: VaultStore, encryption: Encryption, point: PointInfo) -> list[PointInfo]:
    """The point and the points it depends on, oldest first (a full point alone; an incremental back to its full).
    Refuses cycles, chains longer than :data:`MAX_CHAIN` and missing or unreadable parents."""
    points = [point]
    seen = {point.id}
    current = point
    while current.parent is not None:
        if current.parent in seen or len(points) >= MAX_CHAIN:
            raise Unsafe("The chain of recovery points loops or is too long: refused.")
        try:
            current = read_point(store, current.parent, encryption)
        except ObjectMissing:
            raise RepositoryError(
                "A recovery point this one depends on is missing from the repository."
            ) from None
        seen.add(current.id)
        points.append(current)
    if point.base is not None and point.base not in seen:
        raise RepositoryError("The recovery point's base isn't in its chain of parents.")
    return list(reversed(points))


# --- JSON lines and file entries ----------------------------------------------------------------------------------


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """A local gzip JSON-lines file, line by line, each line capped at :data:`MAX_LINE_BYTES` (refused beyond)."""
    import gzip

    with gzip.open(path, "rb") as handle:
        while True:
            line = handle.readline(MAX_LINE_BYTES + 1)
            if not line:
                return
            if len(line) > MAX_LINE_BYTES:
                raise Unsafe("A list in the repository has an oversized line: refused.")
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                raise Unsafe("A list in the repository is unreadable: refused.") from None
            if not isinstance(record, dict):
                raise Unsafe("A list in the repository is unreadable: refused.")
            yield record


@dataclass(frozen=True)
class FileEntry:
    """A validated files-list entry."""

    op: str  # add | del
    t: str  # audio | video | artwork | file
    id: str | None
    track: str | None
    root: str | None
    path: str
    size: int
    sha256: bytes | None
    obj: str | None
    stored_size: int | None
    stored_sha256: bytes | None
    state: str

    @property
    def key(self) -> str:
        """What identifies the asset across a chain (its id, else its folder and path)."""
        return f"{self.t}:{self.id}" if self.id else f"{self.t}:{self.root or ''}:{self.path}"

    @property
    def restorable(self) -> bool:
        return (
            self.op == "add" and self.obj is not None and self.sha256 is not None and self.state == "stored"
        )

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.op, "t": self.t, "id": self.id, "track": self.track, "root": self.root, "path": self.path,
                "size": self.size, "sha256": self.sha256.hex() if self.sha256 else None, "obj": self.obj,
                "stored_size": self.stored_size,
                "stored_sha256": self.stored_sha256.hex() if self.stored_sha256 else None, "state": self.state}  # fmt: skip

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FileEntry:
        return parse_entry(data)


def _opt_id(value: Any) -> str | None:
    if value in (None, ""):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise Unsafe("A file entry has an invalid id: refused.") from None


def parse_entry(record: dict[str, Any]) -> FileEntry:
    """Validate one files-list entry (paths, object names, hashes)."""
    op = record.get("op") or "add"
    kind = record.get("t")
    if op not in ("add", "del") or kind not in ENTRY_TYPES:
        raise Unsafe("A file entry has an unknown kind: refused.")
    state = record.get("state") if record.get("state") in ENTRY_STATES else "stored"
    obj = record.get("obj")
    sha: bytes | None
    if op == "add" and state == "stored":
        obj = check_object_name(obj)
        sha = _hex(record.get("sha256"), "file entry")
    else:
        obj = check_object_name(obj) if obj else None
        sha = _opt_hex(record.get("sha256"))
    return FileEntry(op=str(op), t=str(kind), id=_opt_id(record.get("id")), track=_opt_id(record.get("track")),
                     root=_opt_id(record.get("root")), path=relative_path(record.get("path")),
                     size=_opt_int(record.get("size")) or 0, sha256=sha, obj=obj,
                     stored_size=_opt_int(record.get("stored_size")),
                     stored_sha256=_opt_hex(record.get("stored_sha256")), state=str(state))  # fmt: skip


def download_part(store: VaultStore, ref: PartRef, target: Path, encryption: Encryption) -> Path:
    """A part of a point in ``target``, decrypted and checked against its SHA-256 (kept when already there and
    matching)."""
    if target.is_file():
        digest = hashlib.sha256()
        with open(target, "rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        if crypto.constant_time_equal(digest.digest(), ref.sha256):
            return target
        target.unlink()
    get_object(store, ref.object, target, encryption, plaintext_sha256=ref.sha256, plaintext_size=ref.size)
    return target


def iter_entries(
    store: VaultStore, point: PointInfo, encryption: Encryption, work: Path
) -> Iterator[FileEntry]:
    """The point's own file entries (a full point: everything; an incremental: changes since its parent),
    validated, streamed from a decrypted copy of its files list in ``work``."""
    if point.files is None:
        return
    listing = download_part(store, point.files, work / f"{point.id}.files.jsonl.gz", encryption)
    for record in iter_jsonl(listing):
        yield parse_entry(record)


# --- keys without a database --------------------------------------------------------------------------------------


@dataclass
class KeyMaterial:
    """Identities and naming keys gathered from the recovery paths. Never print it."""

    identities: list[str] = field(default_factory=list)
    naming_keys: dict[str, bytes] = field(default_factory=dict)  # repository id -> naming key
    sources: list[str] = field(default_factory=list)  # what opened them, e.g. "recovery kit vk_…"

    def add(self, identity: str, naming: dict[str, bytes], source: str) -> None:
        if identity not in self.identities:
            self.identities.append(identity)
        for repository_id, value in naming.items():
            self.naming_keys.setdefault(repository_id, value)
        self.sources.append(source)

    def __repr__(self) -> str:
        return f"KeyMaterial(identities={len(self.identities)}, sources={self.sources!r})"


def _read_small(path: Path, what: str) -> bytes:
    try:
        data = path.read_bytes() if path.stat().st_size <= KEY_FILE_MAX else None
    except OSError:
        raise RepositoryError(f"The {what} can't be read.") from None
    if data is None:
        raise RepositoryError(f"That {what} is too large to be one.")
    return data


def keys_from_file(path: Path, material: KeyMaterial) -> None:
    """A recovery kit (text) or a key file (JSON) given with ``--key-file``."""
    data = _read_small(path, "key file")
    try:
        key_file = crypto.parse_key_file(data)
    except crypto.CryptoError:
        key_file = None
    if key_file is not None:
        naming = dict.fromkeys(key_file.repository_ids, key_file.naming_key) if key_file.naming_key else {}
        material.add(key_file.identity, naming, f"key file {key_file.key_id}")
        return
    try:
        kit = crypto.parse_recovery_kit(data.decode("utf-8", "replace"))
    except crypto.CryptoError:
        raise RepositoryError("That file is neither a Sonara Vault recovery kit nor a key file.") from None
    material.add(kit.identity, dict(kit.naming_keys), f"recovery kit {kit.key_id or ''}".strip())


def keys_from_passphrase(store: VaultStore, header: Header, passphrase: str, material: KeyMaterial) -> int:
    """Open every ``keys/<key_id>.pass.age`` of the repository with the recovery passphrase. Returns how many."""
    opened = 0
    for key_id in header.keys:
        try:
            blob = store.get_bytes(f"keys/{key_id}.pass.age", max_bytes=KEY_FILE_MAX)
        except ObjectMissing:
            continue
        try:
            key_file = crypto.parse_key_file(crypto.unwrap_key_file_passphrase(blob, passphrase))
        except crypto.CryptoError:
            continue
        material.add(key_file.identity, {}, f"recovery passphrase {key_file.key_id}")
        opened += 1
    return opened


def _identities_in(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        value = line.strip()
        if value.startswith(crypto.IDENTITY_PREFIX):
            found.append(value)
    return found


def keys_from_identity_file(store: VaultStore, header: Header, path: Path, material: KeyMaterial) -> int:
    """Open every ``keys/<key_id>.offline.age`` with an offline age identity file (from ``age-keygen``). Returns
    how many key files it opened."""
    identities = _identities_in(_read_small(path, "identity file").decode("utf-8", "replace"))
    if not identities:
        raise RepositoryError("That identity file holds no AGE-SECRET-KEY-1 line.")
    opened = 0
    for key_id in header.keys:
        try:
            blob = store.get_bytes(f"keys/{key_id}.offline.age", max_bytes=KEY_FILE_MAX)
        except ObjectMissing:
            continue
        try:
            key_file = crypto.parse_key_file(crypto.unwrap_key_file_identity(blob, identities))
        except crypto.CryptoError:
            continue
        naming = dict.fromkeys(key_file.repository_ids, key_file.naming_key) if key_file.naming_key else {}
        material.add(key_file.identity, naming, f"offline key {key_file.key_id}")
        opened += 1
    return opened


def encryption_from(header: Header, material: KeyMaterial) -> Encryption:
    """The reading context for this repository: every identity gathered and its naming key when known."""
    if not material.identities:
        from sonara.services.vault.repository import NONE

        return NONE
    return Encryption(key_id=None, recipient=None, identities=tuple(material.identities),
                      naming_key=material.naming_keys.get(header.repository_id))  # fmt: skip


# --- opening ------------------------------------------------------------------------------------------------------


def open_repository(repo: str, *, endpoint: str | None = None, region: str | None = None,
                    credentials: tuple[str, str] | None = None) -> VaultStore:  # fmt: skip
    """A repository given on the command line: ``s3://bucket/prefix`` (``endpoint`` for S3-compatible services) or a
    local folder (opened read-only)."""
    from sonara.services.vault.store import S3Store

    if repo.startswith("s3://"):
        return S3Store.from_url(repo, endpoint=endpoint, region=region, credentials=credentials)
    if "://" in repo:
        raise RepositoryError("Give the repository as a folder or as s3://bucket/prefix.")
    folder = Path(repo).expanduser()
    if not folder.is_dir():
        raise NotARepository("There is no folder at that path.")
    return LocalStore(folder, label="Local folder", read_only=True)


def require_header(store: VaultStore) -> Header:
    header = read_header(store)
    if header is None:
        raise NotARepository("No Sonara Vault repository there (no sonara-vault.json).")
    return header


# --- database archives --------------------------------------------------------------------------------------------


class _Hashing(io.RawIOBase):
    def __init__(self, inner: Any) -> None:
        self.inner, self.hash, self.size = inner, hashlib.sha256(), 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        data = self.inner.read(len(buffer))
        n = len(data)
        buffer[:n] = data
        self.hash.update(data)
        self.size += n
        return n


def _expected_members(*sources: Any) -> dict[str, tuple[bytes | None, int | None]]:
    """Per-member SHA-256 and size from a manifest's ``members`` (``{name: {sha256, size}}`` or ``[{name, sha256,
    size}]``; the engine's format 2)."""
    out: dict[str, tuple[bytes | None, int | None]] = {}
    for members in sources:
        items: list[tuple[str, Any]] = []
        if isinstance(members, dict):
            items = [(str(k), v) for k, v in members.items()]
        elif isinstance(members, list):
            items = [(str(m.get("name")), m) for m in members if isinstance(m, dict) and m.get("name")]
        for name, spec in items:
            if isinstance(spec, dict):
                out.setdefault(name, (_opt_hex(spec.get("sha256")), _opt_int(spec.get("size"))))
    return out


def check_database_archive(
    path: Path, part: PartRef | None = None, *, max_failures: int = 100
) -> dict[str, Any]:
    """Validate a database archive: safe members, a format and revision this Sonara reads, expected files only,
    every member's SHA-256 and size against the manifests when recorded (format 2) and every table's CSV row count
    against the archive's manifest. Returns ``{ok, members, checked_sha256, tables, rows, revision, format_version,
    failures: [..]}`` (never raises for a damaged archive)."""
    from sonara.services import backup
    from sonara.services.migrate.archives import open_archive
    from sonara.services.migrate.base import UnreadableFile

    failures: list[str] = []
    result: dict[str, Any] = {"ok": False, "members": 0, "checked_sha256": 0, "tables": 0, "rows": 0,
                              "revision": None, "format_version": None, "failures": failures}  # fmt: skip
    try:
        info = backup.inspect(path)
        revision, tables = backup._check_manifest(info)
    except backup.BackupError as exc:
        failures.append(str(exc)[:300])
        return result
    result["revision"], result["format_version"] = revision, info.manifest.get("format_version")
    expected = _expected_members((part.extra.get("members") if part else None), info.manifest.get("members"))
    rows = {f"db/{name}.csv": spec["rows"] for name, spec in tables.items()}
    try:
        with open_archive(path, "tar", limits=backup._restore_limits()) as archive:
            for member in archive.members():
                result["members"] += 1
                with archive.open(member) as stream:
                    hashing = _Hashing(stream)
                    if member.name in rows:
                        reader = io.TextIOWrapper(io.BufferedReader(hashing, 1 << 16), encoding="utf-8",
                                                  newline="")  # fmt: skip
                        try:
                            counted = sum(1 for _ in csv.reader(reader))
                        except (csv.Error, UnicodeDecodeError):
                            counted = -1
                        while hashing.read(1 << 16):
                            pass
                        if counted != rows[member.name]:
                            failures.append(f"table {member.name[3:-4]!r} has {counted} rows where the archive says "
                                            f"{rows[member.name]}")  # fmt: skip
                        result["rows"] += max(counted, 0)
                        result["tables"] += 1
                    else:
                        while hashing.read(1 << 16):
                            pass
                want = expected.get(member.name)
                if want is not None:
                    sha, size = want
                    if sha is not None:
                        result["checked_sha256"] += 1
                        if not crypto.constant_time_equal(hashing.hash.digest(), sha):
                            failures.append(f"{member.name} doesn't match its recorded SHA-256")
                    if size is not None and size != hashing.size:
                        failures.append(f"{member.name} doesn't have its recorded size")
                if len(failures) >= max_failures:
                    break
            missing = [n for n in rows if archive.get(n) is None]
            failures.extend(f"{n} is missing from the archive" for n in missing[:20])
            missing_members = [n for n in expected if n != "manifest.json" and archive.get(n) is None]
            failures.extend(f"{n} is missing from the archive" for n in missing_members[:20])
    except UnreadableFile as exc:
        failures.append(exc.message)
    except (OSError, EOFError) as exc:
        failures.append(f"the archive is unreadable ({type(exc).__name__})")
    result["ok"] = not failures
    return result


# --- the state of a chain -----------------------------------------------------------------------------------------


class ChainState:
    """The files a point restores, resolved over its chain (a full point and its incrementals) into a SQLite file in
    the work folder, so a library of millions of files never sits in memory. Each entry has a ``done`` mark and an
    ``outcome``: restores resume from it after an interruption."""

    def __init__(self, path: Path) -> None:
        import sqlite3

        self.path = path
        self.conn = sqlite3.connect(str(path))
        self.conn.execute("CREATE TABLE IF NOT EXISTS entries (key TEXT PRIMARY KEY, data TEXT NOT NULL, "
                          "size INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0, outcome TEXT)")  # fmt: skip
        self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> ChainState:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def resolved(self) -> bool:
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'resolved'").fetchone()
        return bool(row and row[0] == "1")

    def resolve(self, store: VaultStore, encryption: Encryption, points: list[PointInfo], work: Path) -> int:
        """Apply every point's files list oldest first (``add`` replaces, ``del`` removes). Returns the entry count."""
        if self.resolved:
            return self.count()
        self.conn.execute("DELETE FROM entries")
        pending = 0
        for point in points:
            for entry in iter_entries(store, point, encryption, work):
                if entry.op == "del":
                    self.conn.execute("DELETE FROM entries WHERE key = ?", (entry.key,))
                else:
                    self.conn.execute("INSERT OR REPLACE INTO entries (key, data, size) VALUES (?, ?, ?)",
                                      (entry.key, json.dumps(entry.to_dict()), entry.size))  # fmt: skip
                pending += 1
                if pending >= 10_000:
                    self.conn.commit()
                    pending = 0
        self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('resolved', '1')")
        self.conn.commit()
        return self.count()

    def count(self, *, done: bool | None = None) -> int:
        sql = "SELECT count(*) FROM entries" + ("" if done is None else f" WHERE done = {int(done)}")  # noqa: S608
        return int(self.conn.execute(sql).fetchone()[0])

    def entries(self, *, done: bool | None = None, batch: int = 500) -> Iterator[tuple[str, FileEntry]]:
        """(key, entry) in key order, read in batches (the caller may mark entries done meanwhile)."""
        last = ""
        while True:
            clause = "" if done is None else f" AND done = {int(done)}"
            rows = self.conn.execute(f"SELECT key, data FROM entries WHERE key > ?{clause} ORDER BY key LIMIT ?",  # noqa: S608
                                     (last, batch)).fetchall()  # fmt: skip
            if not rows:
                return
            for key, data in rows:
                yield key, parse_entry(json.loads(data))
            last = rows[-1][0]

    def mark(self, key: str, outcome: str) -> None:
        self.conn.execute("UPDATE entries SET done = 1, outcome = ? WHERE key = ?", (outcome, key))

    def commit(self) -> None:
        self.conn.commit()

    def outcomes(self) -> dict[str, int]:
        return {str(o): int(n) for o, n in self.conn.execute(
            "SELECT outcome, count(*) FROM entries WHERE done = 1 GROUP BY outcome")}  # fmt: skip

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row[0]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))
        self.conn.commit()
