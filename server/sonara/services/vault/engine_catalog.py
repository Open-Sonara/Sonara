"""A recovery point's **catalog index** and **configuration snapshot** (decisions §4), written by snapshot readers
inside the database dump's ``REPEATABLE READ`` transaction, so they describe the same instant as the dump.

* Catalog (``<work>/catalog.jsonl``, then ``points/<id>.catalog.jsonl.gz``): one JSON object per line with ``k`` =
  ``artist``, ``album`` (``artist_id``), ``track`` (``album_id``, ``artist_ids``, duration, ISRC, MusicBrainz id,
  ``explicit``, the primary audio file's ``library_root_id``, SHA-256, size and codec, ``deleted_at``), ``playlist``
  (``owner_id``, name, kind, ``folder_id``, entries as ``[track id | null, title, artist]``), ``playlist_folder``,
  ``user`` (id, username, kind, active — never an email or a password hash), ``collection``, ``flow_workflow``,
  ``blend`` (name, type and status, not who is in it), ``insights_dashboard``, ``insights_report`` (name, whose, when it
  was made), ``visualizer_preset``, ``visualizer_collection`` (name and whose), ``quality_profile``, ``collection_profile`` (each with ``owner_id``), ``settings`` (scrubbed values), and a final
  ``counts`` line. Ids keep their column names so a restore's Explorer can apply restrictions without the database.
  Streamed (``yield_per``), bounded memory.
* Configuration (``<work>/config.json``, a ``config`` object): settings groups scrubbed with the migration bundle's
  rules (secret-looking keys, credential URLs and absolute paths dropped; ``service_keys`` without ``secrets``),
  collection and quality profiles, storage providers, locations and routing rules without credentials, module
  configurations without their secrets, Flow workflows as portable files (``flow/portable.py``, secrets stripped),
  installed themes, Vault policies and destinations (no keys). Readable without the database.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara import __version__

logger = logging.getLogger("sonara.vault.engine")

CATALOG = "catalog.jsonl"
CONFIG = "config.json"
CONFIG_FORMAT = "sonara-vault-config"
_YIELD = 2000
_FERNET = "gAAAAA"  # Fernet tokens: never copied even under an innocent key

__all__ = ["CATALOG", "CONFIG", "catalog_reader", "config_reader", "scrub"]


def _default(value: Any) -> Any:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes | memoryview):
        return bytes(value).hex()
    return str(value)


def scrub(value: dict[str, Any] | list[Any]) -> Any:
    """The migration bundle's scrub (secret-looking keys, credential URLs and absolute paths dropped), plus Fernet
    tokens dropped wherever they are. Takes a dict or a list."""
    from sonara.services.migrate.sonara_data import scrub as bundle_scrub

    def fernet(item: Any) -> Any:
        if isinstance(item, dict):
            return {
                k: fernet(v) for k, v in item.items() if not (isinstance(v, str) and v.startswith(_FERNET))
            }
        if isinstance(item, list):
            return [fernet(v) for v in item if not (isinstance(v, str) and v.startswith(_FERNET))]
        return item

    return fernet(bundle_scrub(json.loads(json.dumps(value, default=_default))))


def _settings_groups(db: Session) -> dict[str, Any]:
    from sonara.models import SystemSetting
    from sonara.services.settings import GROUPS, ServiceKeyStore, _from_row

    rows = {
        row.key: row
        for row in db.query(SystemSetting).filter(SystemSetting.key.in_([*GROUPS, "service_keys"]))
    }
    groups: dict[str, Any] = {}
    for name, model in GROUPS.items():
        try:
            value = _from_row(model, rows.get(name)).model_dump(mode="json")
        except Exception:  # a stored group this version can't read: left out, not guessed
            logger.warning("settings group %s left out of the configuration snapshot", name)
            continue
        groups[name] = scrub(value)
    keys = _from_row(ServiceKeyStore, rows.get("service_keys"))
    groups["service_keys"] = {"values": scrub(dict(keys.values))}  # never the encrypted secrets
    return groups


# --- catalog ------------------------------------------------------------------------------------------------------


def catalog_reader() -> Any:
    def read(db: Session, work: Path) -> dict[str, Any]:
        return write_catalog(db, work / CATALOG)

    return read


_QUERIES: tuple[tuple[str, str], ...] = (
    ("artist", "SELECT id, name, sort_name, musicbrainz_id AS mbid FROM artists ORDER BY id"),
    ("album", "SELECT id, title, album_artist_id AS artist_id, release_year AS year, album_type AS type, "
              "musicbrainz_release_id AS mbid, total_tracks FROM albums ORDER BY id"),
    ("track", "SELECT t.id, t.title, t.album_id, t.disc_number AS disc, t.track_number AS number, "
              "t.duration_ms, t.isrc, t.musicbrainz_recording_id AS mbid, t.explicit, t.deleted_at, "
              "(SELECT array_agg(ta.artist_id::text ORDER BY ta.position) FROM track_artists ta "
              "WHERE ta.track_id = t.id) AS artist_ids, af.library_root_id, "
              "encode(af.content_hash, 'hex') AS audio_sha256, af.size_bytes AS audio_size, af.codec AS audio_codec "
              "FROM tracks t "
              "LEFT JOIN audio_files af ON af.id = t.primary_audio_file_id ORDER BY t.id"),
    ("playlist_folder", "SELECT id, owner_id, parent_id, name, position FROM playlist_folders "
                        "ORDER BY id"),
    ("playlist", "SELECT p.id, p.owner_id, p.name, p.kind, p.folder_id, p.visibility, "
                 "p.entry_count AS entry_count, (SELECT json_agg(json_build_array(e.track_id, e.title_snapshot, "
                 "e.artist_snapshot) ORDER BY e.position) FROM playlist_entries e WHERE e.playlist_id = p.id) "
                 "AS entries FROM playlists p ORDER BY p.id"),
    ("user", "SELECT id, username, kind, is_active FROM users ORDER BY id"),
    ("collection", "SELECT id, owner_id, name, scope, kind FROM collections ORDER BY id"),
    ("flow_workflow", "SELECT id, owner_id, name, scope, enabled, current_version AS version "
                      "FROM flow_workflows ORDER BY id"),
    ("quality_profile", "SELECT id, owner_id, name, scope FROM quality_profiles ORDER BY id"),
    ("blend", "SELECT b.id, m.user_id AS owner_id, b.name, b.type AS kind, b.status FROM blends b LEFT JOIN "
              "blend_members m ON m.blend_id = b.id AND m.role = 'owner' AND m.status = 'active' ORDER BY b.id"),
    ("insights_dashboard", "SELECT id, user_id AS owner_id, name, created_at FROM insights_dashboards ORDER BY id"),
    ("insights_report", "SELECT id, user_id AS owner_id, name, scope, enabled, created_at FROM insights_reports "
                        "ORDER BY id"),
    ("visualizer_preset", "SELECT id, user_id AS owner_id, name, category AS kind, created_at FROM visualizer_presets "
                          "ORDER BY id"),
    ("visualizer_collection", "SELECT id, user_id AS owner_id, name, created_at FROM visualizer_collections ORDER BY id"),
    ("collection_profile", "SELECT id, owner_id, name, scope FROM collection_profiles ORDER BY id"),
)  # fmt: skip


def write_catalog(db: Session, target: Path) -> dict[str, Any]:
    """Write the catalog index (one line per entity). Tables this schema doesn't have are skipped."""
    counts: dict[str, int] = {}
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as out:
        for kind, query in _QUERIES:
            counts[kind] = 0
            savepoint = db.begin_nested()
            try:
                result = db.execute(text(query), execution_options={"yield_per": _YIELD})
                for row in result.mappings():
                    line = {"k": kind, **{k: v for k, v in row.items() if v is not None}}
                    out.write(json.dumps(line, separators=(",", ":"), default=_default) + "\n")
                    counts[kind] += 1
                savepoint.commit()
            except Exception:  # an older schema without this table or column
                savepoint.rollback()
                logger.warning("catalog part %s left out", kind, exc_info=True)
                counts.pop(kind, None)
        for name, values in _settings_groups(db).items():
            out.write(json.dumps({"k": "settings", "group": name, "values": values}, separators=(",", ":"),
                                 default=_default) + "\n")  # fmt: skip
        out.write(json.dumps({"k": "counts", **counts}, separators=(",", ":")) + "\n")
    return {"counts": counts, "lines": sum(counts.values())}


