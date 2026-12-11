"""Checks of a restored database and its media (owner: the recovery builder, decisions §11): restore tests run them
against their temporary database, recovery mode against the live one after an instance restore (§55.28 steps 11
and 12). Every check answers ``{"status": "passed"|"failed"|"skipped"|"not_available", "message", …counts}`` and
only reads (``amcheck`` creates its extension in a temporary test database only).
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

logger = logging.getLogger("sonara.vault.recovery_checks")

DECODE_SECONDS = 30
DECODE_TIMEOUT_S = 120

__all__ = ["database_checks", "decode", "head_revision"]


def _result(status: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"status": status, "message": message, **extra}


def head_revision() -> str:
    from alembic.script import ScriptDirectory

    from sonara.db.migrations import alembic_config

    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    return str(head)


def _scalar(conn: Connection, sql: str, **params: Any) -> Any:
    return conn.execute(text(sql), params).scalar()


def schema_at_head(conn: Connection) -> dict[str, Any]:
    current = _scalar(conn, "SELECT version_num FROM alembic_version")
    head = head_revision()
    if current == head:
        return _result("passed", "The schema is at this Sonara's version.", revision=current)
    return _result("failed", "The schema isn't at this Sonara's version.", revision=current, head=head)


def foreign_keys(conn: Connection) -> dict[str, Any]:
    total = _scalar(conn, "SELECT count(*) FROM pg_constraint WHERE contype = 'f' "
                          "AND connamespace = 'public'::regnamespace")  # fmt: skip
    invalid = _scalar(conn, "SELECT count(*) FROM pg_constraint WHERE contype = 'f' "
                            "AND connamespace = 'public'::regnamespace AND NOT convalidated")  # fmt: skip
    if invalid:
        return _result(
            "failed", f"{invalid} foreign keys aren't validated.", constraints=total, invalid=invalid
        )
    return _result("passed", f"All {total} foreign keys are validated.", constraints=total)


def users_and_roles(conn: Connection) -> dict[str, Any]:
    people = _scalar(conn, "SELECT count(*) FROM users WHERE kind = 'person' AND is_active")
    roles = _scalar(conn, "SELECT count(*) FROM roles")
    admin_grants = _scalar(conn, "SELECT count(*) FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
                                 "WHERE r.code = 'admin'")  # fmt: skip
    admins = _scalar(conn, "SELECT count(DISTINCT u.id) FROM users u JOIN user_roles ur ON ur.user_id = u.id "
                           "JOIN roles r ON r.id = ur.role_id WHERE r.code = 'admin' AND u.is_active "
                           "AND u.kind = 'person'")  # fmt: skip
    orphaned = _scalar(conn, "SELECT count(*) FROM role_permissions rp LEFT JOIN permissions p "
                             "ON p.code = rp.permission_code WHERE p.code IS NULL")  # fmt: skip
    extra = {"people": people, "roles": roles, "admins": admins, "admin_permissions": admin_grants}
    if not roles or not admin_grants:
        return _result("failed", "The roles or their permissions are missing.", **extra)
    if orphaned:
        return _result("failed", f"{orphaned} role grants name unknown permissions.", **extra)
    if people and not admins:
        return _result("failed", "No active person holds the administrator role.", **extra)
    return _result("passed", f"{people} people, {roles} roles, {admins} administrator(s).", **extra)


def playlist_references(conn: Connection) -> dict[str, Any]:
    entries = _scalar(conn, "SELECT count(*) FROM playlist_entries")
    dangling = _scalar(conn, "SELECT count(*) FROM playlist_entries e WHERE e.track_id IS NULL "
                             "AND e.external_recording_id IS NULL AND e.title_snapshot IS NULL")  # fmt: skip
    if dangling:
        return _result("failed", f"{dangling} playlist entries point at nothing and carry no snapshot.",
                       entries=entries, dangling=dangling)  # fmt: skip
    return _result(
        "passed", f"{entries} playlist entries reference recordings or carry snapshots.", entries=entries
    )


def relationships(conn: Connection) -> dict[str, Any]:
    total = _scalar(conn, "SELECT count(*) FROM recording_relationships")
    mutual = _scalar(conn, "SELECT count(*) FROM recording_relationships a JOIN recording_relationships b "
                           "ON a.kind = 'derived_from' AND b.kind = 'derived_from' AND a.track_id = b.related_track_id "
                           "AND a.related_track_id = b.track_id AND a.status = 'confirmed' "
                           "AND b.status = 'confirmed' AND a.id < b.id")  # fmt: skip
    wrong_primary = _scalar(conn, "SELECT count(*) FROM tracks t JOIN audio_files f ON f.id = t.primary_audio_file_id "
                                  "WHERE f.track_id IS DISTINCT FROM t.id")  # fmt: skip
    extra = {"relationships": total, "mutual": mutual, "foreign_primary_files": wrong_primary}
    if mutual or wrong_primary:
        return _result("failed", "Some recordings' relationships or primary files are inconsistent.", **extra)
    return _result("passed", f"{total} recording relationships are consistent.", **extra)


def catalog(conn: Connection) -> dict[str, Any]:
    counts = {name: _scalar(conn, f"SELECT count(*) FROM {name}")  # noqa: S608 - fixed table names
              for name in ("artists", "albums", "tracks", "audio_files", "playlists")}  # fmt: skip
    present = _scalar(conn, "SELECT count(*) FROM audio_files WHERE status = 'present'")
    return _result("passed", f"{counts['tracks']} recordings, {present} audio files present.",
                   **counts, present_files=present)  # fmt: skip


def configuration(conn: Connection) -> dict[str, Any]:
    """Every stored settings group parses with this Sonara's schemas."""
    from pydantic import ValidationError

    from sonara.services.settings import _INTERNAL_GROUPS, GROUPS

    schemas = {**GROUPS, **_INTERNAL_GROUPS}
    bad: list[str] = []
    checked = 0
    for key, value in conn.execute(text("SELECT key, value FROM system_settings")):
        schema = schemas.get(key)
        if schema is None:
            continue
        checked += 1
        try:
            schema.model_validate(value or {})
        except ValidationError:
            bad.append(str(key))
    if bad:
        return _result("failed", f"Settings that don't match this Sonara: {', '.join(sorted(bad)[:20])}.",
                       groups=checked, invalid=sorted(bad)[:20])  # fmt: skip
    return _result("passed", f"{checked} settings groups match this Sonara's schemas.", groups=checked)


