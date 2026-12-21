"""The recycle bin's entity types kept as rowgraph snapshots (owner: recycle builder, decisions §12): playlists,
playlist folders, collections, collection and quality profiles, Flow workflows, tags, genres, followed artists,
source subscriptions, Blends, Insights' dashboards and reports, and the Visualizer's presets and collections. Recordings, albums, artists and audio files are soft-deleted instead (``recycle.py``).

Each :class:`EntitySpec` says what the snapshot holds (the root table and the tables left out), whose entry it is
(the owner; null for things everyone shares), what the detail shows about its original relationships, how the owning
service deletes it (for :func:`recycle.trash`), and what a restore does around the rows (a genre's ignored spellings
go first, a quality profile's status is re-assessed after, a workflow comes back disabled…).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound
from sonara.models import (
    Blend,
    Collection,
    CollectionProfile,
    FlowWorkflow,
    FollowedArtist,
    Genre,
    InsightsDashboard,
    InsightsReport,
    Playlist,
    PlaylistFolder,
    QualityProfile,
    SourceSubscription,
    Tag,
    User,
    VaultRecycleBin,
    VisualizerCollection,
    VisualizerPreset,
)
from sonara.services.vault import rowgraph

Hook = Callable[[Session, VaultRecycleBin, Any, User | None], None]


def _name(row: Any) -> str:
    return str(getattr(row, "name", "") or "")


def _owner(row: Any) -> uuid.UUID | None:
    value = getattr(row, "owner_id", None)
    return value if isinstance(value, uuid.UUID) else None


def _need(user: User, *codes: str) -> None:
    if not any(user.has_permission(code) for code in codes):
        raise Forbidden("You do not have permission to do that.", details={"missing": [codes[0]]})


@dataclass(frozen=True)
class EntitySpec:
    """How one entity type goes to the recycle bin and comes back."""

    entity_type: str
    model: Any
    noun: str
    skip_tables: tuple[str, ...] = ()
    counted: tuple[str, ...] | None = None  # tables whose row counts an entry shows (None: all of them)
    copyable: bool = (
        False  # a restore may make a copy (new ids) when the original id or a unique key is taken
    )
    shared: bool = False  # library-wide (tags, genres): restored with vault.restore, like recordings
    owner: Callable[[Any], uuid.UUID | None] = _owner
    label: Callable[[Any], str] = _name
    relationships: Callable[[Session, Any], dict[str, Any]] | None = None
    before_restore: Callable[[Session, VaultRecycleBin, rowgraph.Snapshot], None] | None = None
    after_restore: Hook | None = None
    delete: Callable[[Session, User, uuid.UUID], None] | None = (
        None  # the owning service's delete, permission checked
    )

    @property
    def table(self) -> str:
        return str(self.model.__tablename__)

    def name_limit(self) -> int | None:
        column = self.model.__table__.c.get("name")
        return getattr(column.type, "length", None) if column is not None else None


# --- playlists and folders ----------------------------------------------------------------------------------------


def _playlist_relationships(db: Session, row: Playlist) -> dict[str, Any]:
    return {"kind": row.kind, "entries": int(row.entry_count or 0), "folder_id": str(row.folder_id) if row.folder_id
            else None}  # fmt: skip


def _playlist_after(db: Session, entry: VaultRecycleBin, row: Playlist, actor: User | None) -> None:
    from sonara.services.blend import kept
    from sonara.services.discovery.smart import mark_dirty

    if row.kind == "blend":  # Phase 42: no Blend keeps it anymore
        kept.let_go(db, [row.id])
    mark_dirty(db, owner_id=row.owner_id)


def _playlist_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services import playlists

    _need(actor, "playlists.create", "library.stream")
    playlists.delete_playlist(db, playlists.get_editable(db, entity_id, actor), actor=actor)


def _folder_relationships(db: Session, row: PlaylistFolder) -> dict[str, Any]:
    playlists = db.scalar(select(func.count()).select_from(Playlist).where(Playlist.folder_id == row.id)) or 0
    folders = db.scalar(select(func.count()).select_from(PlaylistFolder)
                        .where(PlaylistFolder.parent_id == row.id)) or 0  # fmt: skip
    return {"playlists": int(playlists), "subfolders": int(folders)}


def _folder_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services import playlists

    playlists.delete_folder(db, actor, entity_id)


# --- collections and profiles -------------------------------------------------------------------------------------


def _collection_owner(row: Collection) -> uuid.UUID | None:
    return row.owner_id if row.scope != "system" else None


def _collection_relationships(db: Session, row: Collection) -> dict[str, Any]:
    from sonara.models import CollectionRequirement

    count = db.scalar(select(func.count()).select_from(CollectionRequirement)
                      .where(CollectionRequirement.collection_id == row.id)) or 0  # fmt: skip
    return {"kind": row.kind, "scope": row.scope, "state": row.state, "requirements": int(count)}


def _collection_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.collections import access, service

    _need(actor, "collections.use", "collections.manage")
    collection, _ = access.get_collection(db, actor, entity_id, "manage")
    service.delete(db, actor, collection)


def _collection_before(db: Session, entry: VaultRecycleBin, snapshot: rowgraph.Snapshot) -> None:
    from sonara.services.blend import vault as blend_vault

    blend_vault.before_collection_restore(
        db, snapshot
    )  # Phase 42: people who left a Blend don't see it again


def _collection_after(db: Session, entry: VaultRecycleBin, row: Collection, actor: User | None) -> None:
    from sonara.services.blend import vault as blend_vault

    blend_vault.after_collection_restore(db, row.id, copy=str(row.id) != entry.entity_id)


def _collection_profile_after(
    db: Session, entry: VaultRecycleBin, row: CollectionProfile, actor: User | None
) -> None:
    from sonara.services.collections import monitoring, profiles
    from sonara.services.collections.base import settings

    cfg = settings(db)
    if cfg.enabled and cfg.monitoring_enabled:
        for person in profiles._affected(db, row.id):
            monitoring.reresolve(db, person, profile_id=row.id)


def _collection_profile_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.collections import profiles

    _need(actor, "collections.use", "collections.manage")
    profiles.delete(db, actor, entity_id)


def _quality_profile_after(
    db: Session, entry: VaultRecycleBin, row: QualityProfile, actor: User | None
) -> None:
    from sonara.services.quality import status

    status.mark_all_dirty(db, profile_id=row.id)
    status.schedule(db, actor)


def _quality_profile_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.quality import profiles

    _need(actor, "quality.use", "quality.manage")
    profiles.delete(db, actor, profiles.get(db, actor, entity_id))


# --- Flow workflows -----------------------------------------------------------------------------------------------


def _workflow_owner(row: FlowWorkflow) -> uuid.UUID | None:
    return row.owner_id if row.scope != "system" else None


def _workflow_relationships(db: Session, row: FlowWorkflow) -> dict[str, Any]:
    return {"scope": row.scope, "enabled": bool(row.enabled)}


def _workflow_before(db: Session, entry: VaultRecycleBin, snapshot: rowgraph.Snapshot) -> None:
    """A webhook URL that went with the workflow stays revoked (VG37): the restored trigger shows as not configured
    until someone makes a new URL."""
    for row in snapshot.rows("flow_triggers"):  # the rows themselves (the list is a copy)
        if row.get("webhook_token_hash") is not None:
            row["webhook_token_hash"], row["webhook_token_created_at"] = None, None


def _workflow_after(db: Session, entry: VaultRecycleBin, row: FlowWorkflow, actor: User | None) -> None:
    from sonara.services.flow import intake

    row.enabled = False  # a restored workflow waits for someone to turn it on again (decisions §12)
    db.flush()
    intake.invalidate()


def _workflow_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.flow import service

    _need(actor, "flow.use", "flow.manage")
    workflow, _ = service.get_workflow(db, actor, entity_id, "admin")
    service.delete(db, actor, workflow)


# --- tags and genres ----------------------------------------------------------------------------------------------


def _tag_after(db: Session, entry: VaultRecycleBin, row: Tag, actor: User | None) -> None:
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db)


def _tag_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.discovery import tags

    _need(actor, "metadata.edit")
    tags.delete_tag(db, tags.get_tag(db, entity_id), actor=actor)


def _genre_relationships(db: Session, row: Genre) -> dict[str, Any]:
    from sonara.models import TrackGenre

    tracks = db.scalar(select(func.count()).select_from(TrackGenre).where(TrackGenre.genre_id == row.id)) or 0
    return {"tracks": int(tracks), "parent_id": str(row.parent_id) if row.parent_id else None}


def _genre_before(db: Session, entry: VaultRecycleBin, snapshot: rowgraph.Snapshot) -> None:
    """Deleting a genre added the spellings files are tagged with to the ignored list (an alias without a genre);
    they'd stop its aliases from coming back, so they go first (VG17)."""
    from sonara.models import GenreAlias
    from sonara.services.metadata.genres import genre_key

    keys = {str(r.get("alias")) for r in snapshot.rows("genre_aliases") if r.get("alias")}
    keys.update(genre_key(str(r["name"])) for r in snapshot.rows("genres") if r.get("name"))
    if keys:
        for alias in db.scalars(select(GenreAlias).where(GenreAlias.alias.in_(sorted(keys)),
                                                         GenreAlias.genre_id.is_(None))):  # fmt: skip
            db.delete(alias)
        db.flush()


