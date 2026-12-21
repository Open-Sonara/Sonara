"""The condition field catalogue: fields conditions can test (``track.genre``, ``listening.play_count`` …).

Each field has a value type (which decides its operators), a group for the editor, the entity it reads
(``subject``: track, library … or none for system values), the kind of item its values name when the editor should
offer a picker (``entity``: ``track.playlist_ids`` holds playlist ids, so ``entity="playlist"``), optional fixed
choices (``options``) and a loader. Adding a field is one function::

    @field("track.bpm", "BPM", group="Audio characteristics", type="number", subject="track")
    def _bpm(ctx: EvalContext) -> Any:
        track = ctx.entity("track")
        return track.get("bpm") if track else None

Loaders return plain JSON values (dates as ISO text, durations in seconds, sizes in bytes, lists of text) or
``None`` when there's nothing to compare ("does not exist"). They see the run's :class:`EvalContext`:
``ctx.entity(kind)`` (the trigger's entity, or the item ``logic.filter`` is testing), ``ctx.owner`` (whose
listening counts, ``None`` for system workflows), ``ctx.db``, ``ctx.now`` and ``ctx.local_now()``.

Track fields read the ``track`` entity (``entities.py``), so a condition and ``{{trigger.track.<key>}}`` always
agree. Listening fields are the workflow owner's; for system workflows they're server totals (rating: the
average, favorite: liked by anyone). ``system.*`` fields are also expression values (``{{system.free_bytes}}``).

Values Sonara doesn't store aren't offered: there is no field for a "dislike" count (Sonara's dislike is
"don't recommend this track", which only exists as an event: ``trigger.track.disliked``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from sonara.services.flow.context import EvalContext, system_value
from sonara.services.flow.entities import AUDIO_QUALITIES, MISSING_FIELDS, as_uuid

ValueType = Literal["text", "number", "boolean", "date", "duration", "bytes", "list", "enum"]
VALUE_TYPES: tuple[ValueType, ...] = (
    "text",
    "number",
    "boolean",
    "date",
    "duration",
    "bytes",
    "list",
    "enum",
)

_PRESENCE = ("exists", "not_exists")
_EMPTINESS = ("empty", "not_empty")
_ORDER = ("gt", "lt", "gte", "lte", "between")
OPERATORS: dict[str, tuple[str, ...]] = {
    "text": (
        "eq",
        "ne",
        "contains",
        "not_contains",
        "starts_with",
        "ends_with",
        "matches",
        *_ORDER,
        *_EMPTINESS,
        *_PRESENCE,
    ),
    "number": ("eq", "ne", *_ORDER, *_PRESENCE),
    "duration": ("eq", "ne", *_ORDER, *_PRESENCE),
    "bytes": ("eq", "ne", *_ORDER, *_PRESENCE),
    "boolean": ("eq", "ne", *_PRESENCE),
    "date": ("eq", "ne", *_ORDER, "in_last", "not_in_last", *_PRESENCE),
    "list": ("contains", "not_contains", "matches", *_EMPTINESS, *_PRESENCE),
    "enum": ("eq", "ne", *_PRESENCE),
}
ALL_OPERATORS = ("eq", "ne", "contains", "not_contains", "starts_with", "ends_with", "gt", "lt", "gte", "lte",
                 "between", "exists", "not_exists", "empty", "not_empty", "matches", "in_last", "not_in_last")  # fmt: skip

FieldLoader = Callable[[EvalContext], Any]


@dataclass(frozen=True, slots=True)
class FieldSpec:
    id: str
    label: str
    group: str
    type: ValueType
    loader: FieldLoader
    entity: str | None = None  # the kind of item the values name (the editor offers a picker)
    options: tuple[tuple[str, str], ...] | None = None  # (value, label): enums, and lists of known values
    subject: str | None = None  # the entity the field reads (track, library …); None for system values

    @property
    def operators(self) -> tuple[str, ...]:
        return OPERATORS[self.type]

    def out(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "label": self.label, "group": self.group, "type": self.type,
                                "operators": list(self.operators), "entity": self.entity, "subject": self.subject}  # fmt: skip
        if self.options is not None:
            data["options"] = [{"value": v, "label": label} for v, label in self.options]
        return data


FIELDS: dict[str, FieldSpec] = {}


def field(
    field_id: str,
    label: str,
    *,
    group: str,
    type: ValueType,
    entity: str | None = None,
    options: tuple[tuple[str, str], ...] | None = None,
    subject: str | None = None,
) -> Callable[[FieldLoader], FieldLoader]:
    """Register a catalogue field (see the module docstring)."""
    if type not in OPERATORS:
        raise ValueError(f"unknown field type {type}")

    def decorator(loader: FieldLoader) -> FieldLoader:
        FIELDS[field_id] = FieldSpec(field_id, label, group, type, loader, entity, options, subject)
        return loader

    return decorator


def catalogue() -> list[dict[str, Any]]:
    return [spec.out() for spec in sorted(FIELDS.values(), key=lambda s: (s.group, s.label))]


METADATA, AUDIO, LIBRARY, LISTENING, SYSTEM = ("Music metadata", "Audio characteristics", "Library information",
                                               "Listening behavior", "System information")  # fmt: skip


def _track_value(ctx: EvalContext, key: str) -> Any:
    track = ctx.entity("track")
    return track.get(key) if track else None


def _track_field(field_id: str, label: str, group: str, type: ValueType, key: str, *,
                 entity: str | None = None, options: tuple[tuple[str, str], ...] | None = None) -> None:  # fmt: skip
    """A field that reads one key of the trigger's track (or the item a filter tests)."""
    field(field_id, label, group=group, type=type, entity=entity, options=options, subject="track")(
        lambda ctx: _track_value(ctx, key)
    )


# --- music metadata ------------------------------------------------------------------------------------------

for _id, _label, _type, _key in (
    ("track.title", "Title", "text", "title"),
    ("track.artist", "Artist", "text", "artist"),
    ("track.album", "Album", "text", "album"),
    ("track.genre", "Genre", "list", "genres"),
    ("track.genre_family", "Genre or parent genre", "list", "genre_family"),
    ("track.subgenre", "Subgenre", "list", "subgenres"),
    ("track.mood", "Mood", "list", "moods"),
    ("track.activity", "Activity", "list", "activities"),
    ("track.language", "Language", "list", "languages"),
    ("track.release_year", "Release year", "number", "release_year"),
    ("track.explicit", "Explicit content", "boolean", "explicit"),
    ("track.tags", "Custom tags", "list", "tags"),
):
    _track_field(_id, _label, METADATA, _type, _key)  # type: ignore[arg-type]
