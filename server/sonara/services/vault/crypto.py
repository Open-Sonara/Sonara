"""Encryption for Sonara Vault repositories: age v1 (X25519) through ``pyrage``, streaming with the plaintext and
stored SHA-256 computed in the same pass, recovery key files, and object naming.

* Objects, manifests, catalogs and deletion records of an encrypted repository are age files encrypted to the active
  key's recipient (one stanza). ``encrypt_stream``/``decrypt_stream`` work on file-like objects with ``read(n)`` and
  ``write(b)``; ``encrypt_file``/``decrypt_file`` write to ``<target>.partial`` and promote only after success. A
  tampered age file fails *after* some plaintext was written, so a partial file is never promoted.
* ``pyrage`` holds the GIL while it works: encrypt and decrypt bulk data only in Celery workers and the command line,
  never in API request threads. Small things (key files, manifests) are fine anywhere.
* The key file (what the recovery kit, the passphrase and the offline recipients unlock) is JSON:
  ``{"format":"sonara-vault-key","version":1,"key_id","identity","naming_key","repository_ids"}``. The passphrase
  wrapping uses age's scrypt recipient (``pyrage.passphrase``, in memory, about 1 GiB of work: small data only).
* Object names: ``objects/<h[:2]>/<h>``. Unencrypted repositories use h = the plaintext SHA-256 (hex); encrypted ones
  h = HMAC-SHA256(naming key, plaintext SHA-256 raw bytes), so the provider can't test for known content.

Nothing here logs or returns identities, naming keys or passphrases except to the caller that asked for them.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Protocol

import pyrage
from pyrage import passphrase as age_passphrase
from pyrage import x25519

IDENTITY_PREFIX = "AGE-SECRET-KEY-1"
RECIPIENT_PREFIX = "age1"
KEY_FILE_FORMAT = "sonara-vault-key"
KEY_FILE_VERSION = 1
NAMING_KEY_BYTES = 32
_CHUNK = 1024 * 1024
_KEY_FILE_MAX_BYTES = 64 * 1024
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_RECIPIENT = re.compile(r"^age1[02-9ac-hj-np-z]{58}$")

__all__ = [
    "CryptoError",
    "DecryptFailed",
    "GeneratedIdentity",
    "KeyFile",
    "RecoveryKit",
    "StreamResult",
    "build_key_file",
    "build_recovery_kit",
    "constant_time_equal",
    "copy_stream",
    "decrypt_bytes",
    "decrypt_file",
    "decrypt_stream",
    "encrypt_bytes",
    "encrypt_file",
    "encrypt_stream",
    "generate_identity",
    "new_naming_key",
    "object_digest",
    "object_name",
    "parse_key_file",
    "parse_recipient",
    "parse_recovery_kit",
    "recipient_of",
    "unwrap_key_file_identity",
    "unwrap_key_file_passphrase",
    "wrap_key_file_passphrase",
    "wrap_key_file_recipients",
]


class CryptoError(Exception):
    """A key, recipient or key file is invalid, or encryption failed. Messages never contain key material."""


class DecryptFailed(CryptoError):
    """The data couldn't be decrypted: the wrong key, or the file was damaged or tampered with."""


class _Readable(Protocol):
    def read(self, n: int = -1, /) -> bytes: ...


class _Writable(Protocol):
    def write(self, data: bytes, /) -> int: ...


@dataclass(frozen=True)
class GeneratedIdentity:
    identity: str  # AGE-SECRET-KEY-1… (secret)
    recipient: str  # age1… (public)


@dataclass(frozen=True)
class StreamResult:
    """What passed through: the plaintext's SHA-256 and size and the stored (possibly encrypted) bytes' SHA-256 and
    size. For an unencrypted copy both are the same."""

    plaintext_sha256: bytes
    plaintext_size: int
    stored_sha256: bytes
    stored_size: int


@dataclass(frozen=True)
class KeyFile:
    key_id: str
    identity: str
    naming_key: bytes | None
    repository_ids: tuple[str, ...]


# --- keys ---------------------------------------------------------------------------------------------------------


def generate_identity() -> GeneratedIdentity:
    """A new age X25519 identity and its recipient."""
    identity = x25519.Identity.generate()
    return GeneratedIdentity(identity=str(identity), recipient=str(identity.to_public()))


def _identity(value: str) -> Any:
    try:
        return x25519.Identity.from_str(value.strip())
    except Exception:
        raise CryptoError("That is not an age identity (AGE-SECRET-KEY-1…).") from None


def recipient_of(identity: str) -> str:
    """The recipient (public key) of an identity."""
    return str(_identity(identity).to_public())


