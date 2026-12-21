"""Entity resolution for Flow: ids in events and fields become plain dicts, as the workflow's owner sees them.

Loaders are registered per kind (``track``, ``user`` …) with the payload keys that name them (``track_id``), so
``trigger.track`` resolves from an event's ``track_id``. Results are cached per execution step
(:class:`Entities`), and nothing is loaded until an expression, a condition or a node asks.

Adding a kind::

    @entity("album", keys=("album_id",))
    def _album(db: Session, entity_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
        album = db.get(Album, entity_id)
        return None if album is None else {"id": str(album.id), "title": album.title}

Return ``None`` when the entity doesn't exist *or the viewer may not see it* (a restricted user's hidden tracks,
someone else's private playlist). ``viewer`` is ``None`` for system workflows (they see everything).

Values that cost a query of their own (a track's moods, its playlists, the owner's play count …) go in a
:class:`LazyDict`: a plain ``dict`` whose costlier keys are computed the first time they're read, then kept. The
kinds and their keys:

* ``track`` (``track_id``): id, title, artist, artists, album, album_id, genres, genre, duration (s), year /
  release_year, track_number, disc_number, explicit, composer, isrc, musicbrainz_recording_id, added_at,
  version_tags, label (its album's record label), available / exists_locally, library {id, name}, library_root_id, codec, bitrate (kbps),
  sample_rate (Hz), bit_depth, file_size (bytes), lossless; lazily: audio_quality (:func:`audio_quality`), bpm,
  key ("A minor"), camelot, energy, danceability, loudness (LUFS), moods, activities, languages, tags, version_types, subgenres,
  genre_family, is_version, original_exists, original_track_id, composition_id (its song: the composition it has a
  confirmed link to), composition_versions (recordings with a confirmed link to that song, itself included),
  relationship_confidence (0-100: the most confident of its relationships that weren't rejected),
  related_available (another recording of the same song, the one it was made from or one made from it, can be
  played), has_music_video, has_duplicates, album_complete (Sonara Collections' count of its album when it has one,
  otherwise its track numbers against the tagged track count), collection_ids (the collections it belongs to that the
  owner can see; Phase 35),
  playlist_ids, missing_metadata, fingerprint_confidence, metadata_confidence (0-100), and the owner's listening:
  play_count, skip_count, last_played, listened_time (s), favorite, rating, top_artist; skip_rate and completion_rate
  (0-100) and first_played (a day) as Sonara Insights counts them (Phase 43). For system workflows the
  listening values are server totals (rating: the average; favorite: liked by anyone; those three: None). Sonara Storage, lazily:
  storage_locations (ids of the locations holding a present copy of the track's file), cached (a ready copy in
  the local cache), has_verified_replica (a stored copy elsewhere whose last check passed), has_cloud_replica (a
  stored copy on a remote location; Phase 34), has_optimized_variant (a current streaming variant; None on servers
  without variants). Sonara Quality (Phase 36), lazily: audio_quality (now from Quality's facts: a measured
  effective bit depth decides hi-res), quality_tier, quality_tier_kind, quality_compliance, temporary_fallback,
  fallback_accepted, quality_upgrade_available, quality_monitoring, quality_watched, quality_profile_id,
  integrity_status, authenticity, verified_lossless, effective_bit_depth, has_verified_backup
  (``services/quality/flow.py``).
* ``quality_candidate`` (``candidate_id``), ``quality_backup`` (``backup_id``), ``quality_job``
  (``quality_job_id``): Sonara Quality's upgrade candidates, backups of replaced assets and jobs, for people with
  ``quality.use`` who can see the track (``services/quality/flow.py``).
* ``album`` (``album_id``): id, title, artist, artist_id, year, release_date, album_type, label, compilation,
  total_tracks, track_count (tracks in the library), complete, complete_source (``collections``: Sonara Collections
  counted it against the edition's tracklist; ``tags``: track numbers against the tagged track count), has_artwork;
  lazily: genres, favorite, monitored (a monitored release collection of the owner's covers it).
* ``artist`` (``artist_id``): id, name, sort_name, musicbrainz_id, has_artwork; lazily: track_count, album_count,
  followed (the owner follows it; Phase 37: apart from monitoring), monitored (the owner monitors it; Phase 35),
  favorite, play_count.
* ``playlist`` (``playlist_id``): id, name, description, owner {id, name}, kind, smart, track_count, duration
  (s), visibility, collaborative, folder_id, created_at, updated_at.
* ``download`` (``job_id``, ``download_id``): id, state, provider, media, title, artist, uploader, source_url,
  failure_kind, message, attempts, max_attempts, priority, progress, requested_by {id, name}, track_id,
  created_at, started_at, finished_at.
* ``device`` (``device_id``): id, name, type, client, client_version, last_active_at; lazily: online, active.
* ``subscription`` (``subscription_id``): id, name, provider, source_kind, source_url, mode, acquisition_mode,
  schedule, enabled, playlist_id, last_sync_at, last_success_at, last_error; lazily: entries.
* ``user`` (``user_id``): id, name, username, and for themselves, people with users.manage and system
  workflows: roles, permissions, active, created_at.
* ``library`` (``root_id``, ``library_id``, ``library_root_id``): a library folder — id, name, read_only,
  managed, enabled, files, last_scan_completed_at, remote (on a remote storage location); lazily: free_bytes,
  total_bytes (a remote library: what's left of its quota, and the quota), and its path for system workflows and
  people with library.manage.
* ``collection`` (``collection_id``; Sonara Collections, Phase 35): id, name, kind, kind_label, scope, state,
  owner_id, monitoring, acquisition_mode, monitored, origin, needs_review, profile_id, artist_id, album_id,
  release_group_id, edition_id, the stored counts (eligible, satisfied, owned, playable, quality_ok, replicated,
  unverified, missing, excluded), completion (%, None when nothing is eligible), complete, replication (% of owned
  recordings with a verified copy elsewhere), provisional, stats_at; lazily: profile (its name),
  preferred_edition_available, acquisition_room, acquisition_allowed. Hidden collections resolve to nothing; counts
  are None for people with content restrictions (``services/collections/flow.py``).
* ``requirement`` (``requirement_id``): one thing a collection needs — kind, state, satisfaction, missing, owned,
  quality_ok, title, artist, release, disc_number, position, duration, track_id, missing_recording_id,
  allowed_versions, substitution, playable, replicated, source; lazily: match_confidence (0-100), match_state.
* ``missing_recording`` (``missing_recording_id``): title, artist, release, status, priority, required_version,
  isrc, musicbrainz_recording_id, duration, candidate_confidence, candidates, track_id, download_job_id,
  deferred_reason, failure_kind, discovered_at, last_searched_at.
* ``release`` (``release_group_id``; Sonara Watch, Phase 37): a release group of the shared catalog, for people with
  ``collections.use`` — id, title, artist, artist_id, musicbrainz_artist_id, musicbrainz_release_group_id, type (one
  release type word: a secondary type such as live or compilation first, else the primary type), types,
  release_date (YYYY, YYYY-MM or YYYY-MM-DD as known), date_precision, date_confidence, lifecycle, upcoming,
  available (released or available per the catalog), confirmed (not unconfirmed, and dated officially or by a
  catalog), genres, announced_at, released_at; lazily: days_until (only for day dates, where the owner is),
  followed (the owner follows its artist), monitored (the owner monitors its artist or the release), in_library.
* ``monitoring_target`` (``target_id``): one person's monitoring target, seen only by its owner (and system
  workflows) — id, kind, name, state, paused, monitoring, acquisition_mode, priority, profile_id, artist_id,
  composition_id, last_matched_at.
* ``migration`` (``migration_job_id``; Sonara Migration, Phase 38): a migration job, seen by its owner, people with
  ``migration.manage`` and system workflows — id, kind, state, step, waiting_for, adapter, source_id, source_name,
  plan_id, mode, media_mode, approved, automation_policy, records, imported, matched, merged, skipped, rejected,
  failed, duplicates_prevented, review_items, match_rate (0-100), rollback_available, followup_pending, created_at,
  started_at, finished_at; lazily: storage_permits (``services/migrate/flow.py``).
* ``blend`` (``blend_id``; Sonara Blend, Phase 42): a Blend its viewer is in; nothing for anyone else and for system
  workflows — id, name, type, status, open (neither archived nor over), mode, weighting, role (the viewer's),
  participants, guests, viewers (how many), outdated (something changed since the last playlist), failed (why the last
  playlist couldn't be made), snapshot_id, last_generated_at, next_refresh_at, expires_at, days_left; lazily: tracks (how
  many), compatibility (0-100, None when there isn't enough to say).
* ``blend_track`` (``discovery_id``, ``suggestion_id``, or ``blend_id`` with ``recording_key``): a track of a Blend, when
  its viewer may see it — id, blend_id, recording_key, discovery_id, suggestion_id, track_id (also once a discovery from
  outside arrived), external_recording_id, title, artist, available (the viewer can play it), availability,
  discovery_status, suggestion_status; lazily: participants (who may vote), likes, dislikes, all_liked, state (of the
  vote: none, open, approved, rejected or vetoed), in_playlist, missing_recording_id, quality_compliance. Counts only:
  never who (``services/blend/flow.py``).
* ``genre`` (``genre_id``): id, name, family (its parent genre, or itself).
* ``previous_artist`` (``previous_artist_id``): an event's other artist, with the keys of ``artist``.
* ``report`` (``run_id``; Sonara Insights, Phase 43): a report that was made, when its viewer may open it; system
  workflows only see those about the server, shared ones none — id, report_id, title, scope, status, warnings (parts that couldn't be
  counted), from, to, currency, url, finished_at, and the totals of every widget as ``report.<widget>.<metric>`` (also
  ``_before``, ``_change``, ``_percent``, ``rows`` and ``currency``; the same under ``widgets``). Also behind a step that
  made one: ``nodes.<step>.report`` (``outputs``). Its numbers are never stored with a workflow's run unless a step
  writes them somewhere (``services/insights/flow.py``).

Secrets are never part of an entity: no tokens, passwords, webhook addresses or email addresses.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    AudioFile,
    CacheEntry,
    Device,
    DownloadJob,
    DuplicateGroup,
    DuplicateMember,
    Favorite,
    FollowedArtist,
    Genre,
    LibraryRoot,
    ListeningEvent,
    MediaAssetLocation,
    Mood,
    Playlist,
    PlaylistEntry,
    RecordingVersionAssignment,
    ReleaseEdition,
    SourceSubscription,
    SubscriptionEntry,
    Tag,
    Track,
    TrackArtist,
    TrackEnrichment,
    TrackGenre,
    TrackRecognition,
    TrackTag,
    TrackVideoLink,
    User,
    UserRating,
    UserTrackStatistics,
)
from sonara.services import imported_history, restrictions

Loader = Callable[[Session, uuid.UUID, User | None], dict[str, Any] | None]
# the same from an event's data, for things without an id of their own
DataLoader = Callable[[Session, Mapping[str, Any], User | None], dict[str, Any] | None]


@dataclass(frozen=True, slots=True)
class EntityKind:
    kind: str
    loader: Loader
    keys: tuple[str, ...]
    label: str
    together: tuple[str, ...] = ()  # payload keys that name one together, when none of ``keys`` is there
    from_data: DataLoader | None = None
    outputs: bool = False  # also resolved from a step's output (``nodes.<step>.report`` from its ``run_id``)
    private: bool = False  # nothing in a shared workflow: people who may edit it would read the owner's


ENTITIES: dict[str, EntityKind] = {}
# payload key -> entity kind (``track_id`` -> ``track``)
KEYS: dict[str, str] = {}


def entity(kind: str, *, keys: tuple[str, ...] = (), label: str | None = None, together: tuple[str, ...] = (),
           from_data: DataLoader | None = None, outputs: bool = False,
           private: bool = False) -> Callable[[Loader], Loader]:  # fmt: skip
    """Register a loader for ``kind``; ``keys`` are the payload keys holding its id (default ``<kind>_id``).
    ``together`` and ``from_data``: payload keys that name one only together, and the loader that reads them.
    ``outputs``: the steps of a workflow can have one too (``nodes.<step>.<kind>``). ``private``: not in shared
    workflows."""

    def decorator(loader: Loader) -> Loader:
        names = keys or (f"{kind}_id",)
        ENTITIES[kind] = EntityKind(kind, loader, names, label or kind.replace("_", " ").capitalize(), together,
                                    from_data, outputs, private)  # fmt: skip
        for key in names:
            KEYS[key] = kind
        return loader

    return decorator


def named_together(data: Mapping[str, Any]) -> list[str]:
    """The kinds an event's data names with several keys together (a Blend's track: the Blend and its recording)."""
    return [kind for kind, spec in ENTITIES.items()
            if spec.together and all(data.get(key) for key in spec.together)]  # fmt: skip


def as_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str) and len(value) <= 64:
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    if isinstance(value, dict):
        return as_uuid(value.get("id"))
    return None


class Entities:
    """Per-execution cache of resolved entities, seen by ``viewer``. ``shared``: for a workflow other people take part
    in (``engine.others_decide``), which get no ``private`` ones."""

    def __init__(self, db: Session, viewer: User | None, *, shared: bool = False) -> None:
        self.db = db
        self.viewer = viewer
        self.shared = shared
        self._cache: dict[tuple[str, Any], dict[str, Any] | None] = {}

    def get(self, kind: str, entity_id: Any) -> dict[str, Any] | None:
        spec = ENTITIES.get(kind)
        key = as_uuid(entity_id)
        if spec is None or key is None or (spec.private and self.shared):
            return None
        cache_key = (kind, key)
        if cache_key not in self._cache:
            self._cache[cache_key] = spec.loader(self.db, key, self.viewer)
        return self._cache[cache_key]

    def named_by(self, kind: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
        """The entity several keys of ``data`` name together (``EntityKind.together``)."""
        spec = ENTITIES.get(kind)
        if spec is None or spec.from_data is None or not all(data.get(key) for key in spec.together):
            return None
        cache_key = (kind, tuple(str(data[key]) for key in spec.together))
        if cache_key not in self._cache:
            self._cache[cache_key] = spec.from_data(self.db, data, self.viewer)
        return self._cache[cache_key]


class LazyDict(dict[str, Any]):
    """A plain ``dict`` whose costlier keys are computed on first read and then kept.

    Reading one key (``get``, ``[]``) computes only that key. Anything that looks at the whole dict (iterating,
    ``keys()``, ``items()``, ``len``, copying, JSON) computes the rest first, so it always sees every key."""

    __slots__ = ("_pending",)

    def __init__(self, base: dict[str, Any], lazy: dict[str, Callable[[], Any]]) -> None:
        super().__init__(base)
        self._pending = {key: loader for key, loader in lazy.items() if key not in base}

    def _load(self, key: object) -> None:
        if not isinstance(key, str):
            return
        loader = self._pending.pop(key, None)
        if loader is not None:
            dict.__setitem__(self, key, loader())

    def materialize(self) -> dict[str, Any]:
        for key in list(self._pending):
            self._load(key)
        return dict(dict.items(self))

    def __getitem__(self, key: str) -> Any:
        self._load(key)
        return dict.__getitem__(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        self._load(key)
        return dict.get(self, key, default)

    def __contains__(self, key: object) -> bool:
        return key in self._pending or dict.__contains__(self, key)

    def __iter__(self) -> Iterator[str]:
        return iter(self.materialize())

    def __len__(self) -> int:
        return dict.__len__(self) + len(self._pending)

    def keys(self) -> Any:
        return self.materialize().keys()

    def items(self) -> Any:
        return self.materialize().items()

    def values(self) -> Any:
        return self.materialize().values()

    def copy(self) -> dict[str, Any]:
        return self.materialize()

    def __eq__(self, other: object) -> bool:
        return self.materialize() == (other.materialize() if isinstance(other, LazyDict) else other)

    __hash__ = None

    def __repr__(self) -> str:
        return f"LazyDict({dict.__repr__(self)}, pending={sorted(self._pending)})"


class StepOutput(dict[str, Any]):
    """What a step put out. Asking it for an entity that steps can have (``EntityKind.outputs``) loads the one its ids
    name; looking at the whole output shows what was stored, so nothing is loaded and kept by the way."""

    __slots__ = ("_entities",)

    def __init__(self, output: Mapping[str, Any], entities: Entities) -> None:
        super().__init__(output)
        self._entities = entities

    def get(self, key: str, default: Any = None) -> Any:
        if key in self:
            return dict.get(self, key, default)
        spec = ENTITIES.get(key)
        if spec is None or not spec.outputs:
            return default
        named = next((value for name in spec.keys if (value := dict.get(self, name))), None)
        found = self._entities.get(key, named) if named else None
        return default if found is None else found


def _once(compute: Callable[[], Any]) -> Callable[[], Any]:
    """``compute`` run at most once (several lazy keys sharing one query)."""
    box: list[Any] = []

    def run() -> Any:
        if not box:
            box.append(compute())
        return box[0]

    return run


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _ref(value: Any) -> str | None:
    return str(value) if value is not None else None


def _memo(db: Session, key: tuple[Any, ...], compute: Callable[[], Any]) -> Any:
    """Values shared by every entity in a session (the genre tree, the owner's top artists)."""
    memo: dict[tuple[Any, ...], Any] = db.info.setdefault("flow_entity_memo", {})
    if key not in memo:
        memo[key] = compute()
    return memo[key]


# --- audio quality -------------------------------------------------------------------------------------------

AUDIO_QUALITIES = (("hires_lossless", "Hi-res lossless"), ("lossless", "Lossless"), ("high_lossy", "High-quality lossy"),
                   ("low_lossy", "Low-quality lossy"))  # fmt: skip
EFFICIENT_CODECS = frozenset({"aac", "opus", "vorbis"})


def audio_quality(audio: AudioFile | None, facts: Any = None) -> str | None:
    """The quality class of a file, from its codec, bit depth, sample rate and bitrate (with Sonara Quality's facts,
    ``facts``: whether it is lossless as Quality knows it, and its *measured* effective bit depth, so a 24-bit file
    padded from 16 bits is CD-quality lossless, not hi-res):

    * ``hires_lossless`` — lossless with more than 16 bits or a sample rate above 48 kHz;
    * ``lossless`` — other lossless files (CD quality);
    * ``high_lossy`` — lossy at 256 kbps or more (192 kbps or more for AAC, Opus and Vorbis, which sound as good
      at lower bitrates);
    * ``low_lossy`` — lossy below that.

    ``None`` when there's no file, or a lossy file's bitrate isn't known."""
    if audio is None:
        return None
    lossless = audio.lossless
    depth = audio.bit_depth or 0
    if facts is not None:
        if facts.lossless.known:
            lossless = bool(facts.lossless.value)
        if facts.effective_bit_depth.provenance == "measured" and facts.effective_bit_depth.value:
            depth = int(facts.effective_bit_depth.value)
    if lossless:
        if depth > 16 or (audio.sample_rate_hz or 0) > 48000:
            return "hires_lossless"
        return "lossless"
    if not audio.bitrate_kbps:
        return None
    high = 192 if (audio.codec or "").lower() in EFFICIENT_CODECS else 256
    return "high_lossy" if audio.bitrate_kbps >= high else "low_lossy"


# --- track -----------------------------------------------------------------------------------------------------


def _visible_track(track: Track, viewer: User | None) -> bool:
    if track.deleted_at is not None:
        return False  # Phase 40: in the recycle bin, so not part of the library
    if viewer is None:
        return True
    rules = restrictions.of(viewer)
    if not rules.active:
        return True
    if rules.hide_explicit and track.explicit:
        return False
    if rules.library_root_ids:
        root_id = track.primary_audio_file.library_root_id if track.primary_audio_file else None
        return root_id in rules.library_root_ids
    return True


def _genre_tree(db: Session) -> dict[uuid.UUID, tuple[str, uuid.UUID | None]]:
    """Every genre's name and parent (the table is small; read once per session)."""
    query = select(Genre.id, Genre.name, Genre.parent_id)
    tree: dict[uuid.UUID, tuple[str, uuid.UUID | None]] = _memo(
        db, ("genres",), lambda: {g: (n, p) for g, n, p in db.execute(query)}
    )
    return tree


def _ancestors(tree: dict[uuid.UUID, tuple[str, uuid.UUID | None]], genre_id: uuid.UUID) -> list[uuid.UUID]:
    out: list[uuid.UUID] = []
    parent = tree.get(genre_id, ("", None))[1]
    while parent is not None and parent not in out and len(out) < 16:
        out.append(parent)
        parent = tree.get(parent, ("", None))[1]
    return out


@entity("track", keys=("track_id",))
def _track(db: Session, track_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    track = db.get(Track, track_id)
    if track is None or not _visible_track(track, viewer):
        return None
    primary = [a.name for a in track.primary_artists]
    artists = [a.name for a in track.display_artists]
    genre_rows = db.execute(
        select(Genre.id, Genre.name)
        .join(TrackGenre, TrackGenre.genre_id == Genre.id)
        .where(TrackGenre.track_id == track.id)
        .group_by(Genre.id, Genre.name)
        .order_by(func.max(TrackGenre.confidence).desc(), Genre.name)
    ).all()
    genres = [name for _, name in genre_rows]
    genre_ids = [gid for gid, _ in genre_rows]
    audio = track.primary_audio_file
    library = None
    if audio is not None:
        root = db.get(LibraryRoot, audio.library_root_id)
        if root is not None:
            library = {"id": str(root.id), "name": root.name}
    album = track.album
    base: dict[str, Any] = {
        "id": str(track.id),
        "title": track.title,
        "artist": ", ".join(primary or artists),
        "artists": artists,
        "album": album.title if album else None,
        "album_id": str(album.id) if album else None,
        "genres": genres,
        "genre": genres[0] if genres else None,
        "duration": round(track.duration_ms / 1000) if track.duration_ms else None,
        "track_number": track.track_number,
        "disc_number": track.disc_number,
        "year": track.release_year,
        "release_year": track.release_year,
        "explicit": track.explicit,
        "composer": track.composer,
        "version_tags": list(track.version_tags or []),
        "isrc": track.isrc,
        "musicbrainz_recording_id": str(track.musicbrainz_recording_id)
        if track.musicbrainz_recording_id
        else None,
        "added_at": track.added_at.isoformat() if track.added_at else None,
        "label": (album.label or None) if album else None,
        "codec": audio.codec if audio else None,
        "bitrate": audio.bitrate_kbps if audio else None,
        "sample_rate": audio.sample_rate_hz if audio else None,
        "bit_depth": audio.bit_depth if audio else None,
        "file_size": audio.size_bytes if audio else None,
        "lossless": audio.lossless if audio else None,
        "library": library,
        "library_root_id": str(audio.library_root_id) if audio else None,
        "available": track.available,
        "exists_locally": bool(track.available and audio is not None and audio.status == "present"),
    }
    return LazyDict(base, _track_lazy(db, track, audio, genre_ids, viewer))


def _track_lazy(db: Session, track: Track, audio: AudioFile | None, genre_ids: list[uuid.UUID],
                viewer: User | None) -> dict[str, Callable[[], Any]]:  # fmt: skip
    tid = track.id

    def _quality() -> dict[str, Any]:
        from sonara.services.quality import flow as quality_flow

        if viewer is not None and not viewer.has_permission("quality.use"):
            return dict.fromkeys(quality_flow.KEYS)  # quality information needs quality.use, as in the API
        return quality_flow.entity(db, tid)

    def _quality_facts() -> Any:
        from sonara.services.quality import facts

        return facts.for_files(db, [audio.id]).get(audio.id) if audio is not None else None

    quality = _once(_quality)
    quality_facts = _once(_quality_facts)
    features = _once(lambda: db.scalar(select(AudioFeatures).where(
        AudioFeatures.audio_file_id == audio.id, AudioFeatures.status == "ok")) if audio is not None else None)  # fmt: skip

    def feature(name: str, digits: int | None = None) -> Callable[[], Any]:
        def get() -> Any:
            row = features()
            value = getattr(row, name) if row is not None else None
            return round(value, digits) if isinstance(value, float) and digits is not None else value

        return get

    def key() -> str | None:
        row = features()
        if row is None or not row.musical_key:
            return None
        return f"{row.musical_key} {row.mode}" if row.mode else row.musical_key

    moods = _once(lambda: _moods(db, tid))
    versions = _once(lambda: _version_info(db, track))
    relations = _once(lambda: _relations(db, track))
    stats = _once(lambda: _listening(db, tid, viewer))
    outcomes = _once(lambda: _outcomes(db, tid, viewer))

    def genre_family() -> list[str]:
        tree = _genre_tree(db)
        ids = list(dict.fromkeys([g for gid in genre_ids for g in (gid, *_ancestors(tree, gid))]))
        return [tree[g][0] for g in ids if g in tree]

    def subgenres() -> list[str]:
        tree = _genre_tree(db)
        return [tree[g][0] for g in genre_ids if g in tree and tree[g][1] is not None]

    def tags() -> list[str]:
        query = select(Tag.name).join(TrackTag, TrackTag.tag_id == Tag.id).where(TrackTag.track_id == tid)
        return list(db.scalars(query.order_by(Tag.name)))

    def version_types() -> list[str]:
        query = select(RecordingVersionAssignment.version_slug).where(
            RecordingVersionAssignment.track_id == tid, RecordingVersionAssignment.status != "rejected"
        )
        return list(db.scalars(query.order_by(RecordingVersionAssignment.version_slug)))

    def has_music_video() -> bool:
        found = exists().where(TrackVideoLink.track_id == tid, TrackVideoLink.status == "confirmed")
        return bool(db.scalar(select(found)))

    def has_duplicates() -> bool:
        found = exists().where(DuplicateMember.track_id == tid, DuplicateMember.group_id == DuplicateGroup.id,
                               DuplicateGroup.status == "open")  # fmt: skip
        return bool(db.scalar(select(found)))

    return {
        "bpm": feature("bpm", 1),
        "key": key,
        "camelot": feature("camelot"),
        "energy": feature("energy", 3),
        "danceability": feature("danceability", 3),
        "loudness": feature("loudness_lufs", 1),
        "moods": lambda: moods()[0],
        "activities": lambda: moods()[1],
        "languages": lambda: _languages(db, tid),
        "tags": tags,
        "version_types": version_types,
        "subgenres": subgenres,
        "genre_family": genre_family,
        "is_version": lambda: versions()[0],
        "original_exists": lambda: versions()[1],
        "original_track_id": lambda: versions()[2],
        "composition_id": lambda: relations()["composition_id"],
        "composition_versions": lambda: relations()["composition_versions"],
        "relationship_confidence": lambda: relations()["relationship_confidence"],
        "related_available": lambda: relations()["related_available"],
        "has_music_video": has_music_video,
        "has_duplicates": has_duplicates,
        "album_complete": lambda: _album_complete(db, track.album),
        "collection_ids": lambda: _collection_ids(db, tid, viewer),
        "playlist_ids": lambda: _playlists_with(db, tid, viewer),
        "missing_metadata": lambda: _missing_metadata(db, track, audio, genre_ids),
        "fingerprint_confidence": lambda: _fingerprint_confidence(db, tid),
        "metadata_confidence": lambda: _metadata_confidence(db, tid),
        "play_count": lambda: stats()["play_count"],
        "skip_count": lambda: stats()["skip_count"],
        "last_played": lambda: stats()["last_played"],
        "listened_time": lambda: stats()["listened_time"],
        "skip_rate": lambda: outcomes()["skip_rate"],
        "completion_rate": lambda: outcomes()["completion_rate"],
        "first_played": lambda: outcomes()["first_played"],
        "favorite": lambda: _favorite(db, "track", tid, viewer),
        "rating": lambda: _rating(db, tid, viewer),
        "top_artist": lambda: _top_artist(db, track, viewer),
        "storage_locations": lambda: _storage_locations(db, audio),
        "cached": lambda: _cached(db, audio),
        "has_verified_replica": lambda: _verified_replica(db, audio),
        "has_cloud_replica": lambda: _cloud_replica(db, audio),
        "has_optimized_variant": lambda: _optimized_variant(db, tid),
        # Sonara Quality (Phase 36): QP's assessment, QA's integrity and authenticity, QU's flags
        "audio_quality": lambda: audio_quality(audio, quality_facts()),
        "quality_tier": lambda: quality()["tier_key"],
        "quality_tier_kind": lambda: quality()["tier_kind"],
        "quality_compliance": lambda: quality()["compliance"],
        "temporary_fallback": lambda: quality()["temporary"],
        "fallback_accepted": lambda: quality()["accepted_permanently"],
        "quality_upgrade_available": lambda: quality()["upgrade_available"],
        "quality_monitoring": lambda: quality()["monitoring"],
        "quality_watched": lambda: quality()["watched"],
        "quality_profile_id": lambda: quality()["profile_id"],
        "integrity_status": lambda: quality()["integrity_status"],
        "authenticity": lambda: quality()["authenticity"],
        "verified_lossless": lambda: quality()["verified_lossless"],
        "effective_bit_depth": lambda: quality()["effective_bit_depth"],
        "has_verified_backup": lambda: quality()["verified_backup"],
    }


def _storage_locations(db: Session, audio: AudioFile | None) -> list[str]:
    """Ids of the storage locations holding a present copy of the file: its library's location and any stored
    copies (the local cache isn't a location)."""
    if audio is None:
        return []
    out: list[str] = []
    root = db.get(LibraryRoot, audio.library_root_id)
    if root is not None and audio.status == "present":
        out.append(str(root.storage_location_id))
    for location_id in db.scalars(select(MediaAssetLocation.location_id).where(
            MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
            MediaAssetLocation.state == "present")):  # fmt: skip
        if str(location_id) not in out:
            out.append(str(location_id))
    return out


def _cached(db: Session, audio: AudioFile | None) -> bool:
    if audio is None:
        return False
    found = exists().where(CacheEntry.asset_type == "audio", CacheEntry.asset_id == audio.id,
                           CacheEntry.state == "ready")  # fmt: skip
    return bool(db.scalar(select(found)))


def _verified_replica(db: Session, audio: AudioFile | None) -> bool:
    if audio is None:
        return False
    found = exists().where(MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
                           MediaAssetLocation.state == "present", MediaAssetLocation.verify_ok.is_(True))  # fmt: skip
    return bool(db.scalar(select(found)))


def _cloud_replica(db: Session, audio: AudioFile | None) -> bool:
    """Whether the file has a present stored copy (not its primary) on a remote location (a provider other than this
    server's folders)."""
    if audio is None:
        return False
    from sonara.models import StorageLocation, StorageProvider

    found = exists().where(MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
                           MediaAssetLocation.state == "present",
                           MediaAssetLocation.location_id == StorageLocation.id,
                           StorageLocation.provider_id == StorageProvider.id, StorageProvider.kind != "local")  # fmt: skip
    return bool(db.scalar(select(found)))


def _optimized_variant(db: Session, track_id: uuid.UUID) -> bool | None:
    """Whether the track has a current streaming-optimized variant (``services.storage.variants.has_current``);
    None when this server doesn't make variants."""
    import importlib

    try:
        variants = importlib.import_module("sonara.services.storage.variants")
    except ModuleNotFoundError:
        return None
    check = getattr(variants, "has_current", None)
    return bool(check(db, track_id)) if check is not None else None


def _moods(db: Session, track_id: uuid.UUID) -> tuple[list[str], list[str]]:
    from sonara.services.metadata import categories

    ids = categories.effective_moods(db, [track_id]).get(track_id, [])
    if not ids:
        return [], []
    rows = db.execute(
        select(Mood.name, Mood.kind).where(Mood.id.in_(ids)).order_by(Mood.position, Mood.name)
    ).all()
    return [n for n, k in rows if k == "mood"], [n for n, k in rows if k == "activity"]


def _languages(db: Session, track_id: uuid.UUID) -> list[str]:
    from sonara.services.metadata import categories

    return [code for code, _, _ in categories.effective_languages(db, [track_id]).get(track_id, [])]


def _version_info(db: Session, track: Track) -> tuple[bool, bool | None, str | None]:
    """(is a version, its original is in the library — ``None`` for originals, the original's id)."""
    from sonara.services.versions import views

    info = views.track_versions(db, track)
    mine = {a.version_slug for a in info.types if a.status != "rejected"}
    from sonara.services.versions.service import types_map

    known = types_map(db)
    is_version = bool(mine) and not all(known[s].category == "original" for s in mine if s in known)
    if not is_version:
        return False, None, None
    original = info.original
    return True, not info.original_missing, str(original.id) if original is not None else None


def _relations(db: Session, track: Track) -> dict[str, Any]:
    """Its song (confirmed link), how many recordings that song has (confirmed links, itself included), the most
    confident relationship that wasn't rejected (0-100), and whether a related recording can be played."""
    from sonara.models import RecordingRelationship as Rel
    from sonara.services import statistics

    works = statistics.confirmed_compositions(db, [track.id]).get(track.id, [])
    composition = works[0] if works else None
    count = (
        int(db.scalar(select(func.count(func.distinct(Rel.track_id))).where(
            Rel.composition_id == composition, Rel.kind == "recording_of", Rel.status == "confirmed")) or 0)
        if composition is not None else None
    )  # fmt: skip
    live = Rel.status != "rejected"
    best = db.scalar(select(func.max(Rel.confidence)).where(
        live, (Rel.track_id == track.id) | (Rel.related_track_id == track.id)))  # fmt: skip
    songs = select(Rel.composition_id).where(Rel.track_id == track.id, Rel.kind == "recording_of", live)
    related = (
        select(Rel.track_id).where(Rel.composition_id.in_(songs), Rel.kind == "recording_of", live)
        .union(select(Rel.related_track_id).where(Rel.track_id == track.id, Rel.kind == "derived_from", live),
               select(Rel.track_id).where(Rel.related_track_id == track.id, Rel.kind == "derived_from", live))
    )  # fmt: skip
    available = db.scalar(select(exists().where(Track.id.in_(related), Track.id != track.id,
                                                Track.available.is_(True))))  # fmt: skip
    return {"composition_id": str(composition) if composition else None, "composition_versions": count,
            "relationship_confidence": round(best * 100) if best is not None else None,
            "related_available": bool(available)}  # fmt: skip


def _album_complete(db: Session, album: Album | None) -> bool | None:
    """Sonara Collections' count of the album when it knows it, else its track numbers against its track count."""
    from sonara.services.collections import flow as collections_flow

    return collections_flow.album_complete(db, album)[0]


def _collection_ids(db: Session, track_id: uuid.UUID, viewer: User | None) -> list[str]:
    from sonara.services.collections import flow as collections_flow

    return collections_flow.collections_of_track(db, track_id, viewer)


def _playlists_with(db: Session, track_id: uuid.UUID, viewer: User | None) -> list[str]:
    query = (select(Playlist.id).join(PlaylistEntry, PlaylistEntry.playlist_id == Playlist.id)
             .where(PlaylistEntry.track_id == track_id).distinct())  # fmt: skip
    if viewer is not None:
        from sonara.services.playlists import visible_clause

        query = query.where(visible_clause(viewer))
    return [str(p) for p in db.scalars(query.limit(500))]


MISSING_FIELDS = (("title", "Title"), ("artist", "Artist"), ("album", "Album"), ("year", "Year"),
                  ("genre", "Genre"), ("artwork", "Artwork"))  # fmt: skip


def _missing_metadata(
    db: Session, track: Track, audio: AudioFile | None, genre_ids: list[uuid.UUID]
) -> list[str]:
    """Which of title, artist, album, year, genre and artwork a track lacks. A title only taken from the file name
    and the placeholder "Unknown Artist" count as missing."""
    from sonara.services.library.catalog import UNKNOWN_ARTIST

    out = []
    if not track.title or (track.field_sources or {}).get("title") in (None, "filename"):
        out.append("title")
    names = [a.name for a in track.primary_artists]
    if not names or all(n == UNKNOWN_ARTIST for n in names):
        out.append("artist")
    if track.album_id is None:
        out.append("album")
    if track.release_year is None:
        out.append("year")
    if not genre_ids:
        out.append("genre")
    album = track.album
    if not ((album is not None and album.artwork_id) or (audio is not None and audio.artwork_id)):
        out.append("artwork")
    return out


def _fingerprint_confidence(db: Session, track_id: uuid.UUID) -> int | None:
    """How sure audio recognition was (0-100): the applied match, else the best candidate of the latest attempt."""
    row = db.scalar(select(TrackRecognition).where(TrackRecognition.track_id == track_id)
                    .order_by(TrackRecognition.updated_at.desc()).limit(1))  # fmt: skip
    if row is None:
        return None
    score = row.best_score
    if row.status == "applied" and row.applied_recording_id is not None:
        applied = next(
            (c for c in row.candidates or [] if str(c.get("recording_id")) == str(row.applied_recording_id)),
            None,
        )
        if applied is not None and applied.get("score") is not None:
            score = float(applied["score"])
    return None if score is None else max(0, min(100, round(score * 100)))


def _metadata_confidence(db: Session, track_id: uuid.UUID) -> int | None:
    """How well the track matched its metadata provider (MusicBrainz match score, 0-100), when it was looked up."""
    score = db.scalar(select(func.max(TrackEnrichment.score)).where(TrackEnrichment.track_id == track_id,
                                                                    TrackEnrichment.status.in_(("matched", "review"))))  # fmt: skip
    return int(score) if score is not None else None


def _listening(db: Session, track_id: uuid.UUID, viewer: User | None) -> dict[str, Any]:
    """The owner's counts for a track (server totals for system workflows)."""
    query = select(func.coalesce(func.sum(UserTrackStatistics.play_count), 0),
                   func.coalesce(func.sum(UserTrackStatistics.skip_count), 0),
                   func.coalesce(func.sum(UserTrackStatistics.total_listened_ms), 0),
                   func.max(UserTrackStatistics.last_played_at)).where(UserTrackStatistics.track_id == track_id)  # fmt: skip
    if viewer is not None:
        query = query.where(UserTrackStatistics.user_id == viewer.id)
    plays, skips, listened_ms, last = db.execute(query).one()
    return {"play_count": int(plays), "skip_count": int(skips), "listened_time": round(int(listened_ms) / 1000),
            "last_played": _iso(last)}  # fmt: skip


def _outcomes(db: Session, track_id: uuid.UUID, viewer: User | None) -> dict[str, Any]:
    """What became of the owner's plays of a track, as Sonara Insights counts it: None where nothing is known. System
    workflows have no history to ask."""
    from sonara.services.timemachine import history

    out: dict[str, Any] = dict.fromkeys(("skip_rate", "completion_rate", "first_played"))
    if viewer is None:
        return out
    scope, key = history.statistics_scope(db, viewer), f"t:{track_id}"
    row = history.recording_totals(db, scope, [key]).get(key)
    if row is None:
        return out
    if row.known_outcome:
        out["skip_rate"] = round(100 * row.skipped / row.known_outcome, 1)
    if row.known_plays:
        out["completion_rate"] = round(100 * row.completed / row.known_plays, 1)
    first = history.first_days(db, scope, [key]).get(key)
    out["first_played"] = first.isoformat() if first is not None else None
    return out


def _favorite(db: Session, entity_type: str, entity_id: uuid.UUID, viewer: User | None) -> bool:
    query = select(exists().where(Favorite.entity_type == entity_type, Favorite.entity_id == entity_id,
                                  *((Favorite.user_id == viewer.id,) if viewer is not None else ())))  # fmt: skip
    return bool(db.scalar(query))


def _rating(db: Session, track_id: uuid.UUID, viewer: User | None) -> float | None:
    if viewer is not None:
        rating = db.scalar(select(UserRating.rating).where(UserRating.user_id == viewer.id,
                                                           UserRating.track_id == track_id))  # fmt: skip
        return int(rating) if rating is not None else None
    average = db.scalar(select(func.avg(UserRating.rating)).where(UserRating.track_id == track_id))
    return round(float(average), 1) if average is not None else None


TOP_ARTISTS = 20
TOP_ARTIST_DAYS = 90


def top_artists(db: Session, viewer: User | None) -> set[uuid.UUID]:
    """The owner's 20 most played artists over 90 days (the whole server's for system workflows)."""

    def compute() -> set[uuid.UUID]:
        since = utcnow() - timedelta(days=TOP_ARTIST_DAYS)
        query = (select(TrackArtist.artist_id).join(ListeningEvent, ListeningEvent.track_id == TrackArtist.track_id)
                 .where(TrackArtist.role == "primary", ListeningEvent.counted.is_(True), ListeningEvent.started_at >= since)
                 .group_by(TrackArtist.artist_id).order_by(func.count().desc(), TrackArtist.artist_id).limit(TOP_ARTISTS))  # fmt: skip
        if viewer is not None:  # the owner's preference for imported history applies
            query = query.where(*imported_history.mine(db, viewer, "recommendations"))
        else:  # server-wide: imported history never drives automation
            query = query.where(imported_history.native_only())
        return set(db.scalars(query))

    return set(_memo(db, ("top_artists", viewer.id if viewer is not None else None), compute))


def _top_artist(db: Session, track: Track, viewer: User | None) -> bool:
    top = top_artists(db, viewer)
    return any(a.id in top for a in track.primary_artists)


# --- album and artist ------------------------------------------------------------------------------------------


def _visible_album(db: Session, album_id: uuid.UUID, viewer: User | None) -> bool:
    if viewer is None or not restrictions.of(viewer).active:
        return True
    tracks = db.scalars(select(Track).where(Track.album_id == album_id).limit(200))
    return any(_visible_track(t, viewer) for t in tracks)


@entity("album", keys=("album_id",))
def _album(db: Session, album_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    album = db.get(Album, album_id)
    if album is None or not _visible_album(db, album.id, viewer):
        return None
    count = int(db.scalar(select(func.count()).select_from(Track).where(Track.album_id == album.id,
                                                                        Track.available.is_(True))) or 0)  # fmt: skip
    from sonara.services.collections import flow as collections_flow

    complete, complete_source = collections_flow.album_complete(db, album)
    base = {
        "id": str(album.id), "title": album.title, "artist": album.album_artist.name if album.album_artist else None,
        "artist_id": str(album.album_artist_id), "year": album.release_year, "release_date": _iso(album.release_date),
        "album_type": album.album_type, "label": album.label, "compilation": album.compilation,
        "total_tracks": album.total_tracks, "track_count": count, "complete": complete,
        "complete_source": complete_source, "has_artwork": album.artwork_id is not None,
    }  # fmt: skip
    return LazyDict(base, {
        "genres": lambda: list(db.scalars(select(Genre.name).join(TrackGenre, TrackGenre.genre_id == Genre.id)
                                          .join(Track, Track.id == TrackGenre.track_id).where(Track.album_id == album.id)
                                          .group_by(Genre.name).order_by(func.count().desc(), Genre.name).limit(20))),
        "favorite": lambda: _favorite(db, "album", album.id, viewer),
        "monitored": lambda: collections_flow.album_monitored(db, album, viewer),
    })  # fmt: skip


@entity("artist", keys=("artist_id",))
def _artist(db: Session, artist_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    artist = db.get(Artist, artist_id)
    if artist is None:
        return None
    base = {"id": str(artist.id), "name": artist.name, "sort_name": artist.sort_name,
            "musicbrainz_id": _ref(artist.musicbrainz_id), "has_artwork": artist.artwork_id is not None}  # fmt: skip

    def play_count() -> int:
        query = (select(func.coalesce(func.sum(UserTrackStatistics.play_count), 0))
                 .join(TrackArtist, TrackArtist.track_id == UserTrackStatistics.track_id)
                 .where(TrackArtist.artist_id == artist.id, TrackArtist.role == "primary"))  # fmt: skip
        if viewer is not None:
            query = query.where(UserTrackStatistics.user_id == viewer.id)
        return int(db.scalar(query) or 0)

    def followed() -> bool:  # Phase 37: following (``followed``) is apart from monitoring
        query = select(exists().where(FollowedArtist.artist_id == artist.id, FollowedArtist.followed.is_(True),
                                      *((FollowedArtist.user_id == viewer.id,) if viewer is not None else ())))  # fmt: skip
        return bool(db.scalar(query))

    return LazyDict(base, {
        "track_count": lambda: int(db.scalar(select(func.count(func.distinct(TrackArtist.track_id)))
                                             .join(Track, Track.id == TrackArtist.track_id)
                                             .where(TrackArtist.artist_id == artist.id, Track.available.is_(True))) or 0),
        "album_count": lambda: int(db.scalar(select(func.count()).select_from(Album)
                                             .where(Album.album_artist_id == artist.id)) or 0),
        "followed": followed,
        "monitored": lambda: _artist_monitored(db, artist.id, viewer),
        "favorite": lambda: _favorite(db, "artist", artist.id, viewer),
        "play_count": play_count,
    })  # fmt: skip


def _artist_monitored(db: Session, artist_id: uuid.UUID, viewer: User | None) -> bool:
    from sonara.services.collections import flow as collections_flow

    return collections_flow.artist_monitored(db, artist_id, viewer)


# --- playlist, download, device, subscription ------------------------------------------------------------------


@entity("playlist", keys=("playlist_id",))
def _playlist(db: Session, playlist_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.services.playlists import can_view

    playlist = db.get(Playlist, playlist_id)
    if playlist is None or (viewer is not None and not can_view(db, playlist, viewer)):
        return None
    owner = playlist.owner
    return {
        "id": str(playlist.id), "name": playlist.name, "description": playlist.description,
        "owner": {"id": str(owner.id), "name": owner.display_name} if owner is not None else None,
        "kind": playlist.kind, "smart": playlist.kind == "smart", "track_count": playlist.entry_count,
        "duration": round(playlist.duration_ms / 1000), "visibility": playlist.visibility,
        "collaborative": playlist.collaborative, "folder_id": _ref(playlist.folder_id),
        "created_at": _iso(playlist.created_at), "updated_at": _iso(playlist.updated_at),
    }  # fmt: skip


def _person(db: Session, user_id: uuid.UUID | None) -> dict[str, Any] | None:
    user = db.get(User, user_id) if user_id is not None else None
    return {"id": str(user.id), "name": user.display_name} if user is not None else None


@entity("download", keys=("job_id", "download_id"))
def _download(db: Session, job_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    job = db.get(DownloadJob, job_id)
    if job is None or (viewer is not None and not viewer.has_permission("acquisition.request")):
        return None
    return {
        "id": str(job.id), "state": job.state, "provider": job.provider, "media": job.media, "title": job.title,
        "artist": job.artist, "uploader": job.uploader, "source_url": job.source_url, "failure_kind": job.failure_kind,
        "message": job.message, "attempts": job.attempts, "max_attempts": job.max_attempts, "priority": job.priority,
        "progress": job.progress, "requested_by": _person(db, job.requested_by_id), "track_id": _ref(job.result_track_id),
        "created_at": _iso(job.created_at), "started_at": _iso(job.started_at), "finished_at": _iso(job.finished_at),
    }  # fmt: skip


@entity("device", keys=("device_id",))
def _device(db: Session, device_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    device = db.get(Device, device_id)
    if device is None or (viewer is not None and device.user_id != viewer.id):
        return None
    base = {"id": str(device.id), "name": device.name, "type": device.device_type, "client": device.client_name,
            "client_version": device.client_version, "last_active_at": _iso(device.last_active_at)}  # fmt: skip

    def online() -> bool:
        from sonara.services import connect

        try:
            return device.id in connect.online_ids(device.user_id, [device.id])
        except Exception:
            return False

    def active() -> bool:
        from sonara.services import connect

        return connect.active_device(device.user_id) == device.id

    return LazyDict(base, {"online": online, "active": active})


@entity("subscription", keys=("subscription_id",))
def _subscription(db: Session, subscription_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    sub = db.get(SourceSubscription, subscription_id)
    if sub is None or (viewer is not None and sub.owner_id != viewer.id):
        return None
    base = {
        "id": str(sub.id), "name": sub.name, "provider": sub.provider, "source_kind": sub.source_kind,
        "source_url": sub.source_url, "mode": sub.mode, "acquisition_mode": sub.acquisition_mode,
        "schedule": sub.schedule, "enabled": sub.enabled, "playlist_id": _ref(sub.playlist_id),
        "last_sync_at": _iso(sub.last_sync_at), "last_success_at": _iso(sub.last_success_at),
        "last_error": sub.last_error,
    }  # fmt: skip
    return LazyDict(base, {"entries": lambda: int(db.scalar(select(func.count()).select_from(SubscriptionEntry).where(
        SubscriptionEntry.subscription_id == sub.id, SubscriptionEntry.removed_at.is_(None))) or 0)})  # fmt: skip


# --- user and library folder -----------------------------------------------------------------------------------


@entity("user", keys=("user_id",))
def _user(db: Session, user_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    user = db.get(User, user_id)
    if user is None or user.kind != "person":
        return None
    out: dict[str, Any] = {"id": str(user.id), "name": user.display_name, "username": user.username}
    if viewer is None or viewer.id == user.id or viewer.has_permission("users.manage"):
        out["roles"] = user.role_codes
        out["permissions"] = sorted(user.permission_codes)
        out["active"] = user.is_active
        out["created_at"] = _iso(user.created_at)
    return out


@entity("library", keys=("root_id", "library_id", "library_root_id"), label="Library folder")
def _library(db: Session, root_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    root = db.get(LibraryRoot, root_id)
    if root is None:
        return None
    if viewer is not None:
        rules = restrictions.of(viewer)
        if rules.library_root_ids and root.id not in rules.library_root_ids:
            return None
    files = db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.library_root_id == root.id))
    base: dict[str, Any] = {"id": str(root.id), "name": root.name, "read_only": root.read_only, "managed": root.managed,
                            "enabled": root.enabled, "files": int(files or 0),
                            "last_scan_completed_at": _iso(root.last_scan_completed_at)}  # fmt: skip
    if viewer is None or viewer.has_permission("library.manage"):
        base["path"] = root.path
    base["remote"] = root.path.startswith("storage://")
    usage = _once(lambda: _remote_space(db, root) if base["remote"] else _disk(root.path))
    return LazyDict(base, {"free_bytes": lambda: usage()[0], "total_bytes": lambda: usage()[1]})


def _remote_space(db: Session, root: LibraryRoot) -> tuple[int | None, int | None]:
    """A remote library (Phase 31): what's left of its location's quota, and the quota (None: no quota)."""
    from sonara.services.storage import media

    location = media.root_location(db, root)
    return media.free_bytes(db, root), int(location.quota_bytes) if location.quota_bytes else None


def _disk(path: str) -> tuple[int | None, int | None]:
    from sonara.core.paths import directory_health

    health = directory_health(Path(path))
    return health.free_bytes, health.total_bytes


# --- Sonara Collections (Phase 35) -----------------------------------------------------------------------------


@entity("collection", keys=("collection_id",))
def _collection(db: Session, collection_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.services.collections import flow as collections_flow

    found = collections_flow.visible_collection(db, viewer, collection_id)
    return None if found is None else collections_flow.entity_values(db, found, viewer=viewer)


@entity("requirement", keys=("requirement_id",), label="Collection requirement")
def _requirement(db: Session, requirement_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.services.collections import flow as collections_flow

    found = collections_flow.visible_requirement(db, viewer, requirement_id)
    return None if found is None else collections_flow.requirement_values(db, found)


# --- Sonara Quality (Phase 36) ---------------------------------------------------------------------------------


@entity("quality_candidate", keys=("candidate_id",), label="Quality upgrade candidate")
def _quality_candidate(db: Session, candidate_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.models import QualityUpgradeCandidate
    from sonara.services.quality import flow as quality_flow

    found = db.get(QualityUpgradeCandidate, candidate_id)
    if found is None or not quality_flow.visible_to(db, viewer, found.track_id):
        return None
    return quality_flow.candidate_values(found)


@entity("quality_backup", keys=("backup_id",), label="Audio backup")
def _quality_backup(db: Session, backup_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.models import AudioBackup
    from sonara.services.quality import backups
    from sonara.services.quality import flow as quality_flow

    found = db.get(AudioBackup, backup_id)
    if found is None or not quality_flow.visible_to(db, viewer, found.track_id):
        return None
    return quality_flow.backup_values(found, locations=viewer is None or backups.sees_locations(viewer))


@entity("quality_job", keys=("quality_job_id",), label="Quality job")
def _quality_job(db: Session, job_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.models import QualityJob
    from sonara.services.quality import flow as quality_flow

    found = db.get(QualityJob, job_id)
    if found is None or not quality_flow.visible_to(db, viewer, found.track_id):
        return None
    return quality_flow.job_values(found)


@entity("missing_recording", keys=("missing_recording_id",), label="Missing recording")
def _missing_recording(db: Session, missing_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.services.collections import flow as collections_flow

    found = collections_flow.visible_missing(db, viewer, missing_id)
    return None if found is None else collections_flow.missing_values(db, found)


# --- Sonara Watch (Phase 37) -----------------------------------------------------------------------------------


@entity("release", keys=("release_group_id",), label="Release")
def _release(db: Session, release_group_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """A release group of the shared catalog (Watch's releases), for people with ``collections.use`` whose content
    restrictions let them see it (``watch/releases.may_see``, as the release routes): dates keep their precision and
    confidence (a month or a year is never shown as a day)."""
    from sonara.models import ReleaseGroup
    from sonara.models.watch import LIFECYCLES_UPCOMING
    from sonara.services.watch import profiles as watch_profiles
    from sonara.services.watch import releases as watch_releases

    group = db.get(ReleaseGroup, release_group_id)
    if group is None:
        return None
    if viewer is not None and (
        not viewer.has_permission("collections.use") or not watch_releases.may_see(db, viewer, group)
    ):
        return None
    base = {
        "id": str(group.id), "title": group.title, "artist": group.artist_name,
        "artist_id": str(group.artist_id) if group.artist_id else None,
        "musicbrainz_artist_id": _ref(group.musicbrainz_artist_id),
        "musicbrainz_release_group_id": _ref(group.musicbrainz_release_group_id),
        "type": watch_profiles.release_word(group.primary_type, group.secondary_types),
        "types": [group.primary_type or "other", *(group.secondary_types or [])],
        "release_date": group.first_release_date, "date_precision": group.date_precision,
        "date_confidence": group.date_confidence, "lifecycle": group.lifecycle,
        "upcoming": group.lifecycle in LIFECYCLES_UPCOMING, "available": group.lifecycle in ("released", "available"),
        "confirmed": group.lifecycle != "unconfirmed" and group.date_confidence in ("official", "catalog"),
        "genres": list(group.genres or []), "announced_at": _iso(group.announced_at),
        "released_at": _iso(group.released_at),
    }  # fmt: skip
    return LazyDict(base, {
        "days_until": lambda: _days_until(db, group, viewer),
        "followed": lambda: _release_followed(db, group, viewer),
        "monitored": lambda: _release_monitored(db, group, viewer),
        "in_library": lambda: bool(db.scalar(select(exists().where(
            ReleaseEdition.release_group_id == group.id, ReleaseEdition.album_id.isnot(None))))),
    })  # fmt: skip


def _days_until(db: Session, group: Any, viewer: User | None) -> int | None:
    """Days from today (where the owner is; UTC for system workflows) to a release's day; None unless the date is a
    day (a month or year precision has no day to count to)."""
    from datetime import date

    from sonara.services.watch import clock

    if group.date_precision != "day" or not group.first_release_date or len(group.first_release_date) != 10:
        return None
    try:
        day = date.fromisoformat(group.first_release_date)
    except ValueError:
        return None
    return (day - clock.today_for(db, viewer)).days


def _followers(group: Any) -> Any:
    clauses = []
    if group.artist_id is not None:
        clauses.append(FollowedArtist.artist_id == group.artist_id)
    if group.musicbrainz_artist_id is not None:
        clauses.append(FollowedArtist.musicbrainz_artist_id == group.musicbrainz_artist_id)
    return or_(*clauses) if clauses else None


def _release_followed(db: Session, group: Any, viewer: User | None) -> bool:
    """Whether the owner follows the release's artist (system workflows: anyone does)."""
    who = _followers(group)
    if who is None:
        return False
    return bool(db.scalar(select(exists().where(who, FollowedArtist.followed.is_(True),
                                                *((FollowedArtist.user_id == viewer.id,) if viewer is not None else ())))))  # fmt: skip


def _release_monitored(db: Session, group: Any, viewer: User | None) -> bool:
    """Whether the owner monitors the release: its artist, or a monitored release collection of theirs covers it."""
    from sonara.models import Collection
    from sonara.services.collections import access

    who = _followers(group)
    if who is not None and db.scalar(select(exists().where(who, FollowedArtist.monitoring != "disabled",
                                                           *((FollowedArtist.user_id == viewer.id,) if viewer is not None else ())))):  # fmt: skip
        return True
    return bool(db.scalar(select(exists().where(
        Collection.release_group_id == group.id, Collection.kind.in_(("release", "release_group")),
        Collection.monitoring != "disabled", Collection.state == "active",
        *((access.visible(viewer),) if viewer is not None else ())))))  # fmt: skip


@entity("monitoring_target", keys=("target_id",), label="Monitoring target")
def _monitoring_target(db: Session, target_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """One person's monitoring target (a label, composition, credit, channel, feed, search or module target): only
    its owner (and system workflows) see it."""
    from sonara.models import MonitoringTarget

    target = db.get(MonitoringTarget, target_id)
    if target is None or (viewer is not None and target.user_id != viewer.id):
        return None
    return {"id": str(target.id), "kind": target.kind, "name": target.name, "state": target.state,
            "paused": target.state == "paused", "monitoring": target.monitoring,
            "acquisition_mode": target.acquisition_mode, "priority": target.priority,
            "profile_id": str(target.profile_id) if target.profile_id else None,
            "artist_id": str(target.artist_id) if target.artist_id else None,
            "composition_id": str(target.composition_id) if target.composition_id else None,
            "last_matched_at": _iso(target.last_matched_at)}  # fmt: skip


@entity("migration", keys=("migration_job_id",), label="Migration")
def _migration(db: Session, job_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """A migration job (Phase 38): its owner, migration managers and system workflows see it."""
    from sonara.services.migrate import flow as migrate_flow

    job = migrate_flow.job_for(db, viewer, job_id)
    return None if job is None else migrate_flow.job_values(db, job)


@entity("blend", keys=("blend_id",), label="Blend")
def _blend(db: Session, blend_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """A Blend (Phase 42): only the people in it see it, never system workflows."""
    from sonara.services.blend import flow as blend_flow

    return blend_flow.blend_values(db, blend_id, viewer)


def _blend_track_of(db: Session, data: Mapping[str, Any], viewer: User | None) -> dict[str, Any] | None:
    from sonara.services.blend import flow as blend_flow

    return blend_flow.track_of_event(db, data, viewer)


@entity("blend_track", keys=("discovery_id", "suggestion_id"), label="Blend track",
        together=("blend_id", "recording_key"), from_data=_blend_track_of)  # fmt: skip
def _blend_track(db: Session, row_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """A discovery or a suggestion of a Blend, or a track named by its Blend and recording key."""
    from sonara.services.blend import flow as blend_flow

    return blend_flow.track_values(db, row_id, viewer)


@entity("genre", keys=("genre_id",))
def _genre(db: Session, genre_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    from sonara.services.insights import flow as insights_flow

    return insights_flow.genre_values(db, genre_id)


@entity("previous_artist", keys=("previous_artist_id",), label="Previous artist")
def _previous_artist(db: Session, artist_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    return _artist(db, artist_id, viewer)


@entity("report", keys=("run_id",), label="Report", outputs=True, private=True)
def _report(db: Session, run_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """A report of Sonara Insights (Phase 43) with its numbers, when the viewer may open it."""
    from sonara.services.insights import flow as insights_flow

    return insights_flow.run_values(db, run_id, viewer)
