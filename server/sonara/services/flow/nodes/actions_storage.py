"""Storage actions and checks (Sonara Storage, Phase 31, spec §50.14).

* **Move**, **copy** and **replicate** media to a storage location create migration and replication jobs (the jobs
  service, through the seam in ``services/storage/automation.py``). Moving keeps the old copies as secondary copies
  unless "Delete the old copies" is on (a destructive option: imports turn it off). Track ids, playlists and history
  never change.
* **Cache**, **pin** and **evict** use the local cache of remote media (``services/storage/cache.py``). Files whose
  library is a local folder are already local: they're counted, not cached.
* **Verify** queues integrity checks; **restore** asks for archived copies to be restored.
* **Pause acquisitions** is "Pause acquisition queue" (``action.acquisition.pause_queue``) under the storage group.
* **Generate storage report** writes the JSON and CSV report (estimated costs, usage, health) and can send its link.
* **Find what could save storage** (Phase 43) reads Sonara Quality's storage optimization report: estimated savings per
  kind. It changes nothing; an administrator decides, or a workflow's approval step does.
* **Storage location has space** (``logic.storage.free_space``) branches on one location's free space; condition
  fields can't take a location, so this is a node (the condition field ``system.storage_free_bytes`` is the lowest
  free space among all locations).

Phase 34: move, copy and replicate also take the entire library (``all``) or everything on a storage location
(``source_location``), music videos (``media``), stored streaming variants (replicate) and filters (lossless only,
favorites only, or storage rule conditions as JSON, the same as a routing rule's). The bandwidth and cost actions
are in ``actions_storage_cloud.py``.

Every action needs ``storage.manage`` and runs in system workflows only: it acts on the whole library. Test runs
simulate them (nothing is created, copied or deleted). Location fields are ``storage_location`` pickers, so exporting
a workflow removes their value (this server's ids), like other ids. Events the jobs cause later
(``storage.migration_completed`` …) are listed in ``emits`` for loop warnings; limits, permissions and recursion
protection come from the engine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sonara.models import StorageLocation, Track, User
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Port, Produced, StepError, node
from sonara.services.flow.nodes._common import MAX_ITEMS, ids, quote, service_errors, title
from sonara.services.flow.nodes.actions_acquisition import PauseAcquisitionQueue

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import DryRun
    from sonara.services.flow.runtime import RunContext

STORAGE = "Storage"
GB = 1024**3
# what: option, config key, selection kind (contract §9), entity kind, label for sentences
_KINDS = {
    "track": ("track_id", "tracks", "track", "track"),
    "album": ("album_id", "albums", "album", "album"),
    "artist": ("artist_id", "artists", "artist", "artist"),
    "playlist": ("playlist_id", "playlists", "playlist", "playlist"),
    "library": ("library_root_id", "library_roots", "library", "library folder"),
    # Phase 35: a collection's owned recordings
    "collection": ("collection_id", "collections", "collection", "collection"),
}
# Phase 34: the whole library and everything stored on a location (move, copy and replicate only)
_BULK = {"all": "the entire library", "source_location": "everything on a storage location"}
MEDIA = (Option("track", "Tracks"), Option("album", "An album"), Option("artist", "An artist"),
         Option("playlist", "A playlist"), Option("library", "A library folder"),
         Option("collection", "A collection's recordings"))  # fmt: skip
BULK_MEDIA = (
    *MEDIA,
    Option("all", "The entire library"),
    Option("source_location", "Everything on a storage location"),
)


def _shown(what: str) -> dict[str, Any]:
    return {"field": "what", "equals": what}


WHAT = Field("what", "Media", "select", default="track", options=MEDIA, expressions=False)
SELECTION = (
    WHAT,
    Field("track_id", "Tracks", "track", required=True, default="{{trigger.track.id}}", show_if=_shown("track"),
          help="A track, or a list of track ids from an earlier step."),
    Field("album_id", "Album", "album", required=True, show_if=_shown("album")),
    Field("artist_id", "Artist", "artist", required=True, show_if=_shown("artist")),
    Field("playlist_id", "Playlist", "playlist", required=True, show_if=_shown("playlist")),
    Field("library_root_id", "Library folder", "library_root", required=True, show_if=_shown("library")),
    Field("collection_id", "Collection", "collection", required=True, show_if=_shown("collection"),
          help="Its owned recordings (Sonara Collections); a recording in several collections is copied once."),
)  # fmt: skip
LOCATION = Field("location_id", "Storage location", "storage_location", required=True,
                 help="Removed when the workflow is exported (it's this server's).")  # fmt: skip
FILES = Field("media", "Files", "select", default="audio", expressions=False,
              options=(Option("audio", "Audio files"), Option("video", "Music videos"),
                       Option("both", "Audio files and music videos")),
              help="Music videos of the chosen tracks, albums, artists or playlists (confirmed links); everything "
                   "or a location: every video file.")  # fmt: skip
FILTERS = (
    Field("lossless_only", "Only lossless files", "boolean", default=False, expressions=False),
    Field("favorites_only", "Only favorites", "boolean", default=False, expressions=False,
          help="Tracks someone on this server liked."),
    Field("conditions", "Storage conditions (JSON)", "textarea", expressions=False,
          placeholder='{"field": "last_played_at", "op": "in_last", "value": 2592000}',
          help="Optional, advanced: a condition tree over the storage rule fields (Settings → Storage → Rules), "
               "the same as a routing rule's."),
)  # fmt: skip
BULK_SELECTION = (
    Field("what", "Media", "select", default="track", options=BULK_MEDIA, expressions=False),
    *SELECTION[1:],
    Field("source_location_id", "Stored on", "storage_location", required=True, show_if=_shown("source_location"),
          help="Everything kept on this location. Removed when the workflow is exported."),
)  # fmt: skip
TRACKS = Field("track_id", "Tracks", "track", required=True, default="{{trigger.track.id}}",
               help="A track, or a list of track ids from an earlier step.")  # fmt: skip
JOB = (Produced("job_id", "text", "Job id"), Produced("job_name", "text", "Job name"),
       Produced("state", "text", "Job state"), Produced("kind", "text", "Job kind"))  # fmt: skip


# --- helpers ------------------------------------------------------------------------------------------------------


def _selection(ctx: RunContext, config: dict[str, Any], *, bulk: bool = False) -> dict[str, Any]:
    """The selection JSON (contract §9) of the chosen media, each item checked to exist. ``bulk``: the entire
    library, a location, music videos, variants and filters are allowed (move, copy and replicate)."""
    what = str(config.get("what") or "track")
    if bulk and what == "all":
        selection: dict[str, Any] = {"kind": "all", "ids": []}
    elif bulk and what == "source_location":
        location = _location(ctx, config.get("source_location_id"), enabled=False)
        selection = {"kind": "locations", "ids": [str(location.id)]}
    elif what in _KINDS:
        key, kind, entity, label = _KINDS[what]
        found = ids(config.get(key), limit=MAX_ITEMS, what=f"{label}s")
        if not found:
            raise StepError("config_invalid", f"Choose a {label}.", retry=False)
        for item in found:
            if ctx.entity(entity, item) is None:
                raise StepError("not_found", f"The {label} doesn't exist any more.", retry=False)
        selection = {"kind": kind, "ids": [str(i) for i in found]}
    else:
        raise StepError("config_invalid", "Choose tracks, an album, an artist, a playlist, a library folder or a "
                        "collection.", retry=False)  # fmt: skip
    if not bulk:
        return selection
    media = str(config.get("media") or "audio")
    if media != "audio":
        selection["media"] = ["video"] if media == "video" else ["audio", "video"]
    if config.get("variants"):
        selection["variants"] = True
    filters = _filters(config)
    if filters is not None:
        selection["filters"] = filters
    return selection


def _filters(config: dict[str, Any]) -> dict[str, Any] | None:
    """The filter tree of "only lossless", "only favorites" and the conditions JSON (None: no filter)."""
    import json

    from sonara.services.storage import routing

    parts: list[Any] = []
    if config.get("lossless_only"):
        parts.append({"field": "lossless", "op": "eq", "value": True})
    if config.get("favorites_only"):
        parts.append({"field": "favorite", "op": "eq", "value": True})
    raw = config.get("conditions")
    if isinstance(raw, str) and raw.strip():
        try:
            tree = json.loads(raw)
        except ValueError:
            raise StepError(
                "config_invalid", "The storage conditions aren't valid JSON.", retry=False
            ) from None
        problems = routing.validate_conditions(tree)
        if problems:
            raise StepError("config_invalid", f"Storage conditions: {problems[0]}", retry=False)
        if tree:
            parts.append(tree)
    elif isinstance(raw, dict) and raw:
        parts.append(raw)
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else {"all": parts}


def _check_filters(config: dict[str, Any]) -> list[tuple[str | None, str]]:
    try:
        _filters(config)
    except StepError as exc:
        return [("conditions", exc.message)]
    return []


def _what(ctx: RunContext, config: dict[str, Any]) -> str:
    """The chosen media for dry-run sentences (never fails)."""
    what = str(config.get("what") or "track")
    if what == "all":
        return _BULK["all"]
    if what == "source_location":
        return f"everything on {_location_name(ctx, config.get('source_location_id'))}"
    key, _kind, entity, label = _KINDS.get(what, _KINDS["track"])
    value = config.get(key)
    if isinstance(value, list):
        return f"{len(value)} {label}s"
    if what == "track":
        return quote(title(ctx, value))
    found = ctx.entity(entity, value) if value else None
    name = (found or {}).get("title") or (found or {}).get("name")
    return f"the {label} {quote(name)}" if name else f"the {label}"


def _location(ctx: RunContext, value: Any, *, enabled: bool = True) -> StorageLocation:
    location_id = as_uuid(value)
    if location_id is None:
        raise StepError("config_invalid", "Choose a storage location.", retry=False)
    location = ctx.db.get(StorageLocation, location_id)
    if location is None:
        raise StepError("not_found", "That storage location doesn't exist any more.", retry=False)
    if enabled and not location.enabled:
        raise StepError(
            "location_disabled", f"The storage location “{location.name}” is disabled.", retry=False
        )
    return location


def _location_name(ctx: RunContext, value: Any) -> str:
    location_id = as_uuid(value)
    location = ctx.db.get(StorageLocation, location_id) if location_id else None
    return quote(location.name) if location is not None else "the chosen location"


def _origin() -> dict[str, Any] | None:
    """The running step, for the jobs it creates (recursion protection of the events they emit later)."""
    from sonara.services.flow.context import current_origin

    origin = current_origin.get()
    if origin is None:
        return None
    return {"execution_id": str(origin.execution_id), "workflow_id": str(origin.workflow_id),
            "correlation_id": str(origin.correlation_id), "depth": origin.depth,
            "ancestry": [str(a) for a in origin.ancestry], "test": origin.test}  # fmt: skip


def _tracks(ctx: RunContext, config: dict[str, Any]) -> list[Track]:
    found = ids(config.get("track_id"), limit=MAX_ITEMS, what="tracks")
    if not found:
        raise StepError("config_invalid", "Choose at least one track.", retry=False)
    out = []
    for track_id in found:
        if ctx.entity("track", track_id) is None:
            raise StepError("not_found", "The track doesn't exist any more.", retry=False)
        track = ctx.db.get(Track, track_id)
        if track is not None:
            out.append(track)
    return out


def _split_local(ctx: RunContext, tracks: list[Track]) -> tuple[list[Any], int, int]:
    """(remote primary files, files already local, tracks without a file)."""
    from sonara.services.storage import media

    remote, local, missing = [], 0, 0
    for track in tracks:
        audio = track.primary_audio_file
        if audio is None:
            missing += 1
        elif media.is_remote_root(audio.library_root):
            remote.append(audio)
        else:
            local += 1
    return remote, local, missing


def _tracks_sentence(ctx: RunContext, config: dict[str, Any]) -> str:
    value = config.get("track_id")
    return f"{len(value)} tracks" if isinstance(value, list) else quote(title(ctx, value))


class _StorageAction(NodeType):
    category = "action"
    group = STORAGE
    permission = "storage.manage"
    scopes = ("system",)
    idempotent = True  # the jobs and cache entries are rows written in the step's transaction
    dry_run: DryRun = "simulated"


# --- move, copy, replicate ----------------------------------------------------------------------------------------


@node
class MoveMedia(_StorageAction):
    type = "action.storage.move"
    label = "Move media to a storage location"
    description = "Starts a migration job: copies the files to the location, verifies them, switches playback to " \
                  "the new copies and keeps the old ones as secondary copies (or deletes them, only when “Delete " \
                  "the old copies” is on). Track ids, playlists and history don't change."  # fmt: skip
    icon = "truck"
    fields = (
        *BULK_SELECTION, LOCATION, FILES, *FILTERS,
        Field("delete_source", "Delete the old copies", "boolean", default=False, expressions=False,
              help="After each new copy is verified and plays. Never on read-only locations. Imports turn it off."),
        Field("verify", "Verify by", "select", default="checksum", expressions=False,
              options=(Option("checksum", "SHA-256 checksum"), Option("size", "Size only"))),
    )  # fmt: skip
    produces = JOB
    destructive = True
    confirm_fields = ("delete_source",)
    emits = ("storage.migration_completed",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_filters(config)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        tail = ", then delete the old copies" if config.get("delete_source") else ""
        return f"Move {_what(ctx, config)} to {_location_name(ctx, config.get('location_id'))}{tail}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        selection = _selection(ctx, config, bulk=True)
        destination = _location(ctx, config.get("location_id"))
        with service_errors():
            job = automation.create_migration(ctx.db, selection=selection, destination=destination,
                                              delete_source=bool(config.get("delete_source")),
                                              verify=str(config.get("verify") or "checksum"),
                                              name=f"{ctx.workflow.name}: {ctx.label}"[:200], actor=None,
                                              origin=_origin())  # fmt: skip
        return NodeResult(output={"job_id": job["id"], "job_name": job["name"], "state": job["state"],
                                  "kind": job["kind"]})  # fmt: skip


class _Replicate(_StorageAction):
    role = "secondary"
    emits = ("storage.replication_completed",)
    produces = JOB
    verb = "Copy"

    def _role(self, config: dict[str, Any]) -> str:
        return self.role

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_filters(config)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"{self.verb} {_what(ctx, config)} to {_location_name(ctx, config.get('location_id'))} " \
               f"(role {self._role(config)})"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        selection = _selection(ctx, config, bulk=True)
        destination = _location(ctx, config.get("location_id"))
        with service_errors():
            job = automation.create_replication(ctx.db, selection=selection, destination=destination,
                                                role=self._role(config), name=f"{ctx.workflow.name}: {ctx.label}"[:200],
                                                actor=None, origin=_origin())  # fmt: skip
        return NodeResult(output={"job_id": job["id"], "job_name": job["name"], "state": job["state"],
                                  "kind": job["kind"]})  # fmt: skip


@node
class CopyMedia(_Replicate):
    type = "action.storage.copy"
    label = "Copy media to a storage location"
    description = "Starts a replication job that copies the files to the location as secondary copies, verified. " \
                  "Playback can use them when the original's storage is unavailable; no new tracks appear."  # fmt: skip
    icon = "copy"
    fields = (*BULK_SELECTION, LOCATION, FILES, *FILTERS)


@node
class ReplicateMedia(_Replicate):
    type = "action.storage.replicate"
    label = "Replicate media"
    description = "Starts a replication job that keeps a verified copy on the location: a read replica (used for " \
                  "playback when the original's storage fails), a backup copy (used only when nothing else works) " \
                  "or a secondary copy. Works on tracks, albums, artists, playlists, a library folder, everything on " \
                  "a location or the entire library; files already there (or with the same content there, verified) " \
                  "aren't copied again. Replicas aren't a backup of the database."  # fmt: skip
    icon = "layers"
    verb = "Replicate"
    fields = (
        *BULK_SELECTION, LOCATION,
        Field("role", "Copy kind", "select", default="replica", expressions=False,
              options=(Option("replica", "Read replica"), Option("backup", "Backup only"),
                       Option("secondary", "Secondary copy"))),
        FILES,
        Field("variants", "Streaming variants too", "boolean", default=False, expressions=False,
              help="Also copy the stored streaming-optimized variants of these files (when this server makes them)."),
        *FILTERS,
    )  # fmt: skip

    def _role(self, config: dict[str, Any]) -> str:
        role = str(config.get("role") or "replica")
        return role if role in ("replica", "backup", "secondary") else "replica"


# --- cache --------------------------------------------------------------------------------------------------------


@node
class CacheMedia(_StorageAction):
    type = "action.storage.cache"
    label = "Cache media locally"
    description = "Downloads remote files of the tracks into the local cache, so they play without the remote " \
                  "storage (also during an outage). Tracks in local library folders are already local."  # fmt: skip
    icon = "hard-drive-download"
    fields = (TRACKS, Field("pin", "Pin them", "boolean", default=False, expressions=False,
                            help="Pinned files aren't removed by ordinary cache eviction."))  # fmt: skip
    produces = (Produced("cached", "number", "Already cached"), Produced("queued", "number", "Downloading"),
                Produced("already_local", "number", "Already local"), Produced("not_cached", "number", "Not cached"),
                Produced("without_file", "number", "Without a file"))  # fmt: skip
    emits = ("storage.cache_threshold_reached",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Cache {_tracks_sentence(ctx, config)} locally" + (
            " and pin them" if config.get("pin") else ""
        )

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation, cache

        tracks = _tracks(ctx, config)
        problem = automation.cache_unavailable(ctx.db)
        if problem is not None:
            raise StepError(*problem, retry=False)
        remote, local, missing = _split_local(ctx, tracks)
        counts = {"cached": 0, "queued": 0, "already_local": local, "not_cached": 0, "without_file": missing}
        with service_errors():
            for audio in remote:
                entry = cache.ensure(ctx.db, audio, reason="flow", pin=bool(config.get("pin")), wait=False)
                state = getattr(entry, "state", None)
                counts["cached" if state == "ready" else "queued" if entry is not None else "not_cached"] += 1
        return NodeResult(output=counts)


@node
class PinMedia(_StorageAction):
    type = "action.storage.pin"
    label = "Pin media in the cache"
    description = "Keeps the tracks' remote files in the local cache: ordinary eviction never removes pinned " \
                  "files. Tracks in local library folders are already local."  # fmt: skip
    icon = "pin"
    fields = (TRACKS, Field("unpin", "Unpin instead", "boolean", default=False, expressions=False))
    produces = (
        Produced("changed", "number", "Pinned or unpinned"),
        Produced("already_local", "number", "Already local"),
    )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"{'Unpin' if config.get('unpin') else 'Pin'} {_tracks_sentence(ctx, config)} in the cache"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation, cache

        tracks = _tracks(ctx, config)
        if not config.get("unpin"):  # unpinning works with the cache switched off; pinning doesn't
            problem = automation.cache_unavailable(ctx.db)
            if problem is not None:
                raise StepError(*problem, retry=False)
        remote, local, _missing = _split_local(ctx, tracks)
        user = ctx.owner or (
            ctx.db.get(User, ctx.workflow.created_by_id) if ctx.workflow.created_by_id else None
        )
        if user is None:
            raise StepError("not_found", "The workflow's creator no longer exists, so nobody can be recorded as "
                            "pinning these tracks.", retry=False)  # fmt: skip
        ids_ = [a.id for a in remote]
        with service_errors():
            changed = (cache.unpin if config.get("unpin") else cache.pin)(ctx.db, "audio", ids_, user=user)
        return NodeResult(output={"changed": int(changed), "already_local": local})


@node
class EvictCache(_StorageAction):
    type = "action.storage.evict"
    label = "Evict cached media"
    description = "Removes cached copies the cache settings make eligible (expired, over the size limit) and, with " \
                  "an amount, the least valuable ones until that much space is free. Pinned files stay; the remote " \
                  "originals are never touched."  # fmt: skip
    icon = "eraser"
    fields = (Field("free_gb", "Free at least (GB)", "number", default=0, min=0, max=1_000_000,
                    help="0: only what's eligible anyway."),)  # fmt: skip
    produces = (
        Produced("evicted", "number", "Files removed"),
        Produced("freed_bytes", "bytes", "Space freed"),
    )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        amount = float(config.get("free_gb") or 0)
        return "Evict eligible cached files" + (f" until {amount:g} GB are free" if amount else "")

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation, cache

        problem = automation.cache_unavailable(ctx.db)
        if problem is not None:
            raise StepError(*problem, retry=False)
        with service_errors():
            result = cache.evict(
                ctx.db, needed_bytes=int(float(config.get("free_gb") or 0) * GB), include_pinned=False
            )
        return NodeResult(output={"evicted": result.evicted, "freed_bytes": result.freed_bytes})


# --- verify, restore ----------------------------------------------------------------------------------------------


@node
class VerifyMedia(_StorageAction):
    type = "action.storage.verify"
    label = "Verify media integrity"
    description = "Checks stored copies against their checksums in the background (a whole location: a sample of " \
                  "it). Failures fire “Integrity check failed” and notify administrators."  # fmt: skip
    icon = "shield-check"
    fields = (
        Field("what", "Media", "select", default="track", expressions=False,
              options=(*MEDIA, Option("location", "A storage location"))),
        *SELECTION[1:],
        Field("location_id", "Storage location", "storage_location", required=True, show_if=_shown("location"),
              help="Removed when the workflow is exported (it's this server's)."),
        Field("sample_size", "Files to check (0: all)", "number", default=0, min=0, max=100_000, expressions=False,
              show_if=_shown("location")),
    )  # fmt: skip
    produces = (Produced("queued", "number", "Checks queued"),)
    emits = ("storage.integrity_failed",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        if config.get("what") == "location":
            return f"Verify the files on {_location_name(ctx, config.get('location_id'))}"
        return f"Verify {_what(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        location, selection, sample = None, None, None
        if config.get("what") == "location":
            location = _location(ctx, config.get("location_id"), enabled=False)
            sample = int(float(config.get("sample_size") or 0)) or None
        else:
            selection = _selection(ctx, config)
        with service_errors():
            queued = automation.queue_integrity(ctx.db, selection=selection, location=location, sample=sample,
                                                actor=None)  # fmt: skip
        return NodeResult(output={"queued": queued})


@node
class RestoreMedia(_StorageAction):
    type = "action.storage.restore"
    label = "Restore archived media"
    description = "Asks archive storage (such as Glacier) to make the tracks' archived copies readable again for " \
                  "a number of days. Restores take hours; the track's storage details show their progress when " \
                  "the provider reports it."  # fmt: skip
    icon = "archive-restore"
    fields = (TRACKS, Field("days", "Keep them readable for (days)", "number", default=7, min=1, max=365,
                            expressions=False))  # fmt: skip
    produces = (
        Produced("requested", "number", "Restores requested"),
        Produced("results", "list", "Per track"),
    )
    idempotent = False  # the request goes to the provider

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Restore {_tracks_sentence(ctx, config)} for {int(float(config.get('days') or 7))} days"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        tracks = _tracks(ctx, config)
        days = int(float(config.get("days") or 7))
        results = []
        with service_errors():
            for track in tracks:
                outcome = automation.restore_track(ctx.db, track, days=days, actor=None)
                results.append({"track_id": str(track.id), **outcome})
        requested = sum(int(r.get("requested") or 0) for r in results)
        return NodeResult(output={"requested": requested, "results": results})


# --- acquisitions, reports ----------------------------------------------------------------------------------------


@node
class PauseAcquisitions(PauseAcquisitionQueue):
    """The acquisition queue's pause, offered with the storage actions (for example when a location fills up)."""

    type = "action.storage.pause_acquisitions"
    group = STORAGE
    label = "Pause acquisitions"
    description = "Stops starting downloads until the queue is resumed (the same as “Pause acquisition queue”), " \
                  "for example when a storage location is full. Resume with “Resume acquisition queue”."  # fmt: skip