def amcheck(conn: Connection, *, allowed: bool) -> dict[str, Any]:
    """B-tree index checks with ``amcheck`` (only where the role may create the extension: a temporary test
    database)."""
    if not allowed:
        return _result("not_available", "Index checks need a role that may create the amcheck extension.")
    available = _scalar(conn, "SELECT count(*) FROM pg_available_extensions WHERE name = 'amcheck'")
    if not available:
        return _result("not_available", "The amcheck extension isn't installed on the database server.")
    try:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS amcheck"))
        indexes = [row[0] for row in conn.execute(text(
            "SELECT c.oid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_am am ON am.oid = c.relam "
            "WHERE am.amname = 'btree' AND c.relnamespace = 'public'::regnamespace AND c.relpersistence = 'p'"))]  # fmt: skip
        for oid in indexes:
            conn.execute(text("SELECT bt_index_check(:oid)"), {"oid": oid})
    except Exception as exc:
        original = getattr(exc, "orig", exc)
        message = str(original).strip().splitlines()[0][:200] if str(original).strip() else type(exc).__name__
        return _result("failed", f"An index check failed: {message}")
    return _result("passed", f"{len(indexes)} indexes checked with amcheck.", indexes=len(indexes))


CHECKS = ("schema_at_head", "foreign_keys", "users_and_roles", "catalog", "playlist_references", "relationships",
          "configuration")  # fmt: skip


def database_checks(conn: Connection, *, amcheck_allowed: bool | None = None) -> dict[str, dict[str, Any]]:
    """Run every database check (each in a savepoint, so one failing query never hides the others). ``amcheck`` is
    included when ``amcheck_allowed`` is given."""
    functions = {"schema_at_head": schema_at_head, "foreign_keys": foreign_keys, "users_and_roles": users_and_roles,
                 "catalog": catalog, "playlist_references": playlist_references, "relationships": relationships,
                 "configuration": configuration}  # fmt: skip
    out: dict[str, dict[str, Any]] = {}
    for name in CHECKS:
        try:
            with conn.begin_nested():
                out[name] = functions[name](conn)
        except Exception as exc:
            logger.warning("restore check %s failed to run", name, exc_info=True)
            out[name] = _result("failed", f"The check couldn't run ({type(exc).__name__}).")
    if amcheck_allowed is not None:
        try:
            with conn.begin_nested():
                out["amcheck"] = amcheck(conn, allowed=amcheck_allowed)
        except Exception as exc:
            out["amcheck"] = _result("failed", f"The check couldn't run ({type(exc).__name__}).")
    return out


def decode(path: Path, *, seconds: int = DECODE_SECONDS) -> dict[str, Any]:
    """Decode the first ``seconds`` of a file with FFmpeg (``"not_available"`` without FFmpeg): representative
    playback."""
    from sonara.services.quality.decoding import clean_message, ffmpeg_binary

    binary = ffmpeg_binary()
    if binary is None:
        return _result("not_available", "Not checked: FFmpeg isn't installed.")
    command = [binary, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error", "-i", str(path),
               "-t", str(seconds), "-vn", "-f", "null", "-"]  # fmt: skip
    try:
        done = subprocess.run(command, capture_output=True, timeout=DECODE_TIMEOUT_S, check=False)  # noqa: S603
    except subprocess.TimeoutExpired:
        return _result("failed", "Decoding took too long.")
    errors = [
        clean_message(line, path)
        for line in done.stderr.decode("utf-8", "replace").splitlines()
        if line.strip()
    ]
    if done.returncode != 0 or errors:
        return _result("failed", errors[0] if errors else "FFmpeg couldn't decode it.")
    return _result("passed", "Decoded.")