# --- configuration --------------------------------------------------------------------------------------------------


def config_reader() -> Any:
    def read(db: Session, work: Path) -> dict[str, Any]:
        return write_config(db, work / CONFIG)

    return read


def _rows(db: Session, query: str) -> list[dict[str, Any]]:
    savepoint = db.begin_nested()
    try:
        rows = [dict(row) for row in db.execute(text(query)).mappings()]
        savepoint.commit()
        return rows
    except Exception:
        savepoint.rollback()
        logger.warning("configuration part left out", exc_info=True)
        return []


def _workflows(db: Session) -> list[dict[str, Any]]:
    from sonara.models import FlowWorkflow, FlowWorkflowVersion
    from sonara.services.flow import portable

    found: list[dict[str, Any]] = []
    savepoint = db.begin_nested()
    try:
        for workflow in db.query(FlowWorkflow).order_by(FlowWorkflow.id):
            graph: dict[str, Any] | None = None
            if workflow.current_version:
                graph = (
                    db.query(FlowWorkflowVersion.graph)
                    .filter(
                        FlowWorkflowVersion.workflow_id == workflow.id,
                        FlowWorkflowVersion.number == workflow.current_version,
                    )
                    .scalar()
                )
            graph = graph or workflow.draft or {}
            try:
                exported: dict[str, Any] | None = portable.export(db, workflow, graph)
            except Exception:
                logger.warning(
                    "workflow %s left out of the configuration snapshot", workflow.id, exc_info=True
                )
                exported = None
            found.append({"id": workflow.id, "owner": workflow.owner_id, "name": workflow.name,
                          "scope": workflow.scope, "enabled": workflow.enabled,
                          "version": workflow.current_version, "file": exported})  # fmt: skip
        savepoint.commit()
    except Exception:
        savepoint.rollback()
        logger.warning("workflows left out of the configuration snapshot", exc_info=True)
    return found