@node
class StorageReport(_StorageAction):
    type = "action.storage.report"
    label = "Generate storage report"
    description = "Writes a storage report (JSON and CSV): locations, usage and estimated costs, health, cache and " \
                  "jobs. Later steps can use the estimated and projected cost of this billing period and the " \
                  "share of the allowance. Costs are Sonara's estimates, not the provider's bill."  # fmt: skip
    icon = "file-bar-chart"
    fields = (
        Field("days", "Days of usage", "number", default=30, min=1, max=366, expressions=False),
        Field("notify", "Send it", "select", default="none", expressions=False,
              options=(Option("none", "Don't notify"), Option("admins", "Notify administrators"))),
    )  # fmt: skip
    produces = (Produced("report_id", "text", "Report id"), Produced("url", "text", "Download address (JSON)"),
                Produced("csv_url", "text", "Download address (CSV)"), Produced("sent", "number", "People notified"),
                Produced("cost", "number", "Estimated cost so far"), Produced("projected", "number", "Projected cost"),
                Produced("currency", "text", "Currency"), Produced("budget", "number", "Monthly allowance"),
                Produced("projected_percent", "number", "Projected share of the allowance (%)"),
                Produced("over_budget", "boolean", "Projected cost is over the allowance"),
                Produced("left_out", "number", "Locations without a cost in these numbers"))  # fmt: skip
    idempotent = False  # it writes files

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        days = int(float(config.get("days") or 30))
        tail = " and notify administrators" if config.get("notify") == "admins" else ""
        return f"Write a storage report of the last {days} days (JSON and CSV){tail}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import notifications
        from sonara.services.storage import costs

        with service_errors():
            report = costs.create_report(ctx.db, actor=None, days=int(float(config.get("days") or 30)))
        sent = 0
        if config.get("notify") == "admins":
            sent = notifications.notify_permission(
                ctx.db, "storage.manage", "flow", "Storage report ready",
                f"“{ctx.workflow.name}” made a storage report with estimated costs.",
                data={"kind": "flow", "workflow_id": str(ctx.workflow.id), "execution_id": str(ctx.execution.id),
                      "url": report["url"]}, group_key=f"flow-storage-report:{ctx.workflow.id}")  # fmt: skip
        return NodeResult(output={"report_id": report["id"], "url": report["url"], "csv_url": report["csv_url"],
                                  "sent": sent, **report["costs"]})  # fmt: skip