def parse_recipient(value: str) -> str:
    """Validate an age X25519 recipient (``age1…``, as ``age-keygen -pq=false`` prints it) and return it normalized.
    Plugin, SSH and post-quantum recipients are refused (age 1.4's ``age-keygen`` makes post-quantum keys by default:
    the message says how to make a classic one)."""
    candidate = value.strip()
    if candidate.lower().startswith("age1pq1"):
        raise CryptoError(
            "Post-quantum age keys aren't supported yet. Make a classic key with age-keygen -pq=false and paste "
            "its public key (age1…, 62 characters)."
        )
    if not _RECIPIENT.fullmatch(candidate):
        raise CryptoError(
            "That is not an age X25519 recipient (a public key starting with age1, 62 characters)."
        )
    try:
        return str(x25519.Recipient.from_str(candidate))
    except Exception:
        raise CryptoError("That is not a valid age recipient.") from None


def _recipients(values: Iterable[str]) -> list[Any]:
    parsed = [x25519.Recipient.from_str(parse_recipient(v)) for v in values]
    if not parsed:
        raise CryptoError("At least one recipient is needed.")
    return parsed


def _identities(values: Iterable[str]) -> list[Any]:
    parsed = [_identity(v) for v in values]
    if not parsed:
        raise CryptoError("At least one identity is needed.")
    return parsed


def new_naming_key() -> bytes:
    """32 random bytes for HMAC object names of an encrypted repository."""
    return secrets.token_bytes(NAMING_KEY_BYTES)


# --- streams ------------------------------------------------------------------------------------------------------


class _HashingReader:
    def __init__(self, source: _Readable) -> None:
        self._source = source
        self.hash = hashlib.sha256()
        self.size = 0

    def read(self, n: int = -1, /) -> bytes:
        data = self._source.read(n)
        self.hash.update(data)
        self.size += len(data)
        return data


class _HashingWriter:
    def __init__(self, target: _Writable) -> None:
        self._target = target
        self.hash = hashlib.sha256()
        self.size = 0

    def write(self, data: bytes, /) -> int:
        data = bytes(data)
        self.hash.update(data)
        self.size += len(data)
        self._target.write(data)
        return len(data)

    def flush(self) -> None:
        flush = getattr(self._target, "flush", None)
        if flush is not None:
            flush()


def encrypt_stream(source: _Readable, target: _Writable, recipients: Iterable[str]) -> StreamResult:
    """Encrypt ``source`` into ``target`` for ``recipients`` (age, binary). Returns plaintext and stored hashes."""
    parsed = _recipients(recipients)
    reader, writer = _HashingReader(source), _HashingWriter(target)
    try:
        pyrage.encrypt_io(reader, writer, parsed)
    except (pyrage.EncryptError, pyrage.RecipientError) as exc:
        raise CryptoError("Encryption failed.") from exc
    return StreamResult(reader.hash.digest(), reader.size, writer.hash.digest(), writer.size)


def decrypt_stream(source: _Readable, target: _Writable, identities: Iterable[str]) -> StreamResult:
    """Decrypt ``source`` into ``target``. On ``DecryptFailed`` some plaintext may already have been written: write
    to a temporary place (``decrypt_file`` does)."""
    parsed = _identities(identities)
    reader, writer = _HashingReader(source), _HashingWriter(target)
    try:
        pyrage.decrypt_io(reader, writer, parsed)
    except (pyrage.DecryptError, pyrage.IdentityError, OSError, ValueError) as exc:
        raise DecryptFailed(
            "The data couldn't be decrypted (wrong key, or damaged or altered data)."
        ) from exc
    return StreamResult(writer.hash.digest(), writer.size, reader.hash.digest(), reader.size)


def copy_stream(source: _Readable, target: _Writable) -> StreamResult:
    """Copy without encryption, hashing as it goes (plaintext and stored are the same bytes)."""
    digest, size = hashlib.sha256(), 0
    while chunk := source.read(_CHUNK):
        digest.update(chunk)
        size += len(chunk)
        target.write(chunk)
    raw = digest.digest()
    return StreamResult(raw, size, raw, size)


def encrypt_bytes(data: bytes, recipients: Iterable[str]) -> bytes:
    """Encrypt small data in memory (manifests, deletion records, key files)."""
    try:
        return bytes(pyrage.encrypt(data, _recipients(recipients)))
    except (pyrage.EncryptError, pyrage.RecipientError) as exc:
        raise CryptoError("Encryption failed.") from exc