def _genre_after(db: Session, entry: VaultRecycleBin, row: Genre, actor: User | None) -> None:
    from sonara.models import TrackGenre
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.metadata.genres import classify_tracks

    track_ids = list(db.scalars(select(TrackGenre.track_id).where(TrackGenre.genre_id == row.id)))
    if track_ids:
        classify_tracks(db, track_ids)  # users' locked choices came back with the snapshot and stay
    mark_dirty(db)


def _genre_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.metadata import genres

    _need(actor, "metadata.edit")
    genres.delete_genre(db, genres.get_genre(db, entity_id), actor=actor)


# --- followed artists and subscriptions ---------------------------------------------------------------------------


def _follow_owner(row: FollowedArtist) -> uuid.UUID | None:
    return row.user_id


def _follow_relationships(db: Session, row: FollowedArtist) -> dict[str, Any]:
    return {"artist_id": str(row.artist_id) if row.artist_id else None,
            "collection_id": str(row.collection_id) if row.collection_id else None,
            "profile_id": str(row.profile_id) if row.profile_id else None}  # fmt: skip


def _follow_after(db: Session, entry: VaultRecycleBin, row: FollowedArtist, actor: User | None) -> None:
    """The row went because it was neither followed nor monitored any more: restoring it brings the follow back
    (monitoring stays off; turn it on again in Watch)."""
    from sonara.core.timeutil import utcnow

    if not row.followed and row.monitoring == "disabled":
        row.followed, row.followed_at = True, row.followed_at or utcnow()
        db.flush()