def write_config(db: Session, target: Path) -> dict[str, Any]:
    """Write the configuration snapshot JSON. Every part goes through :func:`scrub`."""
    document: dict[str, Any] = {
        "format": CONFIG_FORMAT, "version": 1, "sonara_version": __version__,
        "settings": _settings_groups(db),
        "collection_profiles": _rows(db, "SELECT id, owner_id, scope, name, description, settings, official_key, "
                                         "origin FROM collection_profiles ORDER BY id"),
        "quality_profiles": _rows(db, "SELECT id, owner_id, scope, name, description, settings, version, "
                                      "official_key, origin FROM quality_profiles ORDER BY id"),
        "storage": {
            "providers": _rows(db, "SELECT id, name, kind, flavor, module_id, builtin, region, addressing_style, "
                                   "connect_timeout_s, read_timeout_s, max_attempts, options, pricing "
                                   "FROM storage_providers ORDER BY id"),
            "locations": _rows(db, "SELECT id, provider_id, name, purpose, bucket, prefix, mode, enabled, "
                                   "quota_bytes, priority, tier, media_types, storage_class, streaming_mode, "
                                   "max_concurrency, requests_per_second, cache_policy, route_local, route_remote, "
                                   "options, pricing, thresholds, playback_allowed FROM storage_locations "
                                   "ORDER BY id"),
            "routing_rules": _rows(db, "SELECT id, name, enabled, priority, action, content_type, conditions, "
                                       "location_id, role, schedule, options FROM storage_routing_rules ORDER BY id"),
        },
        "modules": _rows(db, "SELECT m.id, m.name, m.version, m.status, m.official, m.runtime, "
                             "c.values AS configuration FROM modules m LEFT JOIN module_configurations c "
                             "ON c.module_id = m.id ORDER BY m.id"),
        "themes": _rows(db, "SELECT id, name, version, author, official, source, enabled, modes, radius, font "
                            "FROM themes ORDER BY id"),
        "flow_workflows": _workflows(db),
        "vault": {
            "policies": _rows(db, "SELECT id, name, description, profile_key, origin, enabled, backup_type, "
                                  "categories, library_root_ids, destination_ids, schedule, full_every, "
                                  "encryption_required, compression, retention, verification, restore_test, limits, "
                                  "priority, failure, notify, rpo_minutes, rto_minutes FROM vault_policies "
                                  "ORDER BY id"),
            "destinations": _rows(db, "SELECT id, name, kind, storage_location_id, enabled, repository_id, "
                                      "encryption, role_declared, failure_domain, immutable_days, quota_bytes "
                                      "FROM vault_destinations ORDER BY id"),
        },
    }  # fmt: skip
    cleaned = scrub(document)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(cleaned, indent=1, sort_keys=True, default=_default).encode("utf-8")
    target.write_bytes(data)
    return {"size": len(data), "settings_groups": len(document["settings"]),
            "workflows": len(document["flow_workflows"])}  # fmt: skip