@node
class StorageSuggestions(_StorageAction):
    type = "action.storage.suggestions"
    label = "Find what could save storage"
    description = "Looks for outdated streaming variants, duplicates, extra cloud copies and files nobody plays, with " \
                  "estimated savings (the same as Quality → Storage optimization). Changes nothing."  # fmt: skip
    icon = "lightbulb"
    fields = ()
    produces = (Produced("count", "number", "Suggestions"), Produced("savings_bytes", "bytes", "Estimated savings"),
                Produced("summary", "text", "Suggestions as text"), Produced("items", "list", "Suggestions"),
                Produced("url", "text", "Page"))  # fmt: skip
    idempotent = True
    dry_run = "safe"  # it only looks

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Look for what could save storage"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import optimize

        with service_errors():
            found = optimize.report(ctx.db, None)
        items = [{k: i.get(k) for k in ("kind", "label", "count", "bytes", "savings_bytes")}
                 for i in found["items"] if i["available"] and i["action"] and i["count"]]  # fmt: skip
        savings = sum(int(i["savings_bytes"] or 0) for i in items)
        return NodeResult(output={"count": len(items), "savings_bytes": savings, "items": items,
                                  "summary": "\n".join(_suggestion(i) for i in items),
                                  "url": "/quality/storage"})  # fmt: skip


