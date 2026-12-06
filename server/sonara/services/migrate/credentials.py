"""Source credentials (decisions §3): encrypted with ``core.crypto`` (Fernet), kept apart from every other migration
row, never returned, logged, exported or put in reports and templates.

* :func:`store` saves (or replaces) a source's one credential. ``extra`` holds further secret fields (a Subsonic
  username with its password, module adapter fields declared secret) as one encrypted JSON object.
* :func:`resolve` decrypts it for the adapter that needs it; :class:`ResolvedCredential` hides its values from
  ``repr`` and ``str`` so a stray log line can't leak them.
* :func:`out` is the only shape the API returns: the kind, a four-character hint, when it is removed, whether a CA
  certificate is set; never a value.
* :func:`remove_after_completion` and :func:`expire_due` delete credentials marked ``completion`` (when the job
  that used them ends) and ``timestamp`` (at ``expires_at``; ``migrate.cleanup``).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from cryptography.x509 import load_pem_x509_certificates
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import MigrationSource, MigrationSourceCredential
from sonara.models.migrate import CREDENTIAL_KINDS, CREDENTIAL_REMOVAL

Kind = Literal["api_key", "token", "password", "oauth_ref"]
Removal = Literal["never", "completion", "timestamp"]
MAX_SECRET = 4096
MAX_CA_PEM = 64 * 1024


@dataclass(frozen=True, slots=True)
class ResolvedCredential:
    """A decrypted credential for one use. Its values never appear in ``repr``/``str``."""

    kind: str
    secret: str | None = field(repr=False, default=None)
    extra: dict[str, str] = field(repr=False, default_factory=dict)
    ca_pem: str | None = field(repr=False, default=None)

    def __str__(self) -> str:
        return f"<credential {self.kind}>"

    def values(self) -> list[str]:
        """Every secret value (for redaction in error messages)."""
        return [v for v in (self.secret, *self.extra.values()) if v]


def _hint(secret: str | None) -> str | None:
    return secret[-4:] if secret and len(secret) >= 12 else None


def _check_ca(ca_pem: str | None) -> str | None:
    if ca_pem is None or not ca_pem.strip():
        return None
    if len(ca_pem) > MAX_CA_PEM:
        raise ValidationFailed({"ca_pem": ["the certificate is too large"]})
    try:
        certificates = load_pem_x509_certificates(ca_pem.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise ValidationFailed({"ca_pem": ["a PEM certificate (-----BEGIN CERTIFICATE-----)"]}) from None
    if not certificates:
        raise ValidationFailed({"ca_pem": ["a PEM certificate (-----BEGIN CERTIFICATE-----)"]})
    return ca_pem.strip() + "\n"


def store(
    db: Session,
    source: MigrationSource,
    *,
    kind: Kind,
    secret: str | None,
    extra: dict[str, str] | None = None,
    ca_pem: str | None = None,
    remove_after: Removal = "never",
    expires_at: datetime | None = None,
) -> MigrationSourceCredential:
    """Save the source's credential (replacing an earlier one). Validates sizes and the CA certificate."""
    if kind not in CREDENTIAL_KINDS:
        raise ValidationFailed({"kind": [f"one of {', '.join(CREDENTIAL_KINDS)}"]})
    if remove_after not in CREDENTIAL_REMOVAL:
        raise ValidationFailed({"remove_after": [f"one of {', '.join(CREDENTIAL_REMOVAL)}"]})
    if (remove_after == "timestamp") != (expires_at is not None):
        raise ValidationFailed(
            {"expires_at": ["set a time exactly when the credential is removed at a time"]}
        )
    extra_clean = {str(k)[:64]: str(v) for k, v in (extra or {}).items() if v is not None}
    # a module's secret settings live in ``extra`` alone, and a Plex source keeps its CA certificate before its sign-in
    holds_other = kind != "password" and bool(extra_clean or (ca_pem or "").strip())
    if kind != "oauth_ref" and not (secret or "").strip() and not holds_other:
        raise ValidationFailed({"secret": ["required"]})
    if secret is not None and len(secret) > MAX_SECRET:
        raise ValidationFailed({"secret": ["too long"]})
    if len(json.dumps(extra_clean)) > MAX_SECRET:
        raise ValidationFailed({"extra": ["too long"]})
    row = db.scalar(select(MigrationSourceCredential).where(MigrationSourceCredential.source_id == source.id))
    if row is None:
        row = MigrationSourceCredential(source_id=source.id, kind=kind)
        db.add(row)
    row.kind = kind
    row.secret_encrypted = encrypt_secret(secret) if secret else None
    row.extra_encrypted = encrypt_secret(json.dumps(extra_clean)) if extra_clean else None
    row.ca_pem = _check_ca(ca_pem)
    row.key_hint = _hint(secret)
    row.remove_after, row.expires_at = remove_after, expires_at
    db.flush()
    return row


def get(db: Session, source_id: uuid.UUID) -> MigrationSourceCredential | None:
    return db.scalar(
        select(MigrationSourceCredential).where(MigrationSourceCredential.source_id == source_id)
    )


def resolve(db: Session, source: MigrationSource) -> ResolvedCredential | None:
    """The source's decrypted credential (None when it has none). Marks it used."""
    row = get(db, source.id)
    if row is None:
        return None
    row.last_used_at = utcnow()
    extra: dict[str, str] = {}
    if row.extra_encrypted:
        loaded = json.loads(decrypt_secret(row.extra_encrypted))
        extra = {str(k): str(v) for k, v in loaded.items()} if isinstance(loaded, dict) else {}
    return ResolvedCredential(kind=row.kind,
                              secret=decrypt_secret(row.secret_encrypted) if row.secret_encrypted else None,
                              extra=extra, ca_pem=row.ca_pem)  # fmt: skip


def out(row: MigrationSourceCredential | None) -> dict[str, Any] | None:
    """The API shape: never a value."""
    if row is None:
        return None
    return {"kind": row.kind, "key_hint": row.key_hint, "remove_after": row.remove_after,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None, "has_ca": bool(row.ca_pem),
            "has_extra": row.extra_encrypted is not None, "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
            "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None}  # fmt: skip


def delete_for(db: Session, source_id: uuid.UUID) -> bool:
    """Delete the source's credential (disconnect). True when there was one."""
    result = db.execute(
        delete(MigrationSourceCredential).where(MigrationSourceCredential.source_id == source_id)
    )
    return bool(getattr(result, "rowcount", 0))


def remove_after_completion(db: Session, source_id: uuid.UUID) -> bool:
    """Delete the source's credential if it was marked for removal when its job ends."""
    result = db.execute(delete(MigrationSourceCredential).where(
        MigrationSourceCredential.source_id == source_id, MigrationSourceCredential.remove_after == "completion"))  # fmt: skip
    return bool(getattr(result, "rowcount", 0))


def expire_due(db: Session, now: datetime | None = None) -> int:
    """Delete credentials whose removal time has passed (``migrate.cleanup``). Returns how many."""
    now = now or utcnow()
    result = db.execute(delete(MigrationSourceCredential).where(
        MigrationSourceCredential.remove_after == "timestamp", MigrationSourceCredential.expires_at <= now))  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


__all__ = ["ResolvedCredential", "delete_for", "expire_due", "get", "out", "remove_after_completion", "resolve",
           "store"]  # fmt: skip