def _follow_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.watch import monitors

    monitors.remove(db, actor, entity_id)


def _subscription_relationships(db: Session, row: SourceSubscription) -> dict[str, Any]:
    return {"playlist_id": str(row.playlist_id) if row.playlist_id else None, "mode": row.mode}


def _subscription_after(
    db: Session, entry: VaultRecycleBin, row: SourceSubscription, actor: User | None
) -> None:
    from sonara.services import subscriptions

    subscriptions.schedule_task(db, row)


def _subscription_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services import subscriptions

    _need(actor, "imports.create")
    subscriptions.delete_subscription(
        db, subscriptions.get(db, actor, entity_id), keep_playlist=True, actor=actor
    )


# --- Blends (Phase 42) --------------------------------------------------------------------------------------------


def _blend_owner(row: Blend) -> uuid.UUID | None:
    from sqlalchemy.orm import object_session

    from sonara.services.blend import vault as blend_vault

    db = object_session(row)
    return blend_vault.owner_id(db, row.id) if db is not None else None


def _blend_relationships(db: Session, row: Blend) -> dict[str, Any]:
    from sonara.services.blend import vault as blend_vault

    return blend_vault.relationships(db, row)


def _blend_before(db: Session, entry: VaultRecycleBin, snapshot: rowgraph.Snapshot) -> None:
    from sonara.services.blend import vault as blend_vault

    blend_vault.before_bin_restore(db, entry, snapshot)