_track_field(
    "track.version_types", "Recording version", METADATA, "list", "version_types", entity="version_type"
)


# --- audio characteristics -----------------------------------------------------------------------------------

for _id, _label, _type, _key in (
    ("track.bpm", "BPM", "number", "bpm"),
    ("track.energy", "Energy (0 to 1)", "number", "energy"),
    ("track.danceability", "Danceability (0 to 1)", "number", "danceability"),
    ("track.loudness", "Loudness (LUFS)", "number", "loudness"),
    ("track.key", "Musical key", "text", "key"),
    ("track.duration", "Duration", "duration", "duration"),
    ("track.codec", "Codec", "text", "codec"),
    ("track.bitrate", "Bitrate (kbps)", "number", "bitrate"),
    ("track.sample_rate", "Sample rate (Hz)", "number", "sample_rate"),
    ("track.bit_depth", "Bit depth", "number", "bit_depth"),
    ("track.file_size", "File size", "bytes", "file_size"),
    ("track.fingerprint_confidence", "Fingerprint confidence (%)", "number", "fingerprint_confidence"),
    ("track.metadata_confidence", "Metadata confidence (%)", "number", "metadata_confidence"),
):
    _track_field(_id, _label, AUDIO, _type, _key)  # type: ignore[arg-type]
_track_field("track.audio_quality", "Audio quality", AUDIO, "enum", "audio_quality", options=AUDIO_QUALITIES)


# --- library information -------------------------------------------------------------------------------------

for _id, _label, _key in (
    ("track.exists_locally", "Recording exists locally", "exists_locally"),
    ("track.is_version", "Is an alternative version", "is_version"),
    ("track.original_exists", "Original recording exists", "original_exists"),
    ("track.has_music_video", "Music video exists", "has_music_video"),
    ("track.has_duplicates", "Duplicate exists", "has_duplicates"),
    ("track.album_complete", "Album is complete", "album_complete"),
):
    _track_field(_id, _label, LIBRARY, "boolean", _key)
_track_field(
    "track.related_available", "Related recording is available", LIBRARY, "boolean", "related_available"
)
_track_field("track.composition_versions", "Versions of its song", LIBRARY, "number", "composition_versions")
_track_field("track.relationship_confidence", "Relationship confidence (%)", LIBRARY, "number",
             "relationship_confidence")  # fmt: skip
_track_field(
    "track.playlist_ids", "Track belongs to playlist", LIBRARY, "list", "playlist_ids", entity="playlist"
)
_track_field(
    "track.library_root_id",
    "Track belongs to library",
    LIBRARY,
    "text",
    "library_root_id",
    entity="library_root",
)
_track_field(
    "track.missing_metadata",
    "Track has missing metadata",
    LIBRARY,
    "list",
    "missing_metadata",
    options=MISSING_FIELDS,
)


# --- listening behavior (the owner's; server totals for system workflows) ------------------------------------

for _id, _label, _type, _key in (
    ("listening.play_count", "Play count", "number", "play_count"),
    ("listening.skip_count", "Skip count", "number", "skip_count"),
    ("listening.last_played", "Last played", "date", "last_played"),
    ("listening.favorite", "Favorite", "boolean", "favorite"),
    ("listening.rating", "Rating (1-5)", "number", "rating"),
    ("listening.listened_time", "Listening duration", "duration", "listened_time"),
    ("listening.top_artist", "Frequently played artist", "boolean", "top_artist"),
):
    _track_field(_id, _label, LISTENING, _type, _key)  # type: ignore[arg-type]

# Sonara Insights (Phase 43): what became of the owner's plays, as Insights counts them (system workflows: not known)
_track_field("listening.skip_rate", "Skip rate (%)", LISTENING, "number", "skip_rate")
_track_field("listening.completion_rate", "Completion rate (%)", LISTENING, "number", "completion_rate")
_track_field("listening.first_played", "First played", LISTENING, "date", "first_played")
_track_field("track.label", "Record label", METADATA, "text", "label")


# --- system information ---------------------------------------------------------------------------------------


def _system(ctx: EvalContext, name: str) -> Any:
    """A ``system.*`` value through the run's lazy ``system`` root (computed once per step)."""
    root = ctx.roots.get("system")
    if root is not None and hasattr(root, "get"):
        return root.get(name)
    loader = _SYSTEM.get(name)
    return loader(ctx) if loader is not None else None


_SYSTEM: dict[str, Callable[[EvalContext], Any]] = {}


def _system_value(name: str) -> Callable[[Callable[[EvalContext], Any]], Callable[[EvalContext], Any]]:
    def decorator(loader: Callable[[EvalContext], Any]) -> Callable[[EvalContext], Any]:
        _SYSTEM[name] = loader
        return system_value(name)(loader)

    return decorator


@_system_value("free_bytes")
def _free_bytes(ctx: EvalContext) -> Any:
    """The least free space among Sonara's storage locations (data, downloads and every music folder base)."""
    from sonara.services.health import storage_usage

    free = [u.free_bytes for u in storage_usage() if u.free_bytes is not None]
    return min(free) if free else None


@_system_value("data_free_bytes")
def _data_free_bytes(ctx: EvalContext) -> Any:
    from sonara.services.health import storage_usage

    return next((u.free_bytes for u in storage_usage() if u.label == "Data"), None)


@_system_value("download_queue")
def _download_queue(ctx: EvalContext) -> Any:
    """Downloads waiting or running (queued, waiting for approval, resolving, downloading, verifying, importing)."""
    if ctx.db is None:
        return None
    from sqlalchemy import func, select

    from sonara.models import DownloadJob
    from sonara.services.acquisition import RUNNING_STATES

    states = ("queued", "awaiting_approval", *RUNNING_STATES)
    return int(
        ctx.db.scalar(select(func.count()).select_from(DownloadJob).where(DownloadJob.state.in_(states))) or 0
    )