def decrypt_bytes(data: bytes, identities: Iterable[str]) -> bytes:
    try:
        return bytes(pyrage.decrypt(data, _identities(identities)))
    except (pyrage.DecryptError, pyrage.IdentityError, OSError, ValueError) as exc:
        raise DecryptFailed(
            "The data couldn't be decrypted (wrong key, or damaged or altered data)."
        ) from exc


# --- files (write to .partial, promote after success) -----------------------------------------------------------


def _partial(target: Path) -> Path:
    return target.with_name(target.name + ".partial")


def _promote(partial: Path, target: Path) -> None:
    with open(partial, "rb+") as handle:
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, target)


def encrypt_file(source: Path, target: Path, recipients: Iterable[str] | None) -> StreamResult:
    """Encrypt (or, with ``recipients=None``, copy) ``source`` to ``target`` through ``<target>.partial``."""
    partial = _partial(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(source, "rb") as src, open(partial, "wb") as dst:
            result = (
                copy_stream(src, dst) if recipients is None else encrypt_stream(src, dst, list(recipients))
            )
        _promote(partial, target)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    return result


def decrypt_file(
    source: Path | IO[bytes],
    target: Path,
    identities: Iterable[str] | None,
    *,
    expected_sha256: bytes | None = None,
    expected_size: int | None = None,
) -> StreamResult:
    """Decrypt (or, with ``identities=None``, copy) into ``<target>.partial``, check the plaintext SHA-256 and size
    when given (``DecryptFailed`` on a mismatch), then promote to ``target``. The partial file is removed on any
    failure, so ``target`` only ever holds verified plaintext."""
    partial = _partial(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with contextlib.ExitStack() as stack:
            src = stack.enter_context(open(source, "rb")) if isinstance(source, Path) else source
            dst = stack.enter_context(open(partial, "wb"))
            result = (
                copy_stream(src, dst) if identities is None else decrypt_stream(src, dst, list(identities))
            )
        if expected_sha256 is not None and not constant_time_equal(result.plaintext_sha256, expected_sha256):
            raise DecryptFailed("The restored data doesn't match its recorded SHA-256.")
        if expected_size is not None and result.plaintext_size != expected_size:
            raise DecryptFailed("The restored data doesn't have its recorded size.")
        _promote(partial, target)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    return result


# --- key files ----------------------------------------------------------------------------------------------------


def build_key_file(
    *, key_id: str, identity: str, naming_key: bytes | None, repository_ids: Iterable[str]
) -> bytes:
    """The key file JSON (UTF-8). It holds the secret identity: encrypt it before it leaves memory."""
    _identity(identity)
    if naming_key is not None and len(naming_key) != NAMING_KEY_BYTES:
        raise CryptoError("A naming key is 32 bytes.")
    document = {
        "format": KEY_FILE_FORMAT,
        "version": KEY_FILE_VERSION,
        "key_id": key_id,
        "identity": identity,
        "naming_key": naming_key.hex() if naming_key is not None else None,
        "repository_ids": sorted({str(r) for r in repository_ids}),
    }
    return json.dumps(document, separators=(",", ":")).encode("utf-8")


def parse_key_file(data: bytes) -> KeyFile:
    """Read a key file (refuses other formats and versions newer than 1)."""
    if len(data) > _KEY_FILE_MAX_BYTES:
        raise CryptoError("That is not a Sonara Vault key file.")
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise CryptoError("That is not a Sonara Vault key file.") from None
    if not isinstance(document, dict) or document.get("format") != KEY_FILE_FORMAT:
        raise CryptoError("That is not a Sonara Vault key file.")
    version = document.get("version")
    if not isinstance(version, int) or version < 1:
        raise CryptoError("That is not a Sonara Vault key file.")
    if version > KEY_FILE_VERSION:
        raise CryptoError("This key file was written by a newer Sonara; update Sonara to read it.")
    identity, key_id = document.get("identity"), document.get("key_id")
    if not isinstance(identity, str) or not isinstance(key_id, str):
        raise CryptoError("The key file is incomplete.")
    _identity(identity)
    naming = document.get("naming_key")
    if naming is not None and (not isinstance(naming, str) or not _HEX64.fullmatch(naming)):
        raise CryptoError("The key file's naming key is invalid.")
    repositories = document.get("repository_ids") or []
    if not isinstance(repositories, list) or not all(isinstance(r, str) for r in repositories):
        raise CryptoError("The key file is incomplete.")
    return KeyFile(
        key_id=key_id,
        identity=identity,
        naming_key=bytes.fromhex(naming) if naming else None,
        repository_ids=tuple(repositories),
    )


def wrap_key_file_passphrase(key_file: bytes, passphrase: str) -> bytes:
    """Encrypt a key file with a recovery passphrase (age scrypt). Small data only: scrypt takes about a second."""
    if len(passphrase) < 12:
        raise CryptoError("A recovery passphrase needs at least 12 characters.")
    try:
        return bytes(age_passphrase.encrypt(key_file, passphrase))
    except Exception as exc:
        raise CryptoError("Encryption failed.") from exc


def unwrap_key_file_passphrase(data: bytes, passphrase: str) -> bytes:
    try:
        return bytes(age_passphrase.decrypt(data, passphrase))
    except Exception:
        raise DecryptFailed("The passphrase is wrong or the key file is damaged.") from None


def wrap_key_file_recipients(key_file: bytes, recipients: Iterable[str]) -> bytes:
    """Encrypt a key file to offline recipients (``age1…`` public keys whose private part Sonara never sees)."""
    return encrypt_bytes(key_file, list(recipients))


def unwrap_key_file_identity(data: bytes, identities: Iterable[str]) -> bytes:
    """Decrypt a key file wrapped for offline recipients with one of their identities."""
    return decrypt_bytes(data, identities)


# --- recovery kits ------------------------------------------------------------------------------------------------

_KIT_HEADER = "# Sonara Vault recovery kit"
_KIT_IDENTITY = re.compile(r"\bAGE-SECRET-KEY-1[0-9A-Z]{58}\b")
_KIT_KEY_ID = re.compile(r"^key_id:\s*(vk_[0-9a-f]{10})\s*$", re.MULTILINE)
_KIT_REPOSITORY = re.compile(
    r"^repository:\s*([0-9a-f-]{36})\s+naming_key:\s*([0-9a-f]{64})\b.*$", re.MULTILINE
)


@dataclass(frozen=True)
class RecoveryKit:
    key_id: str
    identity: str
    naming_keys: dict[str, bytes]  # repository id -> naming key


def build_recovery_kit(
    *,
    key_id: str,
    label: str,
    created_at: str,
    identity: str,
    repositories: Iterable[tuple[str, str, bytes | None]],
) -> str:
    """The recovery kit text (shown once): the identity and, per repository (id, destination name, naming key), the
    naming key. Anyone holding it can read every backup encrypted with this key: keep it offline."""
    _identity(identity)
    lines = [
        _KIT_HEADER,
        "#",
        "# Anyone who has this file can read your encrypted backups. Keep it offline (printed, or on a USB stick in",
        "# a safe place), never next to the backups. The command-line recovery reads it with --key-file.",
        "#",
        f"# Label: {label.replace(chr(10), ' ')}",
        f"# Created: {created_at}",
        "",
        f"key_id: {key_id}",
        f"identity: {identity}",
    ]
    for repository_id, name, naming in repositories:
        if naming is not None:
            clean = name.replace("\n", " ")[:100]
            lines.append(f"repository: {repository_id} naming_key: {naming.hex()} # {clean}")
    return "\n".join(lines) + "\n"


def parse_recovery_kit(text: str) -> RecoveryKit:
    """Read a recovery kit (or any text holding one age identity and a ``key_id:`` line)."""
    identities = set(_KIT_IDENTITY.findall(text))
    if len(identities) != 1:
        raise CryptoError(
            "That is not a Sonara Vault recovery kit (it needs exactly one AGE-SECRET-KEY-1 line)."
        )
    identity = identities.pop()
    _identity(identity)
    key_match = _KIT_KEY_ID.search(text)
    return RecoveryKit(key_id=key_match.group(1) if key_match else "", identity=identity,
                       naming_keys={m.group(1): bytes.fromhex(m.group(2)) for m in _KIT_REPOSITORY.finditer(text)})  # fmt: skip


# --- names --------------------------------------------------------------------------------------------------------


def object_digest(plaintext_sha256: bytes, naming_key: bytes | None) -> str:
    """The hex name of an object: the plaintext SHA-256, or its HMAC with the repository's naming key."""
    if len(plaintext_sha256) != 32:
        raise ValueError("a SHA-256 digest is 32 bytes")
    if naming_key is None:
        return plaintext_sha256.hex()
    return hmac.new(naming_key, plaintext_sha256, hashlib.sha256).hexdigest()


def object_name(plaintext_sha256: bytes, naming_key: bytes | None) -> str:
    """The repository-relative name of a content object: ``objects/<2 hex>/<64 hex>``."""
    digest = object_digest(plaintext_sha256, naming_key)
    return f"objects/{digest[:2]}/{digest}"


def constant_time_equal(a: bytes | str, b: bytes | str) -> bool:
    if isinstance(a, str):
        a = a.encode()
    if isinstance(b, str):
        b = b.encode()
    return hmac.compare_digest(a, b)