def _blend_after(db: Session, entry: VaultRecycleBin, row: Blend, actor: User | None) -> None:
    from sonara.services.blend import vault as blend_vault

    blend_vault.after_bin_restore(db, entry, row, actor)


def _blend_delete(db: Session, actor: User, entity_id: uuid.UUID) -> None:
    from sonara.services.blend import access, service

    blend, _ = access.get_blend(db, actor, entity_id, "delete", lock=True)
    service.delete(db, blend, actor=actor)


# --- Insights' dashboards and reports (Phase 43) ------------------------------------------------------------------


def _insights_owner(row: InsightsDashboard | InsightsReport) -> uuid.UUID | None:
    return row.user_id


def _insights_relationships(db: Session, row: InsightsDashboard | InsightsReport) -> dict[str, Any]:
    from sonara.services.insights import vault as insights_vault

    return insights_vault.relationships(db, row)


def _insights_before(db: Session, entry: VaultRecycleBin, snapshot: rowgraph.Snapshot) -> None:
    from sonara.services.insights import vault as insights_vault

    insights_vault.before_bin_restore(db, entry, snapshot)


def _insights_after(db: Session, entry: VaultRecycleBin, row: Any, actor: User | None) -> None:
    from sonara.services.insights import vault as insights_vault

    insights_vault.after_bin_restore(db, entry, row, actor)


def _insights_delete(db: Session, actor: User, entity_id: uuid.UUID, *, report: bool) -> None:
    from sonara.services.insights import dashboards, reports
    from sonara.services.insights.query.context import Context

    _need(actor, "insights.use")
    (reports if report else dashboards).delete(Context(db, actor), entity_id)


# --- the Visualizer's presets and collections (Phase 44) ----------------------------------------------------------


def _visualizer_owner(row: VisualizerPreset | VisualizerCollection) -> uuid.UUID | None:
    return row.user_id


def _visualizer_relationships(db: Session, row: VisualizerPreset | VisualizerCollection) -> dict[str, Any]:
    from sonara.services.visualizer import vault as visualizer_vault

    return visualizer_vault.relationships(db, row)


def _visualizer_before(db: Session, entry: VaultRecycleBin, snapshot: rowgraph.Snapshot) -> None:
    from sonara.services.visualizer import vault as visualizer_vault

    visualizer_vault.before_bin_restore(db, entry, snapshot)


def _visualizer_after(db: Session, entry: VaultRecycleBin, row: Any, actor: User | None) -> None:
    from sonara.services.visualizer import vault as visualizer_vault

    visualizer_vault.after_bin_restore(db, entry, row, actor)


def _visualizer_delete(db: Session, actor: User, entity_id: uuid.UUID, *, preset: bool) -> None:
    from sonara.services.visualizer import collections, presets, refs

    _need(actor, "visualizer.use")
    if preset:
        presets.delete(db, actor, refs.to_row(entity_id))
    else:
        collections.delete(db, actor, entity_id)


# As ``services/blend/vault.SKIP`` and ``COUNTED`` (a unit test compares them; importing Blend here would go in circles).
_BLEND_SKIP = ("blend_jobs", "blend_invitations", "blend_guests")
_BLEND_COUNTED = (
    "blends",
    "blend_members",
    "blend_snapshots",
    "blend_entries",
    "blend_curated",
    "blend_collections",
)