@_system_value("workers_online")
def _workers_online(ctx: EvalContext) -> Any:
    """Background workers whose heartbeat is recent (they write one every 20 seconds; it expires after 90)."""
    from sonara.core.redis import get_redis
    from sonara.services.health import WORKER_HEARTBEAT_PREFIX

    try:
        return sum(1 for _ in get_redis().scan_iter(match=WORKER_HEARTBEAT_PREFIX + "*", count=100))
    except Exception:
        return 0


@_system_value("available_providers")
def _available_providers(ctx: EvalContext) -> Any:
    """Music services that are set up, switched on and whose last request didn't fail."""
    if ctx.db is None:
        return None
    from sonara.services import providers

    return providers.usable(ctx.db)


@_system_value("time_of_day")
def _time_of_day_value(ctx: EvalContext) -> Any:
    return ctx.local_now().strftime("%H:%M")


DAYS = (("mon", "Monday"), ("tue", "Tuesday"), ("wed", "Wednesday"), ("thu", "Thursday"), ("fri", "Friday"),
        ("sat", "Saturday"), ("sun", "Sunday"))  # fmt: skip


@_system_value("day_of_week")
def _day_of_week_value(ctx: EvalContext) -> Any:
    return DAYS[ctx.local_now().weekday()][0]


def _provider_options() -> tuple[tuple[str, str], ...]:
    from sonara.providers.catalog.registry import PROVIDERS

    return tuple((p.id, p.name) for p in PROVIDERS)


def _permission_options() -> tuple[tuple[str, str], ...]:
    from sonara.services.permissions import PERMISSIONS

    return tuple((code, code) for code in PERMISSIONS)


def _system_loader(name: str) -> FieldLoader:
    return lambda ctx: _system(ctx, name)


for _id, _label, _type, _name, _options in (
    ("system.free_bytes", "Available disk space (lowest)", "bytes", "free_bytes", None),
    ("system.data_free_bytes", "Available disk space: data folder", "bytes", "data_free_bytes", None),
    ("system.download_queue", "Download queue size", "number", "download_queue", None),
    ("system.workers_online", "Workers online", "number", "workers_online", None),
    ("system.available_providers", "Available providers", "list", "available_providers", _provider_options()),
    ("system.time_of_day", "Time of day", "text", "time_of_day", None),
    ("system.day_of_week", "Day of week", "enum", "day_of_week", DAYS),
):
    field(_id, _label, group=SYSTEM, type=_type, options=_options)(_system_loader(_name))  # type: ignore[arg-type]


@field("system.worker_available", "Worker available", group=SYSTEM, type="boolean")
def _worker_available(ctx: EvalContext) -> Any:
    online = _system(ctx, "workers_online")
    return None if online is None else online > 0


@field("library.free_bytes", "Available disk space: this library folder", group=SYSTEM, type="bytes",
       subject="library")  # fmt: skip
def _library_free_bytes(ctx: EvalContext) -> Any:
    """Free space where the trigger's library folder lives (or the trigger's track's folder)."""
    library = ctx.entity("library")
    if library is None or "free_bytes" not in library:
        root_id = as_uuid(_track_value(ctx, "library_root_id"))
        library = ctx.entities.get("library", root_id) if ctx.entities is not None and root_id else None
    return library.get("free_bytes") if library else None


# --- storage (Phase 31) -----------------------------------------------------------------------------------------
# "Not played within a period" is listening.last_played with not_in_last. Fields can't take parameters, so the free
# space of one chosen location is the logic node "Storage location has space" (logic.storage.free_space); the field
# here is the lowest free space among enabled locations.

STORAGE = "Storage"
_track_field("track.storage_locations", "Stored on location", STORAGE, "list", "storage_locations",
             entity="storage_location")  # fmt: skip
_track_field("track.cached", "Cached locally", STORAGE, "boolean", "cached")
_track_field(
    "track.has_verified_replica", "Has a verified copy elsewhere", STORAGE, "boolean", "has_verified_replica"
)


@_system_value("storage_free_bytes")
def _storage_free_bytes(ctx: EvalContext) -> Any:
    """The least free space among enabled storage locations that know theirs (a quota's room, or a local folder's
    disk); ``None`` when none does."""
    if ctx.db is None:
        return None
    from sonara.services.storage import automation

    return automation.lowest_free_bytes(ctx.db)


field("system.storage_free_bytes", "Free space: storage locations (lowest)", group=STORAGE, type="bytes")(
    _system_loader("storage_free_bytes")
)


# --- bandwidth and cost protection (Phase 34) -------------------------------------------------------------------
# The allowances, budgets and active streams come from the enforcement and metering services
# (``services/storage/quota.py``, ``metering.py``, ``streams.py``); on a server without them these fields are
# empty (``None``: "does not exist"). Connection and client cache are known only in runs started by playback
# events (they're in those events' payloads); in other runs they're empty too.

_track_field(
    "track.has_cloud_replica", "Has a copy on cloud storage", STORAGE, "boolean", "has_cloud_replica"
)
_track_field("track.has_optimized_variant", "Has a streaming-optimized variant", STORAGE, "boolean",
             "has_optimized_variant")  # fmt: skip


@_system_value("remaining_bandwidth_bytes")
def _remaining_bandwidth(ctx: EvalContext) -> Any:
    """What's left of the installation's monthly transfer allowance (None: no allowance, or no enforcement)."""
    if ctx.db is None:
        return None
    from sonara.services.storage import automation

    return automation.remaining_bytes(ctx.db)


@_system_value("remaining_budget")
def _remaining_budget(ctx: EvalContext) -> Any:
    """What's left of the installation's estimated cost allowance this billing period (an estimate)."""
    if ctx.db is None:
        return None
    from sonara.services.storage import automation

    return automation.remaining_budget(ctx.db)


@_system_value("remote_streams")
def _remote_streams(ctx: EvalContext) -> Any:
    """Streams from outside the home network now (the active streams registry)."""
    from sonara.services.storage import background

    return background.remote_streams_active()


for _id, _label, _type, _name in (
    (
        "system.remaining_bandwidth_bytes",
        "Remaining bandwidth this month",
        "bytes",
        "remaining_bandwidth_bytes",
    ),
    ("system.remaining_budget", "Remaining estimated budget", "number", "remaining_budget"),
    ("system.remote_streams", "Active remote streams", "number", "remote_streams"),
):
    field(_id, _label, group=STORAGE, type=_type)(_system_loader(_name))  # type: ignore[arg-type]


