"""This installation's identity (decisions §14, MD43): a random id generated once and kept in
``system_settings['instance']``, named in exported migration bundles so an import can tell a bundle from this server
from one from another server. Restored backups share every row UUID, so rows can't tell; the instance id is the
installation's own.

Migration 0077 creates it on upgrade; :func:`instance_id` creates it lazily the same way (``INSERT … ON CONFLICT DO
NOTHING``) when it's missing, so a fresh database or a test that cleared ``system_settings`` gets one too. Instance
migration helpers (moving a whole server, §54.45) are MP's and live here too.
"""

from __future__ import annotations

import json
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

KEY = "instance"


def instance_id(db: Session) -> str:
    """This installation's id (created on first use when missing; race-safe)."""
    value = db.execute(
        text("SELECT value->>'instance_id' FROM system_settings WHERE key = :k"), {"k": KEY}
    ).scalar()
    if value:
        return str(value)
    db.execute(
        text(
            "INSERT INTO system_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) ON CONFLICT (key) DO NOTHING"
        ),
        {"k": KEY, "v": json.dumps({"instance_id": str(uuid.uuid4())})},
    )
    value = db.execute(
        text("SELECT value->>'instance_id' FROM system_settings WHERE key = :k"), {"k": KEY}
    ).scalar()
    if not value:  # a row without an id (never written by Sonara): give it one
        new = str(uuid.uuid4())
        db.execute(
            text("UPDATE system_settings SET value = value || CAST(:v AS jsonb) WHERE key = :k"),
            {"k": KEY, "v": json.dumps({"instance_id": new})},
        )
        return new
    return str(value)


def describe(db: Session) -> dict[str, object]:
    """What administrators see about this installation for moving data between servers (MP): its id, the Sonara
    version and the bundle format it writes."""
    from sonara import __version__
    from sonara.services.migrate.bundles import BUNDLE_FORMAT, FORMAT_VERSION, SUFFIX

    return {"instance_id": instance_id(db), "sonara_version": __version__, "bundle_format": BUNDLE_FORMAT,
            "bundle_format_version": FORMAT_VERSION, "bundle_suffix": SUFFIX}  # fmt: skip


def is_local(db: Session, origin: str | None) -> bool:
    """Whether an origin instance id (from a bundle) is this installation's (echo prevention, MX49)."""
    return bool(origin) and origin == instance_id(db)


__all__ = ["KEY", "describe", "instance_id", "is_local"]