ENTITIES: dict[str, EntitySpec] = {
    spec.entity_type: spec
    for spec in (
        EntitySpec("playlist", Playlist, "playlist", copyable=True, relationships=_playlist_relationships,
                   after_restore=_playlist_after, delete=_playlist_delete),
        EntitySpec("playlist_folder", PlaylistFolder, "playlist folder", copyable=True,
                   relationships=_folder_relationships, delete=_folder_delete),
        EntitySpec("collection", Collection, "collection", skip_tables=("collection_jobs",), copyable=True,
                   owner=_collection_owner, relationships=_collection_relationships,
                   before_restore=_collection_before, after_restore=_collection_after, delete=_collection_delete),
        EntitySpec("collection_profile", CollectionProfile, "collection profile", copyable=True,
                   after_restore=_collection_profile_after, delete=_collection_profile_delete),
        EntitySpec("quality_profile", QualityProfile, "quality profile", copyable=True,
                   after_restore=_quality_profile_after, delete=_quality_profile_delete),
        EntitySpec("flow_workflow", FlowWorkflow, "workflow", skip_tables=("flow_executions",), copyable=True,
                   owner=_workflow_owner, relationships=_workflow_relationships, before_restore=_workflow_before,
                   after_restore=_workflow_after, delete=_workflow_delete),
        EntitySpec("tag", Tag, "tag", shared=True, owner=lambda row: None, after_restore=_tag_after,
                   delete=_tag_delete),
        EntitySpec("genre", Genre, "genre", shared=True, owner=lambda row: None, relationships=_genre_relationships,
                   before_restore=_genre_before, after_restore=_genre_after, delete=_genre_delete),
        EntitySpec("followed_artist", FollowedArtist, "followed artist", owner=_follow_owner,
                   relationships=_follow_relationships, after_restore=_follow_after, delete=_follow_delete),
        EntitySpec("source_subscription", SourceSubscription, "subscription",
                   relationships=_subscription_relationships, after_restore=_subscription_after,
                   delete=_subscription_delete),
        EntitySpec("blend", Blend, "Blend", skip_tables=_BLEND_SKIP, counted=_BLEND_COUNTED, owner=_blend_owner,
                   relationships=_blend_relationships, before_restore=_blend_before, after_restore=_blend_after,
                   delete=_blend_delete),
        EntitySpec("insights_dashboard", InsightsDashboard, "dashboard", copyable=True, owner=_insights_owner,
                   relationships=_insights_relationships, before_restore=_insights_before,
                   after_restore=_insights_after,
                   delete=lambda db, actor, i: _insights_delete(db, actor, i, report=False)),
        EntitySpec("insights_report", InsightsReport, "report", copyable=True, owner=_insights_owner,
                   relationships=_insights_relationships, before_restore=_insights_before,
                   after_restore=_insights_after,
                   delete=lambda db, actor, i: _insights_delete(db, actor, i, report=True)),
        EntitySpec("visualizer_preset", VisualizerPreset, "preset", copyable=True, owner=_visualizer_owner,
                   relationships=_visualizer_relationships, before_restore=_visualizer_before,
                   after_restore=_visualizer_after,
                   delete=lambda db, actor, i: _visualizer_delete(db, actor, i, preset=True)),
        EntitySpec("visualizer_collection", VisualizerCollection, "collection of presets", copyable=True,
                   owner=_visualizer_owner, relationships=_visualizer_relationships,
                   before_restore=_visualizer_before, after_restore=_visualizer_after,
                   delete=lambda db, actor, i: _visualizer_delete(db, actor, i, preset=False)),
    )
}  # fmt: skip


def spec(entity_type: str) -> EntitySpec:
    try:
        return ENTITIES[entity_type]
    except KeyError:
        raise NotFound(f"Unknown recycle bin entity type {entity_type!r}.") from None


__all__ = ["ENTITIES", "EntitySpec", "spec"]