@field(
    "user.within_allowance", "User within transfer allowance", group=STORAGE, type="boolean", subject="user"
)
def _within_allowance(ctx: EvalContext) -> Any:
    """Whether the person the run is about (the owner, or the event's person in system workflows) has transfer
    allowance left. No allowance set counts as within it."""
    if ctx.db is None:
        return None
    person = ctx.owner.id if ctx.owner is not None else as_uuid((ctx.entity("user") or {}).get("id"))
    if person is None:
        return None
    from sonara.services.storage import automation

    return automation.within_allowance(ctx.db, person)


def _trigger_value(ctx: EvalContext, key: str) -> Any:
    trigger = ctx.roots.get("trigger")
    return trigger.get(key) if trigger is not None and hasattr(trigger, "get") else None


@field("playback.connection", "Connection", group=STORAGE, type="enum",
       options=(("local", "Local (home network)"), ("remote", "Remote")))  # fmt: skip
def _connection(ctx: EvalContext) -> Any:
    """Where the client that's playing is: on the home network or outside it (runs started by playback events)."""
    value = _trigger_value(ctx, "network")
    return value if value in ("local", "remote") else None


@field("playback.client_cached", "Client has cached media", group=STORAGE, type="boolean")
def _client_cached(ctx: EvalContext) -> Any:
    """Whether the client played its own cached copy (runs started by playback events, when the client says)."""
    value = _trigger_value(ctx, "client_cached")
    return value if isinstance(value, bool) else None


@field("user.permissions", "User permissions", group=SYSTEM, type="list", options=_permission_options(),
       subject="user")  # fmt: skip
def _permissions(ctx: EvalContext) -> Any:
    """The owner's permissions; for system workflows, those of the person the event is about (if any)."""
    if ctx.owner is not None:
        return sorted(ctx.owner.permission_codes)
    person = ctx.entity("user")
    return person.get("permissions") if person else None


# --- Sonara Collections (Phase 35) --------------------------------------------------------------------------------
# Fields over the ``collection``, ``requirement`` and ``missing_recording`` entities (``services/collections/flow.py``),
# plus monitored artists and releases. Counts are the stored statistics: workflows never recount a collection.

COLLECTIONS = "Collections"


def _kind_options() -> tuple[tuple[str, str], ...]:
    from sonara.services.collections.flow import KIND_LABELS

    return tuple(KIND_LABELS.items())


