"""Secret key management and symmetric encryption of stored third-party credentials."""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import secrets
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from sonara.core.config import get_settings

logger = logging.getLogger(__name__)

SECRET_FILE_NAME = "secret.key"  # noqa: S105 - a file name, not a secret
_MIN_SECRET_BYTES = 32


class CredentialDecryptionError(Exception):
    """Stored credentials could not be decrypted (the secret key changed or data is corrupt)."""


def _read_secret_file(path: Path) -> bytes | None:
    try:
        raw = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    if not raw:
        return None
    return raw.encode("ascii")


def load_or_create_secret(config_dir: Path) -> bytes:
    """Load the persistent secret key, creating it atomically on first start.

    Several processes (api, worker, scheduler) may start simultaneously; ``O_EXCL`` guarantees exactly
    one of them writes the key and the others read the same value.
    """
    path = config_dir / SECRET_FILE_NAME
    existing = _read_secret_file(path)
    if existing:
        return existing

    config_dir.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(48).encode("ascii")
    # unique per call, not just per process: threads of one process may start at the same moment too
    tmp = config_dir / f".{SECRET_FILE_NAME}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, key + b"\n")
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        # os.link fails if the target exists, so a concurrent creator cannot be overwritten.
        os.link(tmp, path)
        logger.info("generated a new secret key", extra={"path": str(path)})
    except FileExistsError:
        pass
    except OSError:
        # Filesystems without hard links: fall back to an exclusive rename-if-absent.
        if not path.exists():
            os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
    final = _read_secret_file(path)
    if not final:
        raise RuntimeError(f"Unable to read secret key from {path}")
    return final


@lru_cache
def master_secret() -> bytes:
    settings = get_settings()
    if settings.secret_key is not None:
        value = settings.secret_key.get_secret_value().encode("utf-8")
        if len(value) < _MIN_SECRET_BYTES:
            raise RuntimeError("SONARA_SECRET_KEY must be at least 32 characters long")
        return value
    return load_or_create_secret(settings.resolved_config_dir)


def derive_key(purpose: str, length: int = 32) -> bytes:
    """Derive an independent subkey for ``purpose`` from the master secret (HKDF-SHA256)."""
    hkdf = HKDF(algorithm=hashes.SHA256(), length=length, salt=b"sonara/v1", info=purpose.encode("utf-8"))
    return hkdf.derive(master_secret())


@lru_cache
def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(derive_key("credentials")))


def encrypt_secret(plaintext: str) -> bytes:
    return _fernet().encrypt(plaintext.encode("utf-8"))


def decrypt_secret(ciphertext: bytes) -> str:
    try:
        return _fernet().decrypt(ciphertext).decode("utf-8")
    except InvalidToken as exc:
        raise CredentialDecryptionError("stored credential could not be decrypted") from exc