def _suggestion(item: dict[str, Any]) -> str:
    from sonara.services.storage.jobs.common import size_text

    count, saves = int(item["count"]), item["savings_bytes"]
    # what the bytes are, where they aren't the size of the files
    of = {"nearly_full": " free", "busy_locations": " downloaded lately"}.get(item["kind"], "")
    size = f"would free about {size_text(saves)}" if saves else f"{size_text(item['bytes'])}{of}"
    return f"{item['label']}: {count:,} ({size})"


# --- a check ------------------------------------------------------------------------------------------------------


@node
class LocationHasSpace(NodeType):
    type = "logic.storage.free_space"
    category = "logic"
    group = STORAGE
    label = "Storage location has space"
    description = "Continues on “Yes” when the location has at least this much free space (what its quota leaves; " \
                  "for local folders also their disk), on “No” otherwise, and on “Unknown” when the location " \
                  "can't tell (a remote location without a quota)."  # fmt: skip
    icon = "gauge"
    outputs = (Port("yes", "Yes"), Port("no", "No"), Port("unknown", "Unknown"))
    fields = (LOCATION, Field("min_free_gb", "At least (GB)", "number", required=True, default=10, min=0,
                              max=1_000_000))  # fmt: skip
    produces = (Produced("free_bytes", "bytes", "Free space"), Produced("has_space", "boolean", "Has space"),
                Produced("location.name", "text", "Location"))  # fmt: skip
    permission = "storage.manage"
    idempotent = True
    dry_run = "safe"  # read-only: test runs really check

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        location = _location(ctx, config.get("location_id"), enabled=False)
        free = automation.free_bytes(ctx.db, location)
        wanted = float(config.get("min_free_gb") or 0) * GB
        port = "unknown" if free is None else "yes" if free >= wanted else "no"
        return NodeResult(port=port, output={"free_bytes": free, "has_space": None if free is None else free >= wanted,
                                             "location": {"id": str(location.id), "name": location.name}})  # fmt: skip