def _labelled(values: tuple[str, ...], labels: dict[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple((v, labels.get(v, v.replace("_", " ").capitalize())) for v in values)


def _collection_options() -> dict[str, tuple[tuple[str, str], ...]]:
    from sonara.models.collections import (
        ACQUISITION_MODES,
        COLLECTION_SCOPES,
        COLLECTION_STATES,
        MISSING_STATUSES,
        MONITORING_MODES,
        REQUIREMENT_STATES,
        SATISFACTIONS,
    )

    return {
        "kind": _kind_options(),
        "scope": _labelled(COLLECTION_SCOPES, {"personal": "Private", "system": "For everyone"}),
        "state": _labelled(COLLECTION_STATES, {}),
        "monitoring": _labelled(MONITORING_MODES, MONITORING_LABELS),
        "acquisition_mode": _labelled(ACQUISITION_MODES, ACQUISITION_LABELS),
        "requirement_state": _labelled(REQUIREMENT_STATES, {}),
        "satisfaction": _labelled(SATISFACTIONS, {"owned_quality_fail": "Owned, below the quality wanted",
                                                  "unverified": "Owned, not verified yet"}),
        "missing_status": _labelled(MISSING_STATUSES, {"temporarily_unavailable": "Temporarily unavailable",
                                                       "candidate_found": "Candidate found",
                                                       "awaiting_approval": "Awaiting approval"}),
    }  # fmt: skip


MONITORING_LABELS = {"disabled": "Off", "manual": "Manual", "selected": "Selected releases", "studio": "Studio albums",
                     "existing": "Existing discography", "future": "Future releases", "full": "Full discography",
                     "completionist": "Completionist", "custom": "Custom"}  # fmt: skip
ACQUISITION_LABELS = {"disabled": "Off", "suggest": "Suggest only", "ask": "Request approval", "wishlist": "Wishlist",
                      "auto": "Automatic"}  # fmt: skip
_OPTIONS = _collection_options()
_QUALITY_STATES = (("preferred", "Preferred quality"), ("acceptable", "Acceptable quality"),
                   ("temporary", "Temporary fallback"), ("below_quality", "Below the quality wanted"),
                   ("not_assessable", "Quality unknown"), ("not_applicable", "Not applicable (no quality profile)"))  # fmt: skip


def _entity_value(kind: str, key: str) -> FieldLoader:
    def load(ctx: EvalContext) -> Any:
        found = ctx.entity(kind)
        return found.get(key) if found else None

    return load


for _id, _label, _type, _key, _opts, _entity in (
    ("collection.name", "Collection name", "text", "name", None, None),
    ("collection.kind", "Collection kind", "enum", "kind", _OPTIONS["kind"], None),
    ("collection.scope", "Collection visibility", "enum", "scope", _OPTIONS["scope"], None),
    ("collection.state", "Collection state", "enum", "state", _OPTIONS["state"], None),
    ("collection.completion", "Collection completeness (%)", "number", "completion", None, None),
    ("collection.complete", "Collection is complete", "boolean", "complete", None, None),
    ("collection.monitored", "Collection is monitored", "boolean", "monitored", None, None),
    ("collection.monitoring", "Collection monitoring mode", "enum", "monitoring", _OPTIONS["monitoring"], None),
    ("collection.acquisition_mode", "Collection acquisition mode", "enum", "acquisition_mode",
     _OPTIONS["acquisition_mode"], None),
    ("collection.eligible", "Recordings the collection needs", "number", "eligible", None, None),
    ("collection.missing", "Missing recordings in the collection", "number", "missing", None, None),
    ("collection.unverified", "Recordings to verify in the collection", "number", "unverified", None, None),
    ("collection.replication", "Collection replication (%)", "number", "replication", None, None),
    ("collection.profile_id", "Collection profile", "text", "profile_id", None, "collection_profile"),
    ("collection.preferred_edition_available", "Preferred edition is available", "boolean",
     "preferred_edition_available", None, None),
    ("collection.acquisition_allowed", "Collection limits permit acquisition", "boolean", "acquisition_allowed", None,
     None),
    ("collection.acquisition_room", "Acquisitions the collection limits allow now", "number", "acquisition_room",
     None, None),
):  # fmt: skip
    field(_id, _label, group=COLLECTIONS, type=_type, options=_opts, entity=_entity, subject="collection")(  # type: ignore[arg-type]
        _entity_value("collection", _key)
    )

for _id, _label, _type, _key, _opts, _entity in (
    ("requirement.missing", "Recording is missing", "boolean", "missing", None, None),
    ("requirement.state", "Requirement state", "enum", "state", _OPTIONS["requirement_state"], None),
    ("requirement.satisfaction", "Requirement satisfied by", "enum", "satisfaction", _OPTIONS["satisfaction"], None),
    ("requirement.match_confidence", "Match confidence (%)", "number", "match_confidence", None, None),
    ("requirement.quality_ok", "Recording has the collection's preferred quality", "boolean", "quality_ok", None,
     None),
    ("requirement.quality_state", "Recording's quality in the collection", "enum", "quality_state",
     _QUALITY_STATES, None),
    ("requirement.allowed_versions", "Recording versions the requirement allows", "list", "allowed_versions", None,
     "version_type"),
):  # fmt: skip
    field(_id, _label, group=COLLECTIONS, type=_type, options=_opts, entity=_entity, subject="requirement")(  # type: ignore[arg-type]
        _entity_value("requirement", _key)
    )

field("missing_recording.status", "Missing recording status", group=COLLECTIONS, type="enum",
      options=_OPTIONS["missing_status"], subject="missing_recording")(_entity_value("missing_recording", "status"))  # fmt: skip
field("missing_recording.required_version", "Missing recording's version", group=COLLECTIONS, type="text",
      entity="version_type", subject="missing_recording")(_entity_value("missing_recording", "required_version"))  # fmt: skip
field("artist.monitored", "Artist is monitored", group=COLLECTIONS, type="boolean", subject="artist")(
    _entity_value("artist", "monitored")
)
field("album.monitored", "Release is monitored", group=COLLECTIONS, type="boolean", subject="album")(
    _entity_value("album", "monitored")
)
field("album.complete", "Album is complete", group=LIBRARY, type="boolean", subject="album")(
    _entity_value("album", "complete")
)
_track_field("track.collection_ids", "Track belongs to collection", COLLECTIONS, "list", "collection_ids",
             entity="collection")  # fmt: skip


@_system_value("replication_allowed")
def _replication_allowed(ctx: EvalContext) -> Any:
    """Whether background replication may run now: no budget allowance reached, no pause, inside its transfer
    window (Sonara Storage's budgets and background transfer manager)."""
    if ctx.db is None:
        return None
    from sonara.services.storage import background, budgets

    return budgets.background_reason(ctx.db, purpose="replication") is None and \
        background.blocked_reason(ctx.db, "replication") is None  # fmt: skip


field("system.replication_allowed", "Replication can run now (budget, pauses, window)", group=STORAGE,
      type="boolean")(_system_loader("replication_allowed"))  # fmt: skip


# --- Sonara Quality (Phase 36) ----------------------------------------------------------------------------------
# What the owning parts stored (``services/quality/flow.py``): QP's assessment of the recording's best present asset
# under its effective profile, QA's integrity and authenticity, QU's flags. Empty ("does not exist") while Quality
# never assessed the recording, and on servers without the part behind a value.

QUALITY = "Quality"
_COMPLIANCE = (("preferred", "Preferred quality"), ("acceptable", "Acceptable quality"),
               ("temporary", "Temporary fallback"), ("below_minimum", "Below the minimum"),
               ("not_assessable", "Not assessable"), ("unavailable", "Unavailable"),
               ("no_profile", "No quality profile"))  # fmt: skip
_TIER_KINDS = (("preferred", "Preferred"), ("acceptable", "Acceptable"), ("temporary", "Temporary"),
               ("emergency", "Emergency"), ("rejected", "Rejected"))  # fmt: skip
_INTEGRITY = (("unknown", "Not verified"), ("ok", "Verified"), ("warnings", "Verified with warnings"),
              ("failed", "Damaged"), ("unavailable", "Couldn't be read (storage unavailable)"))  # fmt: skip
_AUTHENTICITY = (("no_indicators", "No suspicious indicators"), ("possible_lossy_origin", "Possible lossy origin"),
                 ("likely_lossy_origin", "Likely lossy origin (suspected transcode)"),
                 ("confirmed_by_source", "Confirmed by reliable source evidence"),
                 ("not_assessable", "Not assessable"))  # fmt: skip
_MONITORING = (("off", "Off"), ("manual", "Manual"), ("auto", "Automatic"))

for _id, _label, _type, _key, _opts, _entity in (
    ("track.quality_tier", "Quality tier", "text", "quality_tier", None, None),
    ("track.quality_tier_kind", "Quality tier kind", "enum", "quality_tier_kind", _TIER_KINDS, None),
    ("track.quality_compliance", "Quality profile compliance", "enum", "quality_compliance", _COMPLIANCE, None),
    ("track.temporary_fallback", "Is a temporary quality fallback", "boolean", "temporary_fallback", None, None),
    ("track.fallback_accepted", "Fallback accepted permanently", "boolean", "fallback_accepted", None, None),
    ("track.quality_upgrade_available", "Quality upgrade available", "boolean", "quality_upgrade_available", None,
     None),
    ("track.quality_monitoring", "Quality monitoring", "enum", "quality_monitoring", _MONITORING, None),
    ("track.quality_watched", "On the upgrade watchlist", "boolean", "quality_watched", None, None),
    ("track.quality_profile_id", "Quality profile", "text", "quality_profile_id", None, "quality_profile"),
    ("track.integrity_status", "Integrity", "enum", "integrity_status", _INTEGRITY, None),
    ("track.authenticity", "Lossless authenticity", "enum", "authenticity", _AUTHENTICITY, None),
    ("track.verified_lossless", "Verified lossless", "boolean", "verified_lossless", None, None),
    ("track.effective_bit_depth", "Effective bit depth (measured)", "number", "effective_bit_depth", None, None),
    ("track.has_verified_backup", "Has a verified backup of a replaced asset", "boolean", "has_verified_backup",
     None, None),
):  # fmt: skip
    _track_field(_id, _label, QUALITY, _type, _key, entity=_entity, options=_opts)  # type: ignore[arg-type]


@_system_value("quality_searches_left")
def _quality_searches_left(ctx: EvalContext) -> Any:
    """Provider searches Sonara Quality's own budget still allows today (None while monitoring isn't built, and for
    owners without ``quality.use``, as for the track's quality fields)."""
    from sonara.services.quality import flow as quality_flow

    if ctx.db is None or not quality_flow.visible_to(ctx.db, ctx.owner, None):
        return None
    return quality_flow.searches_left(ctx.db)


@_system_value("backup_room_bytes")
def _backup_room(ctx: EvalContext) -> Any:
    """Room left under the backup quota of replaced assets (None: no separate quota, or an owner without
    ``quality.use``)."""
    from sonara.services.quality import flow as quality_flow

    if ctx.db is None or not quality_flow.visible_to(ctx.db, ctx.owner, None):
        return None
    return quality_flow.backup_room_bytes(ctx.db)


field("system.quality_searches_left", "Quality searches left today", group=QUALITY, type="number")(
    _system_loader("quality_searches_left")
)
field("system.backup_room_bytes", "Room left for audio backups", group=QUALITY, type="bytes")(
    _system_loader("backup_room_bytes")
)
for _id, _label, _type, _key in (
    ("quality_candidate.eligible", "Candidate is an improvement", "boolean", "eligible"),
    ("quality_candidate.requires_approval", "Candidate needs approval", "boolean", "requires_approval"),
    ("quality_candidate.source", "Candidate source", "text", "source"),
    ("quality_candidate.lossless", "Candidate claims lossless", "boolean", "lossless"),
):
    field(_id, _label, group=QUALITY, type=_type, subject="quality_candidate")(  # type: ignore[arg-type]
        _entity_value("quality_candidate", _key)
    )


# --- Sonara Watch (Phase 37) ----------------------------------------------------------------------------------------
# Fields over the ``release`` (a release group of the shared catalog) and ``monitoring_target`` entities, following
# and the trigger's discovery confidence. Dates keep their precision: ``release.days_until`` exists only for a day.

WATCH = "Watch"
# Values the shared catalog's vocabularies reserve but nothing sets yet (no lifecycle step makes a release
# unavailable or archived, no catalog date is a window, and no person's date override exists to be official): left
# out of the choices so no condition is built on a value that never occurs. The API still accepts them.
NEVER_SET = {"lifecycle": ("unavailable", "archived"), "precision": ("window",), "confidence": ("official",)}


def _watch_options() -> dict[str, tuple[tuple[str, str], ...]]:
    from sonara.models.watch import DATE_CONFIDENCES, DATE_PRECISIONS, LIFECYCLES, TARGET_KINDS
    from sonara.services.collections.definitions import RELEASE_WORDS

    def offered(name: str, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(v for v in values if v not in NEVER_SET[name])

    return {
        "type": _labelled(RELEASE_WORDS, {"ep": "EP", "dj_mix": "DJ mix", "spokenword": "Spoken word"}),
        "lifecycle": _labelled(offered("lifecycle", LIFECYCLES), {"pre_release": "Pre-release (some tracks out)",
                                                                  "partially_released": "Partly released",
                                                                  "available": "Available (tracklist listed)"}),
        "precision": _labelled(offered("precision", DATE_PRECISIONS), {"day": "Day", "month": "Month only",
                                                                       "year": "Year only", "unknown": "Unknown"}),
        "confidence": _labelled(offered("confidence", DATE_CONFIDENCES), {"catalog": "A catalog",
                                                                          "unconfirmed": "Unconfirmed",
                                                                          "conflicting": "Sources disagree"}),
        "target_kind": _labelled(TARGET_KINDS, {"credit_role": "Credit", "search": "Discovery search"}),
    }  # fmt: skip


_WATCH_OPTIONS = _watch_options()

field("artist.followed", "Artist is followed", group=WATCH, type="boolean", subject="artist")(
    _entity_value("artist", "followed")
)
for _id, _label, _type, _key, _opts, _entity in (
    ("release.type", "Release type", "enum", "type", _WATCH_OPTIONS["type"], None),
    ("release.types", "Release types (primary and secondary)", "list", "types", _WATCH_OPTIONS["type"], None),
    ("release.lifecycle", "Release lifecycle", "enum", "lifecycle", _WATCH_OPTIONS["lifecycle"], None),
    ("release.release_date", "Release date (YYYY, YYYY-MM or YYYY-MM-DD as known)", "text", "release_date", None,
     None),
    ("release.date_precision", "Release date precision", "enum", "date_precision", _WATCH_OPTIONS["precision"], None),
    ("release.date_confidence", "Release date confidence", "enum", "date_confidence", _WATCH_OPTIONS["confidence"],
     None),
    ("release.days_until", "Days until the release (day dates only)", "number", "days_until", None, None),
    ("release.confirmed", "Release is confirmed", "boolean", "confirmed", None, None),
    ("release.upcoming", "Release is upcoming", "boolean", "upcoming", None, None),
    ("release.available", "Release is out", "boolean", "available", None, None),
    ("release.in_library", "Release is in the library", "boolean", "in_library", None, None),
    ("release.followed", "Release's artist is followed", "boolean", "followed", None, None),
    ("release.monitored", "Release is monitored", "boolean", "monitored", None, None),
    ("release.genres", "Release genres", "list", "genres", None, None),
    ("release.artist_id", "Release's artist", "text", "artist_id", None, "artist"),
):  # fmt: skip
    field(_id, _label, group=WATCH, type=_type, options=_opts, entity=_entity, subject="release")(  # type: ignore[arg-type]
        _entity_value("release", _key)
    )
for _id, _label, _type, _key, _opts in (
    ("monitoring_target.kind", "Monitoring target kind", "enum", "kind", _WATCH_OPTIONS["target_kind"]),
    ("monitoring_target.paused", "Monitoring target is paused", "boolean", "paused", None),
    ("monitoring_target.priority", "Monitoring target priority", "number", "priority", None),
):  # fmt: skip
    field(_id, _label, group=WATCH, type=_type, options=_opts, subject="monitoring_target")(  # type: ignore[arg-type]
        _entity_value("monitoring_target", _key)
    )


@field("discovery.confidence", "Discovery confidence (0 to 1)", group=WATCH, type="number")
def _discovery_confidence(ctx: EvalContext) -> Any:
    """How sure a discovery search, label or composition target is of what it found (runs started by
    ``watch.discovery_matched``)."""
    value = _trigger_value(ctx, "confidence")
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


# --- Sonara Migration (Phase 38) ----------------------------------------------------------------------------------
#
# A migration job's values (``migration`` entity, ``services/migrate/flow.py``) for runs started by a ``migration.*``
# event: where it comes from, how far it is, what's left to decide, and whether it can still be undone.

MIGRATION = "Migration"


def _migration_options() -> dict[str, tuple[tuple[str, str], ...]]:
    from sonara.models.migrate import JOB_KINDS, JOB_STATES, JOB_STEPS, MEDIA_MODES, PLAN_MODES
    from sonara.services.flow.context import MIGRATION_POLICIES
    from sonara.services.migrate.adapters import registry

    return {
        "adapter": _labelled(registry.builtin_ids(), {"itunes_xml": "iTunes or Music library (XML)",
                                                      "spotify_export": "Spotify data export",
                                                      "apple_export": "Apple Music data export",
                                                      "takeout_youtube": "YouTube Music (Takeout)",
                                                      "listenbrainz": "ListenBrainz", "lastfm": "Last.fm",
                                                      "spotify_api": "Spotify", "tidal_api": "TIDAL",
                                                      "subsonic": "Subsonic or Navidrome", "s3": "S3 storage",
                                                      "sonara_bundle": "Sonara bundle",
                                                      "sonara_history": "Sonara listening history"}),
        "kind": _labelled(JOB_KINDS, {"export_bundle": "Bundle export"}),
        "state": _labelled(JOB_STATES, {"ready": "Waiting for approval",
                                        "completed_with_errors": "Completed with errors"}),
        "step": _labelled(JOB_STEPS, {}),
        "mode": _labelled(PLAN_MODES, {}),
        "media_mode": _labelled(MEDIA_MODES, {"zero_copy": "Zero-copy (adopt in place)",
                                              "read_only": "Read-only adoption",
                                              "metadata_only": "Metadata only",
                                              "reference_only": "References only", "cloud": "Cloud storage"}),
        "automation_policy": _labelled(MIGRATION_POLICIES, {"allow_selected": "Allow selected workflows",
                                                            "allow_all": "Allow all"}),
    }  # fmt: skip


_MIGRATION_OPTIONS = _migration_options()

for _id, _label, _type, _key, _opts in (
    ("migration.adapter", "Migration source type", "enum", "adapter", _MIGRATION_OPTIONS["adapter"]),
    ("migration.kind", "Migration kind", "enum", "kind", _MIGRATION_OPTIONS["kind"]),
    ("migration.state", "Migration state", "enum", "state", _MIGRATION_OPTIONS["state"]),
    ("migration.step", "Migration step", "enum", "step", _MIGRATION_OPTIONS["step"]),
    ("migration.mode", "Migration plan mode", "enum", "mode", _MIGRATION_OPTIONS["mode"]),
    ("migration.media_mode", "Migration media mode", "enum", "media_mode", _MIGRATION_OPTIONS["media_mode"]),
    ("migration.automation_policy", "Migration automation policy", "enum", "automation_policy",
     _MIGRATION_OPTIONS["automation_policy"]),
    ("migration.approved", "Migration is approved", "boolean", "approved", None),
    ("migration.records", "Records the migration found", "number", "records", None),
    ("migration.imported", "Records imported", "number", "imported", None),
    ("migration.matched", "Records matched to Sonara's", "number", "matched", None),
    ("migration.failed", "Records that failed", "number", "failed", None),
    ("migration.review_items", "Items waiting for review (unresolved)", "number", "review_items", None),
    ("migration.match_rate", "Records matched or imported without review (%)", "number", "match_rate", None),
    ("migration.rollback_available", "Migration can be rolled back", "boolean", "rollback_available", None),
    ("migration.followup_pending", "Follow-up automation not reviewed yet", "boolean", "followup_pending", None),
    ("migration.storage_permits", "Storage space and quotas permit the migration", "boolean", "storage_permits",
     None),
):  # fmt: skip
    field(_id, _label, group=MIGRATION, type=_type, options=_opts, subject="migration")(  # type: ignore[arg-type]
        _entity_value("migration", _key)
    )


# --- Sonara Blend (Phase 42) ----------------------------------------------------------------------------------------
#
# The ``blend`` and ``blend_track`` entities (``services/blend/flow.py``) of runs started by a ``blend.*`` event, as the
# workflow's owner sees them: counts, never who likes or plays something. System workflows read nothing here.

BLEND = "Blend"


def _blend_options() -> dict[str, tuple[tuple[str, str], ...]]:
    from sonara.services.blend import registry

    def named(values: dict[str, Any]) -> tuple[tuple[str, str], ...]:
        return tuple((code, label.label) for code, label in values.items())

    return {
        "type": named(registry.TYPES), "status": named(registry.STATUSES), "mode": named(registry.MODES),
        "role": tuple((code, label.label) for code, label in registry.ROLES.items() if code != "guest"),
        "state": (("none", "No votes yet"), ("open", "Voting is open"), ("approved", "Approved"),
                  ("rejected", "Rejected"), ("vetoed", "Vetoed")),
        "discovery_status": _labelled(registry.DISCOVERY_STATUSES, {"new": "New", "added": "Added to the Blend",
                                                                    "requested": "Requested",
                                                                    "available": "In the library now",
                                                                    "rejected": "Rejected"}),
    }  # fmt: skip


_BLEND_OPTIONS = _blend_options()

for _id, _label, _type, _key, _opts in (
    ("blend.type", "Blend type", "enum", "type", _BLEND_OPTIONS["type"]),
    ("blend.status", "Blend status", "enum", "status", _BLEND_OPTIONS["status"]),
    ("blend.mode", "Blend mode", "enum", "mode", _BLEND_OPTIONS["mode"]),
    ("blend.role", "Your role in the Blend", "enum", "role", _BLEND_OPTIONS["role"]),
    ("blend.participants", "Participants of the Blend", "number", "participants", None),
    ("blend.tracks", "Tracks in the Blend's playlist", "number", "tracks", None),
    ("blend.outdated", "Blend's playlist is out of date", "boolean", "outdated", None),
    ("blend.compatibility", "Musical compatibility (0 to 100)", "number", "compatibility", None),
    ("blend.days_left", "Days until the Blend ends", "number", "days_left", None),
):  # fmt: skip
    field(_id, _label, group=BLEND, type=_type, options=_opts, subject="blend")(  # type: ignore[arg-type]
        _entity_value("blend", _key)
    )
for _id, _label, _type, _key, _opts, _entity in (
    ("blend_track.all_liked", "Every participant likes the track", "boolean", "all_liked", None, None),
    ("blend_track.likes", "Participants who like the track", "number", "likes", None, None),
    ("blend_track.dislikes", "Participants who don't like the track", "number", "dislikes", None, None),
    ("blend_track.participants", "Participants who may vote", "number", "participants", None, None),
    ("blend_track.state", "Voting result of the track", "enum", "state", _BLEND_OPTIONS["state"], None),
    ("blend_track.available", "Blend track can be played", "boolean", "available", None, None),
    ("blend_track.in_playlist", "Track is in the Blend's playlist", "boolean", "in_playlist", None, None),
    ("blend_track.discovery_status", "Status of the discovery", "enum", "discovery_status",
     _BLEND_OPTIONS["discovery_status"], None),
    ("blend_track.track_id", "Blend track", "text", "track_id", None, "track"),
    ("blend_track.quality_compliance", "Blend track's quality profile compliance", "enum", "quality_compliance",
     _COMPLIANCE, None),
):  # fmt: skip
    field(_id, _label, group=BLEND, type=_type, options=_opts, entity=_entity, subject="blend_track")(  # type: ignore[arg-type]
        _entity_value("blend_track", _key)
    )


# --- Sonara Visualizer (Phase 44) -----------------------------------------------------------------------------------
#
# Where something plays, how the person's Sonara looks, and what their Visualizer shows. Runs that a playback event or a
# ``visualizer.*`` event started read it from there; others look at the device that plays now.

VISUALIZER = "Visualizer"
DEVICE_TYPES = (("browser", "Browser"), ("desktop", "Computer"), ("mobile", "Phone"), ("tablet", "Tablet"),
                ("tv", "Television"), ("speaker", "Speaker"), ("other", "Something else"))  # fmt: skip


def _its_person(ctx: EvalContext) -> Any:
    """Whose devices and settings count: the owner, in system workflows the person the event is about."""
    if ctx.owner is not None:
        return ctx.owner.id
    return as_uuid((ctx.entity("user") or {}).get("id"))


def _its_device(ctx: EvalContext) -> Any:
    """The device the event is about, else the one the person plays on now."""
    device = ctx.entity("device")
    if device is not None:
        return device
    person = _its_person(ctx)
    if person is None or ctx.db is None or _trigger_value(ctx, "device_id") is not None:
        return None
    from sonara.models import Device
    from sonara.services import connect

    active = connect.active_device(person)
    found = ctx.db.get(Device, active) if active is not None else None
    return {"id": str(found.id), "type": found.device_type} if found and found.user_id == person else None


@field("device.type", "Kind of device", group=VISUALIZER, type="enum", options=DEVICE_TYPES)
def _device_type(ctx: EvalContext) -> Any:
    device = _its_device(ctx)
    return device.get("type") if device is not None else None


@field("user.theme", "Theme", group=VISUALIZER, type="text", subject="user")
def _theme(ctx: EvalContext) -> Any:
    """The name of the theme the person chose; "Sonara" is the one everybody starts with."""
    prefs = _preferences(ctx)
    if prefs is None:
        return None
    from sonara.models import Theme

    theme = ctx.db.get(Theme, prefs.theme_id) if prefs.theme_id and ctx.db is not None else None
    return theme.name if theme is not None else "Sonara"


@field("user.appearance", "Light or dark", group=VISUALIZER, type="enum", subject="user",
       options=(("dark", "Dark"), ("light", "Light"), ("system", "As the device")))  # fmt: skip
def _appearance(ctx: EvalContext) -> Any:
    prefs = _preferences(ctx)
    return prefs.theme if prefs is not None else None


def _preferences(ctx: EvalContext) -> Any:
    from sonara.models import UserPreferences

    person = _its_person(ctx)
    return ctx.db.get(UserPreferences, person) if person is not None and ctx.db is not None else None


def _shown(ctx: EvalContext, key: str) -> Any:
    """What the Visualizer shows, from the event or from the player that is open now (None: nothing, or it can't be
    said)."""
    about = _trigger_value(ctx, "event")
    if isinstance(about, dict) and str(about.get("type")).startswith("visualizer."):
        said = _trigger_value(ctx, key)
        if said is not None:
            return said
    from sonara.services.visualizer import flow_links

    person, device = _its_person(ctx), _its_device(ctx)
    if person is None:
        return None
    found = flow_links.current(person, as_uuid(device.get("id")) if device is not None else None)
    return found.get(key) if found else None


@field("visualizer.preset", "Preset", group=VISUALIZER, type="text", entity="visualizer_preset")
def _visualizer_preset(ctx: EvalContext) -> Any:
    return _shown(ctx, "preset_ref")


@field("visualizer.mode", "How the Visualizer is shown", group=VISUALIZER, type="enum",
       options=(("view", "In the full-screen player"), ("immersive", "Immersive"), ("ambient", "Ambient")))  # fmt: skip
def _visualizer_mode(ctx: EvalContext) -> Any:
    return _shown(ctx, "mode")


@field("visualizer.backend", "How the device draws", group=VISUALIZER, type="enum",
       options=(("webgl2", "With the graphics card (WebGL 2)"), ("canvas2d", "Simpler (Canvas)"),
                ("lite", "Lightweight, without a canvas")))  # fmt: skip
def _visualizer_backend(ctx: EvalContext) -> Any:
    return _shown(ctx, "backend")
