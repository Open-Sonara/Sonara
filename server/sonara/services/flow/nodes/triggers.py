"""Trigger nodes: one ``trigger.<event>`` per hook event, plus ``trigger.schedule``, ``trigger.manual`` and
``trigger.webhook``.

Event triggers are generated from ``HOOK_EVENTS`` (``services/modules/manifest.py``). :data:`EVENTS` describes
each one for the editor: label, group, payload keys and their types. An event without a description still gets a
trigger (labelled from its name). Payload keys naming an entity (``track_id``) also produce the entity's fields
(``track.title`` …), because ``trigger.track`` resolves from ``track_id``; ``user`` events also produce ``user_id``
and the person's fields. To describe a new event::

    describe_event("album.added", "New album added", "Library", {"album_id": "text", "title": "text"},
                   "An album appeared in the library for the first time.")

and add it to ``HOOK_EVENTS`` with an emission point (``hooks.emit(db, "album.added", {...})``). Groups follow the
specification: Library, Acquisition, Playback, User, System (and Collections, Phase 35; Quality, Phase 36). ``resolves=False`` keeps
entity fields out of ``produces`` when the ids name something already gone (``track.removed``).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sonara.services.blend import registry as blend_registry
from sonara.services.flow.entities import ENTITIES, KEYS, named_together
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Port, Produced, register
from sonara.services.insights import registry as insights_registry
from sonara.services.modules.manifest import HOOK_EVENTS
from sonara.services.timemachine import registry as timemachine_registry
from sonara.services.vault import registry as vault_registry
from sonara.services.visualizer import registry as visualizer_registry
from sonara.services.watch import collaborations

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import User
    from sonara.services.flow.runtime import RunContext


@dataclass(frozen=True, slots=True)
class EventInfo:
    label: str
    group: str
    payload: dict[str, str]
    description: str = ""
    resolves: bool = True  # False: the ids name things that are gone (a removed track), so no entity fields


EVENTS: dict[str, EventInfo] = {}

# The fields each entity offers for autocomplete (``trigger.<kind>.<path>``): (path, type, label).
ENTITY_PRODUCES: dict[str, tuple[tuple[str, str, str], ...]] = {
    "track": (("id", "text", "id"), ("title", "text", "title"), ("artist", "text", "artist"),
              ("artists", "list", "artists"), ("album", "text", "album"), ("album_id", "text", "album id"),
              ("genres", "list", "genres"), ("genre", "text", "genre"), ("subgenres", "list", "subgenres"),
              ("genre_family", "list", "genres and parent genres"), ("moods", "list", "moods"),
              ("activities", "list", "activities"), ("languages", "list", "languages"), ("tags", "list", "tags"),
              ("version_types", "list", "recording versions"), ("duration", "duration", "duration"),
              ("year", "number", "year"), ("explicit", "boolean", "explicit"), ("bpm", "number", "BPM"),
              ("key", "text", "musical key"), ("camelot", "text", "Camelot key"), ("energy", "number", "energy (0 to 1)"),
              ("danceability", "number", "danceability (0 to 1)"), ("loudness", "number", "loudness (LUFS)"),
              ("codec", "text", "codec"),
              ("bitrate", "number", "bitrate (kbps)"), ("sample_rate", "number", "sample rate (Hz)"),
              ("bit_depth", "number", "bit depth"), ("file_size", "bytes", "file size"),
              ("audio_quality", "text", "audio quality"), ("exists_locally", "boolean", "exists locally"),
              ("is_version", "boolean", "is an alternative version"),
              ("original_exists", "boolean", "original exists"), ("original_track_id", "text", "original's id"),
              ("composition_id", "text", "song (composition) id"),
              ("composition_versions", "number", "versions of its song"),
              ("relationship_confidence", "number", "relationship confidence (%)"),
              ("related_available", "boolean", "a related recording is available"),
              ("has_music_video", "boolean", "has a music video"), ("has_duplicates", "boolean", "has duplicates"),
              ("album_complete", "boolean", "album complete"), ("playlist_ids", "list", "playlists"),
              ("missing_metadata", "list", "missing metadata"),
              ("fingerprint_confidence", "number", "fingerprint confidence (%)"),
              ("metadata_confidence", "number", "metadata confidence (%)"), ("play_count", "number", "play count"),
              ("skip_count", "number", "skip count"), ("last_played", "date", "last played"),
              ("listened_time", "duration", "listening duration"), ("favorite", "boolean", "favorite"),
              ("rating", "number", "rating"), ("top_artist", "boolean", "frequently played artist"),
              ("library.name", "text", "library"), ("library_root_id", "text", "library id"),
              ("added_at", "date", "added"), ("storage_locations", "list", "storage locations"),
              ("cached", "boolean", "cached locally"), ("has_verified_replica", "boolean", "verified copy elsewhere"),
              ("has_cloud_replica", "boolean", "copy on cloud storage"),
              ("has_optimized_variant", "boolean", "streaming-optimized variant"),
              ("collection_ids", "list", "collections it belongs to"),
              # Phase 36 (Sonara Quality)
              ("quality_tier", "text", "quality tier"), ("quality_tier_kind", "text", "quality tier kind"),
              ("quality_compliance", "text", "quality profile compliance"),
              ("temporary_fallback", "boolean", "temporary quality fallback"),
              ("fallback_accepted", "boolean", "fallback accepted permanently"),
              ("quality_upgrade_available", "boolean", "quality upgrade available"),
              ("quality_monitoring", "text", "quality monitoring"), ("quality_watched", "boolean", "on the watchlist"),
              ("quality_profile_id", "text", "quality profile id"), ("integrity_status", "text", "integrity"),
              ("authenticity", "text", "lossless authenticity"), ("verified_lossless", "boolean", "verified lossless"),
              ("effective_bit_depth", "number", "effective bit depth"),
              ("has_verified_backup", "boolean", "verified backup of a replaced asset")),
    "album": (("id", "text", "id"), ("title", "text", "title"), ("artist", "text", "artist"),
              ("year", "number", "year"), ("album_type", "text", "type"), ("total_tracks", "number", "total tracks"),
              ("track_count", "number", "tracks in the library"), ("complete", "boolean", "complete"),
              ("complete_source", "text", "how completeness was counted"), ("monitored", "boolean", "monitored"),
              ("genres", "list", "genres"), ("has_artwork", "boolean", "has artwork")),
    "artist": (("id", "text", "id"), ("name", "text", "name"), ("track_count", "number", "tracks"),
               ("album_count", "number", "albums"), ("followed", "boolean", "followed"),
               ("monitored", "boolean", "monitored"), ("play_count", "number", "play count")),
    "playlist": (("id", "text", "id"), ("name", "text", "name"), ("owner.name", "text", "owner"),
                 ("track_count", "number", "tracks"), ("smart", "boolean", "smart"),
                 ("visibility", "text", "visibility"), ("duration", "duration", "duration")),
    "download": (("id", "text", "id"), ("state", "text", "state"), ("provider", "text", "provider"),
                 ("title", "text", "title"), ("artist", "text", "artist"), ("source_url", "text", "source"),
                 ("failure_kind", "text", "failure"), ("message", "text", "message"),
                 ("requested_by.name", "text", "requested by"), ("track_id", "text", "track id")),
    "device": (("id", "text", "id"), ("name", "text", "name"), ("type", "text", "type"),
               ("online", "boolean", "online"), ("active", "boolean", "active")),
    "subscription": (("id", "text", "id"), ("name", "text", "name"), ("provider", "text", "provider"),
                     ("source_url", "text", "source"), ("playlist_id", "text", "playlist id"),
                     ("last_error", "text", "last error")),
    "user": (("id", "text", "id"), ("name", "text", "name"), ("username", "text", "username"),
             ("roles", "list", "roles"), ("permissions", "list", "permissions")),
    "library": (("id", "text", "id"), ("name", "text", "name"), ("files", "number", "files"),
                ("free_bytes", "bytes", "free space"), ("read_only", "boolean", "read-only")),
    # Phase 35 (Sonara Collections)
    "collection": (("id", "text", "id"), ("name", "text", "name"), ("kind", "text", "kind"),
                   ("scope", "text", "visibility"), ("state", "text", "state"), ("monitored", "boolean", "monitored"),
                   ("monitoring", "text", "monitoring mode"), ("acquisition_mode", "text", "acquisition mode"),
                   ("completion", "number", "completeness (%)"), ("complete", "boolean", "complete"),
                   ("eligible", "number", "recordings needed"), ("satisfied", "number", "recordings owned"),
                   ("missing", "number", "missing recordings"), ("unverified", "number", "recordings to verify"),
                   ("replication", "number", "replication (%)"), ("profile", "text", "profile"),
                   ("artist_id", "text", "artist id"), ("album_id", "text", "album id"),
                   ("preferred_edition_available", "boolean", "preferred edition available"),
                   ("acquisition_allowed", "boolean", "limits permit acquisition")),
    "requirement": (("id", "text", "id"), ("title", "text", "title"), ("artist", "text", "artist"),
                    ("release", "text", "release"), ("state", "text", "state"),
                    ("satisfaction", "text", "satisfied by"), ("missing", "boolean", "missing"),
                    ("track_id", "text", "track id"), ("missing_recording_id", "text", "missing recording id"),
                    ("match_confidence", "number", "match confidence (%)"),
                    ("allowed_versions", "list", "allowed versions")),
    "missing_recording": (("id", "text", "id"), ("title", "text", "title"), ("artist", "text", "artist"),
                          ("release", "text", "release"), ("status", "text", "status"),
                          ("priority", "number", "priority"), ("required_version", "text", "version"),
                          ("track_id", "text", "track id"), ("download_job_id", "text", "download id")),
    # Phase 36 (Sonara Quality): ``services/quality/flow.py`` candidate_values, backup_values, job_values
    "quality_candidate": (("id", "text", "id"), ("track_id", "text", "track id"), ("state", "text", "state"),
                          ("source", "text", "source"), ("provider", "text", "provider"), ("title", "text", "title"),
                          ("codec", "text", "codec (claimed)"), ("lossless", "boolean", "lossless (claimed)"),
                          ("bitrate_kbps", "number", "bitrate (kbps, claimed)"),
                          ("eligible", "boolean", "an improvement"), ("requires_approval", "boolean", "needs approval"),
                          ("tier_steps", "number", "tiers better"),
                          ("rejected_permanently", "boolean", "rejected permanently"), ("created_at", "date", "found")),
    "quality_backup": (("id", "text", "id"), ("track_id", "text", "track id"),
                       ("audio_file_id", "text", "audio file id"), ("state", "text", "state"),
                       ("protection", "text", "protection"), ("reason", "text", "reason"),
                       ("location_name", "text", "location"), ("size_bytes", "bytes", "size"),
                       ("original_tier", "text", "original tier"), ("verify_ok", "boolean", "verified"),
                       ("verified_at", "date", "last verified"), ("retain_until", "date", "kept until"),
                       ("created_at", "date", "made")),
    "quality_job": (("id", "text", "id"), ("kind", "text", "kind"), ("state", "text", "state"),
                    ("step", "text", "step"), ("waiting_for", "text", "waiting for"), ("track_id", "text", "track id"),
                    ("candidate_id", "text", "candidate id"), ("error", "text", "error"),
                    ("created_at", "date", "started"), ("finished_at", "date", "finished")),
    # Phase 37 (Sonara Watch): ``flow/entities.py`` release and monitoring_target
    "release": (("id", "text", "id"), ("title", "text", "title"), ("artist", "text", "artist"),
                ("artist_id", "text", "artist id"), ("type", "text", "type"), ("types", "list", "types"),
                ("release_date", "text", "date (as precise as known)"), ("date_precision", "text", "date precision"),
                ("date_confidence", "text", "date confidence"), ("lifecycle", "text", "lifecycle"),
                ("upcoming", "boolean", "upcoming"), ("available", "boolean", "out"),
                ("confirmed", "boolean", "confirmed"), ("days_until", "number", "days until release"),
                ("followed", "boolean", "artist followed"), ("monitored", "boolean", "monitored"),
                ("in_library", "boolean", "in the library"), ("genres", "list", "genres")),
    "monitoring_target": (("id", "text", "id"), ("kind", "text", "kind"), ("name", "text", "name"),
                          ("state", "text", "state"), ("paused", "boolean", "paused"),
                          ("acquisition_mode", "text", "acquisition mode"), ("priority", "number", "priority")),
    # Phase 38 (Sonara Migration): ``flow/entities.py`` migration (``services/migrate/flow.py``)
    "migration": (("id", "text", "id"), ("kind", "text", "kind"), ("state", "text", "state"), ("step", "text", "step"),
                  ("adapter", "text", "source type"), ("source_name", "text", "source"), ("mode", "text", "mode"),
                  ("media_mode", "text", "media mode"), ("approved", "boolean", "approved"),
                  ("automation_policy", "text", "automation policy"), ("records", "number", "records found"),
                  ("imported", "number", "imported"), ("matched", "number", "matched"),
                  ("skipped", "number", "skipped"), ("failed", "number", "failed"),
                  ("review_items", "number", "items to review"), ("match_rate", "number", "matched (%)"),
                  ("rollback_available", "boolean", "can be rolled back"),
                  ("followup_pending", "boolean", "follow-up automation not reviewed"),
                  ("storage_permits", "boolean", "storage quota permits it"),
                  ("finished_at", "date", "finished")),
    # Phase 42 (Sonara Blend): ``services/blend/flow.py`` (counts, never who)
    "blend": (("id", "text", "id"), ("name", "text", "name"), ("type", "text", "type"), ("status", "text", "status"),
              ("open", "boolean", "open"), ("mode", "text", "mode"), ("weighting", "text", "weighting"),
              ("role", "text", "your role"), ("participants", "number", "participants"),
              ("guests", "number", "guests"), ("viewers", "number", "viewers"), ("tracks", "number", "tracks"),
              ("outdated", "boolean", "playlist out of date"), ("failed", "text", "why the last playlist failed"),
              ("compatibility", "number", "musical compatibility (0-100)"),
              ("last_generated_at", "date", "last playlist"), ("expires_at", "date", "ends"),
              ("days_left", "number", "days left")),
    "blend_track": (("id", "text", "id"), ("recording_key", "text", "recording key"),
                    ("title", "text", "title"), ("artist", "text", "artist"), ("track_id", "text", "track id"),
                    ("discovery_id", "text", "discovery id"), ("participants", "number", "participants who may vote"),
                    ("likes", "number", "likes"), ("dislikes", "number", "dislikes"),
                    ("all_liked", "boolean", "liked by everyone"), ("state", "text", "voting result"),
                    ("available", "boolean", "can be played"), ("in_playlist", "boolean", "in the playlist"),
                    ("discovery_status", "text", "discovery status"),
                    ("missing_recording_id", "text", "missing recording id"),
                    ("quality_compliance", "text", "quality profile compliance")),
    # Phase 43 (Sonara Insights): ``services/insights/flow.py``
    "genre": (("id", "text", "id"), ("name", "text", "name"), ("family", "text", "family")),
    "previous_artist": (("id", "text", "id"), ("name", "text", "name"), ("play_count", "number", "play count")),
    "report": (("title", "text", "name"), ("status", "text", "status"), ("warnings", "number", "parts not counted"),
               ("from", "date", "first day"), ("to", "date", "last day"), ("currency", "text", "currency"),
               ("url", "text", "page"), ("widgets", "object", "numbers (report.<widget>.<metric>)")),
}  # fmt: skip


def describe_event(
    event_type: str, label: str, group: str, payload: dict[str, str], description: str = "", *,
    resolves: bool = True,
) -> None:  # fmt: skip
    """Describe ``event_type`` for the editor (its trigger node is generated by :func:`register_event_triggers`)."""
    EVENTS[event_type] = EventInfo(label, group, payload, description, resolves)


T, N, B, D, L, BY = "text", "number", "boolean", "date", "list", "bytes"
# What every playback.started/completed/skipped says (client, source and continues only when known, Phase 43): the
# client's kind (web, desktop, subsonic), what started the track (mix, radio, autoplay…), the play it goes on with, and
# the person's device when the player says which one it is (Phase 44: device_type is browser, desktop, mobile, tv …)
PLAY = {"track_id": T, "event_id": T, "started_at": D, "duration_ms": N, "played_ms": N, "client": T, "source": T,
        "continues": T, "network": T, "device_id": T, "device_type": T}  # fmt: skip
LIBRARY, ACQUISITION, PLAYBACK, USER, SYSTEM = "Library", "Acquisition", "Playback", "User", "System"
COLLECTIONS = "Collections"  # Phase 35
QUALITY = "Quality"  # Phase 36
WATCH = "Watch"  # Phase 37
MIGRATION = "Migration"  # Phase 38
VAULT = "Vault"  # Phase 40
TIME_MACHINE = "Time Machine"  # Phase 41
BLEND = "Blend"  # Phase 42
INSIGHTS = "Insights"  # Phase 43
VISUALIZER = "Visualizer"  # Phase 44
# the roles a credit watch can follow (watch.collaborations.ROLES), so the collaboration trigger never lists fewer
_CREDIT_ROLES = ", ".join(collaborations.ROLES[:-1]) + f" or {collaborations.ROLES[-1]}"

for _event, _label, _group, _payload, _description in (
    # Library
    ("track.discovered", "Track discovered", LIBRARY, {"track_id": T, "file": T},
     "A library scan found a new file and made a track for it."),
    ("track.imported", "Track imported", LIBRARY, {"track_id": T, "source": T, "job_id": T},
     "A track arrived through the Inbox (source inbox) or a download (source download)."),
    ("track.removed", "Track removed", LIBRARY, {"track_id": T, "title": T, "reason": T, "merged_into": T},
     "A track left the library: its files are gone (reason files_gone), its import was undone (import_undone) or "
     "it was merged into another track (merged, with merged_into). It no longer exists: only its id and title are "
     "known."),
    ("track.identification_requested", "Track identification requested", LIBRARY, {"track_id": T, "reason": T},
     "A track was queued for audio recognition."),
    ("track.identified", "Track identified", LIBRARY,
     {"track_id": T, "recording_id": T, "score": N, "providers": L, "automatic": B},
     "Audio recognition identified a track and its details were applied (score 0-100; automatic is false when "
     "someone chose the match)."),
    ("track.identification_failed", "Track identification failed", LIBRARY,
     {"track_id": T, "outcome": T, "best_score": N, "providers": L},
     "Audio recognition found no match (outcome no_match) or couldn't be done (failed)."),
    ("track.metadata_updated", "Metadata updated", LIBRARY, {"track_id": T, "source": T, "fields": L},
     "A track's details changed: edited by someone (source user), undone (undo), filled in by MusicBrainz "
     "(musicbrainz) or by recognition (recognition). An album or artist edit counts for each of its tracks."),
    ("track.genre_assigned", "Genre assigned", LIBRARY, {"track_id": T, "genres": L, "genre_ids": L, "source": T},
     "A track gained genres: from its tags or providers (source automatic) or chosen by someone (user)."),
    ("track.analysis_completed", "Audio analysis completed", LIBRARY, {"track_id": T, "bpm": N, "key": T},
     "Sonara's audio analysis measured a track (tempo, key, loudness…)."),
    ("track.duplicate_detected", "Duplicate detected", LIBRARY,
     {"group_id": T, "kind": T, "tier": T, "duplicate_class": T, "confidence": N, "track_ids": L},
     "The duplicate finder grouped tracks that look like copies of each other."),
    ("track.file_missing", "Missing file detected", LIBRARY,
     {"track_id": T, "audio_file_id": T, "file": T, "root_id": T},
     "A library scan no longer found a track's file (moved or deleted outside Sonara)."),
    ("track.original_missing", "Original recording missing", LIBRARY,
     {"track_id": T, "original_title": T, "original_artist": T, "version_types": L},
     "A recording turned out to be an alternative version (cover, remix, nightcore…) whose original isn't in the "
     "library."),
    ("track.alternative_discovered", "Alternative recording discovered", LIBRARY,
     {"track_id": T, "kind": T, "original_track_id": T, "composition_id": T, "status": T, "confidence": N,
      "origin": T, "method": T},
     "A recording was linked to another recording of the same song: made from it (kind derived_from, with "
     "original_track_id) or performing the same composition (recording_of). Status suggested or confirmed."),
    ("track.alternative_imported", "Alternative recording imported", LIBRARY,
     {"track_id": T, "version_types": L, "main_type": T, "source": T},
     "A recording that just arrived (source download, inbox or scan) turned out to be an alternative version "
     "(cover, remix, nightcore…): version detection gave it a version type other than original. Fires once per "
     "recording, after detection (Track imported fires before detection has run)."),
    ("track.original_discovered", "Original recording discovered", LIBRARY,
     {"track_id": T, "candidate.title": T, "candidate.artist": T, "candidate.provider": T,
      "candidate.external_id": T, "candidate.recording_id": T, "confidence": N, "resolved": B,
      "original_track_id": T},
     "Original-recording discovery found a candidate for a version's original on a music service (resolved false), "
     "or the original arrived in the library and was linked (resolved true, with original_track_id)."),
    ("track.alternative_version_discovered", "New alternative version discovered", LIBRARY,
     {"track_id": T, "candidate.title": T, "candidate.artist": T, "candidate.provider": T,
      "candidate.external_id": T, "version_types": L, "confidence": N},
     "Reverse discovery found another version (cover, remix, nightcore…) of a recording in the library on a music "
     "service for the first time; track_id is the original in the library."),
    ("track.relationship_established", "Recording relationship established", LIBRARY,
     {"track_id": T, "relationship_id": T, "kind": T, "composition_id": T, "related_track_id": T,
      "original_track_id": T, "confidence": N, "origin": T, "method": T, "how": T},
     "A recording relationship became confirmed: someone confirmed a suggestion (how confirmed), recordings were "
     "linked by hand or by a workflow (linked), or detection was sure enough to confirm it (automatic)."),
    ("track.relationship_review_requested", "Recording relationship needs review", LIBRARY,
     {"track_id": T, "subject": T, "relationship_id": T, "kind": T, "composition_id": T, "related_track_id": T,
      "original_track_id": T, "confidence": N, "version_type": T},
     "Something waits in the versions review queue: a suggested relationship (subject relationship) or a "
     "suggested version type (subject version_type, with version_type)."),
    ("album.added", "New album added", LIBRARY, {"album_id": T, "title": T, "artist_id": T},
     "An album appeared in the library for the first time."),
    ("artist.added", "New artist added", LIBRARY, {"artist_id": T, "name": T},
     "An artist appeared in the library for the first time."),
    ("library.scan_requested", "Library scan started", LIBRARY, {"scan_id": T, "root_id": T, "kind": T},
     "A library scan was requested."),
    ("library.scan_completed", "Library scan completed", LIBRARY, {"scan_id": T, "added": N, "missing": N},
     "A library scan finished."),
    # Acquisition
    ("download.requested", "Download requested", ACQUISITION,
     {"job_id": T, "provider": T, "state": T, "media": T, "title": T, "artist": T},
     "Someone (or something) asked for a download from an authorized source."),
    ("download.started", "Download started", ACQUISITION,
     {"job_id": T, "provider": T, "media": T, "title": T, "artist": T, "attempt": N},
     "A worker started a download (again, after a retry: attempt counts)."),
    ("download.completed", "Download completed", ACQUISITION, {"job_id": T, "track_id": T},
     "A download finished and its track is in the library."),
    ("download.failed", "Download failed", ACQUISITION,
     {"job_id": T, "provider": T, "media": T, "title": T, "artist": T, "failure_kind": T, "message": T,
      "attempts": N},
     "A download failed for good (after its retries)."),
    ("acquisition.approval_requested", "Acquisition approval requested", ACQUISITION,
     {"job_id": T, "provider": T, "media": T, "title": T, "artist": T, "requested_by_id": T},
     "A download waits for someone with acquisition.approve to approve it."),
    ("playlist.sync_completed", "Playlist synchronization completed", ACQUISITION,
     {"subscription_id": T, "added": N, "removed": N, "matched": N, "queued": N},
     "A monitored external playlist or channel finished syncing."),
    ("subscription.entry_added", "New external playlist entry", ACQUISITION,
     {"subscription_id": T, "playlist_id": T, "title": T, "artists": L, "album": T, "status": T, "track_id": T,
      "job_id": T, "url": T},
     "A sync found a new entry in a monitored external playlist (status matched, with track_id, when it's in the "
     "library; acquiring, with job_id, when it's being downloaded)."),
    ("source.discovered", "New authorized source discovered", ACQUISITION,
     {"wishlist_item_id": T, "title": T, "artists": L, "provider": T, "source_title": T, "channel": T, "url": T,
      "score": N, "related_track_id": T},
     "A search found an authorized source for something on your wishlist."),
    # Playback
    ("playback.started", "Track started", PLAYBACK, PLAY,
     "You started playing a track. Songs you played offline don't start this when they're reported later."),
    ("playback.completed", "Track completed", PLAYBACK, {**PLAY, "counted": B, "completed": B, "skipped": B},
     "A track you were playing ended: counted says whether it was a play, completed whether you heard it to the end, "
     "skipped whether you skipped it. A song that went on on another device ends once, there."),
    ("playback.skipped", "Track skipped", PLAYBACK, PLAY,
     "You skipped a track (it stopped before it counted as a play)."),
    ("playback.paused", "Track paused", PLAYBACK, {"track_id": T, "device_id": T, "position_ms": N},
     "You paused playback (reported by a Sonara Connect device)."),
    ("playback.queue_finished", "Queue finished", PLAYBACK,
     {"track_id": T, "tracks": N, "context_type": T, "context_id": T},
     "The last track of your play queue played to the end (with repeat off)."),
    ("playback.device_changed", "Playback device changed", PLAYBACK,
     {"track_id": T, "device_id": T, "previous_device_id": T, "position_ms": N},
     "Playback moved to another of your devices."),
    ("listening.milestone", "Listening milestone reached", PLAYBACK, {"kind": T, "value": N, "track_id": T},
     "A track's play count reached 10, 25, 50, 100, 250, 500 or 1000 (kind track_plays), or your total listening "
     "time reached 1, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000 or 10000 hours (kind listening_hours). Each "
     "fires once, when it's crossed."),
    # User
    ("track.liked", "Track liked", USER, {"track_id": T}, "You added a track to your Liked Songs."),
    ("track.disliked", "Track disliked", USER, {"track_id": T, "via": T},
     "You marked a track “Don't recommend” (Sonara's dislike: it stays in the library but leaves your "
     "recommendations)."),
    ("playlist.created", "Playlist created", USER, {"playlist_id": T, "name": T}, "You created a playlist."),
    ("playlist.updated", "Playlist changed", USER, {"playlist_id": T, "version": N, "entry_count": N},
     "One of your playlists changed."),
    ("playlist.track_added", "Track added to playlist", USER,
     {"playlist_id": T, "track_id": T, "entry_id": T, "added_by_id": T},
     "A track was added to one of your playlists (by you or a collaborator: added_by_id)."),
    ("artist.followed", "Artist followed", USER, {"artist_id": T, "name": T, "provider": T},
     "You followed an artist for new releases."),
    ("user.created", "User registered", USER, {"user_id": T, "username": T}, "A new account was created."),
    ("user.preference_changed", "User preference changed", USER, {"area": T, "changed": L},
     "You changed settings: area general (theme, quality, time zone…), account (listening history), discovery, "
     "versions or videos; changed lists their names (never their values)."),
    ("discovery.requested", "Discovery mixes generated", USER, {"mixes": N}, "Your discovery mixes were made."),
    ("rewind.generated", "Rewind generated", USER, {"period": T}, "A Rewind of your listening was made."),
    ("notification.created", "Notification created", USER,
     {"notification_id": T, "category": T, "title": T, "body": T}, "You got a notification."),
    # System
    ("system.started", "Sonara started", SYSTEM, {"version": T}, "The Sonara server started."),
    ("maintenance.completed", "Scheduled maintenance completed", SYSTEM, {"task": T, "status": T, "error": T},
     "A scheduled maintenance task (backup, disk check, update check, session cleanup…) finished: status "
     "succeeded or failed."),
    ("storage.threshold_reached", "Storage threshold reached", SYSTEM,
     {"location": T, "free_bytes": BY, "total_bytes": BY, "threshold_bytes": BY, "free_percent": N},
     "A storage location (Data, Downloads, Music) fell below its low-space threshold (5 % free, or 5 GB). Fires "
     "when it becomes low, not on every check."),
    ("backup.completed", "Backup completed", SYSTEM, {"backup_id": T, "kind": T, "filename": T, "size_bytes": BY},
     "A backup finished."),
    ("integration.unavailable", "Integration unavailable", SYSTEM,
     {"integration": T, "name": T, "kind": T, "detail": T},
     "A module (kind module) stopped answering its health check, or a music service's requests started failing "
     "(kind provider). Fires when it becomes unavailable, not on every check."),
    ("module.installed", "Module installed", SYSTEM, {"module_id": T, "name": T, "version": T, "source": T,
                                                      "status": T},
     "A module was registered (it starts switched off)."),
    ("module.updated", "Module updated", SYSTEM,
     {"module_id": T, "name": T, "version": T, "previous_version": T, "source": T}, "A module moved to another version."),
    ("job.failed", "Background job failed", SYSTEM, {"task": T, "error": T},
     "A background task failed (at most once per task every ten minutes; Sonara Flow's own tasks never count)."),
    # Sonara Storage (Phase 31)
    ("storage.quota_exceeded", "Storage location full", SYSTEM,
     {"location.id": T, "location.name": T, "used_bytes": BY, "quota_bytes": BY},
     "A storage location reached its quota (when its usage is refreshed, or an upload would go over). Fires once "
     "per crossing, again after it went back under."),
    ("storage.provider_unavailable", "Storage provider unavailable", SYSTEM,
     {"location.id": T, "location.name": T, "location.kind": T, "location.flavor": T, "error": T, "since": D},
     "A storage location stopped answering (or the module behind it was switched off or paused) and Sonara stopped "
     "sending it requests for now. Files stored there stay in the library and show as unavailable. Fires when it "
     "becomes unavailable, not on every failed request."),
    ("storage.provider_recovered", "Storage provider recovered", SYSTEM,
     {"location.id": T, "location.name": T, "location.kind": T, "location.flavor": T, "unavailable_for_s": "duration"},
     "A storage location that was unavailable answers again (unavailable_for_s: how long it was away)."),
    ("storage.cache_threshold_reached", "Storage cache almost full", SYSTEM,
     {"used_bytes": BY, "max_bytes": BY, "percent": N, "free_bytes": BY},
     "The local cache of remote music passed 90 % of its size, or the disk went below the cache's minimum free "
     "space. Fires once per crossing."),
    ("storage.replication_completed", "Replication finished", SYSTEM,
     {"job.id": T, "job.name": T, "location.id": T, "location.name": T, "items_done": N, "items_failed": N,
      "bytes": BY, "collection_id": T},
     "A replication job finished copying files to another storage location. collection_id names the collection "
     "it was asked for (Sonara Collections), when it was."),
    ("storage.migration_completed", "Migration finished", SYSTEM,
     {"job.id": T, "job.name": T, "destination.id": T, "destination.name": T, "state": T, "items_done": N,
      "items_failed": N, "bytes": BY},
     "A migration job finished moving files to another storage location (state completed, completed_with_errors "
     "or failed). Tracks keep their ids, playlists and history."),
    ("storage.integrity_failed", "Integrity check failed", SYSTEM,
     {"asset_type": T, "asset_id": T, "track_id": T, "location.id": T, "location.name": T, "result": T, "detail": T},
     "A stored copy of a file didn't match its checksum (result mismatch), was missing (missing) or couldn't be "
     "checked (error)."),
    # Phase 34 (transfer metering and budgets)
    ("storage.bandwidth_threshold_reached", "Bandwidth threshold reached", SYSTEM,
     {"scope": T, "scope_id": T, "period": T, "percent": N, "used_bytes": BY, "limit_bytes": BY},
     "Transfer passed a percentage of a transfer allowance Sonara reports on (scope installation, provider, location "
     "or user; period day, week, month or billing), or a location's daily download limit. Fires once per crossing."),
    ("storage.request_threshold_reached", "Storage request threshold reached", SYSTEM,
     {"scope": T, "scope_id": T, "period": T, "percent": N, "requests": N, "limit": N},
     "Storage requests passed a percentage of a request allowance. Fires once per crossing."),
    ("storage.budget_threshold_reached", "Estimated budget threshold reached", SYSTEM,
     {"scope": T, "scope_id": T, "percent": N, "estimated_cost": N, "allowance": N, "currency": T},
     "The estimated cost of the installation or a provider passed a percentage of its allowance this billing "
     "period. An estimate, not the provider's bill. Fires once per crossing."),
    ("storage.cache_hit_rate_low", "Cache hit rate below threshold", SYSTEM,
     {"rate": N, "threshold": N, "period_days": N},
     "The cache of remote music answered fewer lookups than the floor set in the budget settings. At most once a "
     "day."),
    ("storage.billing_period_reset", "Billing period reset", SYSTEM,
     {"provider_id": T, "period_start": D, "period_end": D},
     "A new billing period started for the installation (provider_id empty) or a provider."),
    ("storage.abnormal_usage_detected", "Abnormal usage detected", SYSTEM,
     {"user_id": T, "indicators": L, "score": N, "actions": L},
     "Someone's media requests looked unusual (indicators such as rapid requests across the library or many "
     "parallel streams) and Sonara took the configured actions. One unusual event never bans anyone."),
    ("storage.user_quota_exhausted", "User quota exhausted", SYSTEM,
     {"user_id": T, "scope": T, "period": T, "limit_bytes": BY, "actions": L},
     "Someone used up a transfer allowance; the configured fallback actions apply (local copies, lower quality, no "
     "prefetching…)."),
    ("storage.variant_generated", "Streaming variant made", SYSTEM,
     {"track_id": T, "audio_file_id": T, "profile": T, "location_id": T},
     "A stored streaming variant (a reusable transcode, such as Opus 128 kbps for remote playback) was made for a "
     "track's file. location_id is empty when it's kept on this server."),
    # Phase 35 (Sonara Collections)
    ("collection.created", "Collection created", COLLECTIONS,
     {"collection_id": T, "name": T, "kind": T, "scope": T, "origin": T},
     "A collection was created: by you, from a template or an import, by a workflow or by automatic enrollment "
     "(origin). System collections reach only system workflows."),
    ("collection.updated", "Collection changed", COLLECTIONS, {"collection_id": T, "name": T, "changed": L},
     "A collection's definition changed (changed lists the fields: name, definition, monitoring, profile…), or it "
     "was paused, resumed or restored."),
    ("collection.completed", "Collection completed", COLLECTIONS,
     {"collection_id": T, "name": T, "kind": T, "eligible": N, "satisfied": N},
     "Every eligible requirement of a collection is satisfied by a verified recording in the library. Fires when it "
     "becomes complete, not on every check; never for a collection without eligible requirements."),
    ("collection.incomplete", "Collection became incomplete", COLLECTIONS,
     {"collection_id": T, "name": T, "kind": T, "eligible": N, "satisfied": N, "missing": N},
     "A complete collection gained requirements it doesn't satisfy (a new release, a changed rule). An unavailable "
     "file or storage location never makes a collection incomplete."),
    ("collection.archived", "Collection archived", COLLECTIONS, {"collection_id": T, "name": T},
     "A collection was archived: monitoring stops and nothing is acquired for it. Its recordings stay."),
    ("collection.threshold_reached", "Collection threshold reached", COLLECTIONS,
     {"collection_id": T, "name": T, "measure": T, "value": N, "threshold": N},
     "A collection's completeness passed a percentage (measure ownership, playable, quality, replication or "
     "videos; value and threshold in %). Fires once per crossing."),
    ("collection.quota_reached", "Collection limit reached", COLLECTIONS,
     {"collection_id": T, "limit": T, "scope": T, "value": N, "maximum": N},
     "A limit stopped collection work for now (limit such as daily_acquisitions, storage_gb or requirements; scope "
     "server, user or collection). Deferred work waits until the limit allows it again."),
    ("collection.requirement_discovered", "Collection requirements discovered", COLLECTIONS,
     {"collection_id": T, "count": N, "requirement_ids": L, "source": T},
     "A collection gained requirements (source catalog, user, rule, import, module or flow). One event per collection "
     "and run: requirement_ids holds at most 100 of them."),
    ("collection.requirement_satisfied", "Collection requirement satisfied", COLLECTIONS,
     {"collection_id": T, "requirement_id": T, "track_id": T, "job_id": T, "missing_recording_id": T, "count": N},
     "A requirement is satisfied by a verified recording in the library (job_id when a download brought it). When "
     "many are satisfied at once (after a scan), one event carries their count and no requirement or track id."),
    ("collection.requirement_unavailable", "Collection requirement unavailable", COLLECTIONS,
     {"collection_id": T, "requirement_id": T, "missing_recording_id": T, "title": T, "artist": T, "reason": T},
     "Repeated searches found no authorized source for a missing recording (reason no_source), or it isn't "
     "released yet (not_released). A provider outage never counts."),
    ("collection.review_required", "Collection needs review", COLLECTIONS,
     {"collection_id": T, "count": N, "kind": T},
     "Something in a collection waits for a decision: recording matches (kind match), acquisition candidates "
     "(candidate), an imported definition (import) or acquisitions (acquisition)."),
    ("artist.monitoring_enabled", "Artist monitoring started", COLLECTIONS,
     {"artist_id": T, "name": T, "mode": T, "followed_artist_id": T, "profile_id": T},
     "You started monitoring an artist (mode existing, future, full, studio, selected, completionist, custom or "
     "manual), or changed the mode."),
    ("artist.monitoring_disabled", "Artist monitoring stopped", COLLECTIONS,
     {"artist_id": T, "name": T, "followed_artist_id": T, "previous_mode": T},
     "You stopped monitoring an artist (unfollowing doesn't stop monitoring). Their music stays in the library."),
    ("artist.discography_updated", "Artist discography updated", COLLECTIONS,
     {"artist_id": T, "name": T, "musicbrainz_artist_id": T, "release_groups": N, "new_release_groups": N,
      "provider": T},
     "A monitored artist's catalog was refreshed: release_groups counts what the catalog lists, new_release_groups "
     "what's new since the last refresh. A refresh that failed never fires this."),
    ("release.discovered", "New release discovered", COLLECTIONS,
     {"release_group_id": T, "title": T, "artist_id": T, "artist": T, "release_type": T, "release_date": D,
      "upcoming": B, "provider": T},
     "A catalog refresh found a release of a monitored artist that Sonara didn't know (upcoming true when it's "
     "announced but not out yet: it isn't treated as available)."),
    ("release.edition_discovered", "New edition discovered", COLLECTIONS,
     {"release_group_id": T, "edition_id": T, "title": T, "edition_label": T, "country": T, "release_date": D},
     "A catalog refresh found another edition (deluxe, regional, remastered…) of a known release."),
    ("album.completed", "Album completed", COLLECTIONS,
     {"album_id": T, "title": T, "artist_id": T, "expected": N, "owned": N, "edition_id": T},
     "Every track of an album's edition is in the library (verified against its catalog tracklist). Fires when it "
     "becomes complete, not on every check."),
    ("album.incomplete", "Album became incomplete", COLLECTIONS,
     {"album_id": T, "title": T, "artist_id": T, "expected": N, "owned": N, "missing": N, "edition_id": T},
     "A complete album lost a recording (it was removed from the library) or its tracklist gained one. An "
     "unavailable file never counts."),
    ("album.liked", "Album liked", USER, {"album_id": T}, "You added an album to your favorites."),
    ("artist.liked", "Artist liked", USER, {"artist_id": T}, "You added an artist to your favorites."),
    # Phase 36 (Sonara Quality). Quality job ids are quality_job_id (job_id names a download). Bulk runs send one
    # event with count and at most 100 ids (track_ids, backup_ids) and no single track_id.
    ("quality.analysis_completed", "Audio analysis completed", QUALITY,
     {"track_id": T, "audio_file_id": T, "quality_job_id": T, "authenticity": T, "lossless": B, "count": N,
      "track_ids": L},
     "Sonara measured an audio file (loudness, peaks, spectrum, effective bit depth…). authenticity is the verdict "
     "(no_indicators, possible_lossy_origin, likely_lossy_origin, confirmed_by_source or not_assessable). A scan "
     "sends one event with count and track_ids."),
    ("quality.analysis_failed", "Audio analysis failed", QUALITY,
     {"track_id": T, "audio_file_id": T, "quality_job_id": T, "reason": T, "count": N, "track_ids": L},
     "An audio file couldn't be analysed (reason such as undecodable or unsupported). A storage outage never "
     "counts: the analysis waits and tries again."),
    ("quality.integrity_failed", "Audio integrity check failed", QUALITY,
     {"track_id": T, "audio_file_id": T, "level": T, "failure": T, "trigger": T, "quality_job_id": T, "count": N,
      "track_ids": L},
     "Verification found a damaged audio file (failure such as decode_errors, truncated, audio_md5_mismatch; level "
     "container, partial_decode, full_decode or comprehensive). A scan sends one event with count and track_ids "
     "(failure only when every file failed the same way). A file that couldn't be read because storage was "
     "unavailable never counts. Byte checksums of storage copies are Storage's own event."),
    ("quality.suspected_transcode", "Suspected transcode found", QUALITY,
     {"track_id": T, "audio_file_id": T, "verdict": T, "confidence": N, "codec": T, "count": N, "track_ids": L},
     "Analysis suggests a lossless file came from a lossy source (verdict likely_lossy_origin; confidence in %). A "
     "scan sends one event with count and track_ids. A heuristic: nothing is changed or deleted because of it."),
    ("quality.profile_violation", "Recording below its quality profile", QUALITY,
     {"track_id": T, "profile_id": T, "compliance": T, "previous_compliance": T, "tier_key": T, "count": N,
      "track_ids": L},
     "A recording's best asset no longer meets the minimum of its quality profile (compliance below_minimum). Fires "
     "when it becomes so, not on every check."),
    ("quality.target_achieved", "Quality target reached", QUALITY,
     {"track_id": T, "profile_id": T, "tier_key": T, "audio_file_id": T},
     "A recording reached the quality its profile wants (its preferred tier); monitoring for it stops."),
    ("quality.fallback_accepted", "Quality fallback accepted", QUALITY,
     {"track_id": T, "audio_file_id": T, "tier_key": T, "permanent": B},
     "Someone accepted a recording's lower-quality asset (permanent: stop looking for better; otherwise keep it as a "
     "temporary fallback while monitoring continues)."),
    ("quality.fallback_available", "Quality fallback available", QUALITY,
     {"track_id": T, "candidate_id": T, "tier_key": T, "tier_kind": T},
     "Nothing at the preferred quality was found, but an acceptable or temporary alternative was (tier_kind "
     "acceptable or temporary; from any source). Sent instead of Quality upgrade available, at most once per search "
     "for a recording (for its best alternative)."),
    ("quality.upgrade_available", "Quality upgrade available", QUALITY,
     {"track_id": T, "candidate_id": T, "source": T, "provider": T, "tier_key": T, "current_tier_key": T,
      "requires_approval": B},
     "A better asset of a recording was found (source provider, inbox, library, duplicate or module). One that's only "
     "acceptable or temporary sends Quality fallback available instead, unless a preferred one is open for the "
     "recording. Qualities from providers are what they claim until the file is downloaded and measured."),
    ("quality.approval_required", "Quality upgrade needs approval", QUALITY,
     {"track_id": T, "candidate_id": T, "quality_job_id": T, "reason": T},
     "An upgrade waits for a person (reason such as mastering_unknown, low_confidence, profile or "
     "ask_before_fallback)."),
    ("quality.upgrade_started", "Quality upgrade started", QUALITY,
     {"track_id": T, "candidate_id": T, "quality_job_id": T, "strategy": T, "automatic": B},
     "Sonara started replacing or adding an asset (strategy keep_both, replace_with_backup …)."),
    ("quality.upgrade_completed", "Quality upgrade completed", QUALITY,
     {"track_id": T, "candidate_id": T, "quality_job_id": T, "audio_file_id": T, "previous_audio_file_id": T,
      "strategy": T, "tier_key": T, "previous_tier_key": T, "verified": B, "promoted": B},
     "A verified better asset was added to a recording (the track, its likes, playlists and history stay). promoted "
     "is true when it's now the preferred one, false when it was kept beside the current one (keep both, never "
     "replace, another mastering). Upgrades never fire track.imported."),
    ("quality.upgrade_failed", "Quality upgrade failed", QUALITY,
     {"track_id": T, "candidate_id": T, "quality_job_id": T, "step": T, "reason": T},
     "An upgrade stopped (step where it stopped; reason). The current asset and everything linked to it stay "
     "exactly as they were."),
    ("quality.preferred_changed", "Preferred asset changed", QUALITY,
     {"track_id": T, "audio_file_id": T, "previous_audio_file_id": T, "reason": T},
     "The asset a recording plays changed (reason upgrade, manual or rollback)."),
    ("quality.backup_created", "Audio backup created", QUALITY,
     {"backup_id": T, "track_id": T, "audio_file_id": T, "location_id": T, "size_bytes": BY},
     "A replaced asset was copied to backup storage and its checksum verified."),
    ("quality.backup_failed", "Audio backup failed", QUALITY,
     {"backup_id": T, "track_id": T, "audio_file_id": T, "reason": T, "message": T},
     "A backup couldn't be made or verified; nothing that needed it was replaced. reason is checksum_mismatch, "
     "size_mismatch, missing, interrupted or location_unavailable for a copy that was made (backup_id), or "
     "no_backup_location or no_capacity when none could be made (no backup_id; what needs it waits; at most once a "
     "day per file). message says it in words."),
    ("quality.backup_expiring", "Audio backups expiring", QUALITY,
     {"count": N, "backup_ids": L, "expires_before": D},
     "Backups of replaced assets reach the end of their retention soon."),
    ("quality.backup_expired", "Audio backups expired or deleted", QUALITY,
     {"count": N, "backup_ids": L, "deleted": B, "reason": T},
     "Backups reached the end of their retention or were deleted. reason is expired (still kept: deleted false), "
     "automatic_cleanup (expired backups the automatic cleanup removed), cleanup (a cleanup someone confirmed, which "
     "may include backups that hadn't expired) or deleted (someone deleted a backup)."),
    ("quality.backup_quota_reached", "Audio backup quota reached", QUALITY,
     {"location_id": T, "used_bytes": BY, "quota_bytes": BY},
     "Backup storage is full: replacements that need a backup wait until there is room. At most once a day per "
     "backup location."),
    ("quality.rollback_completed", "Previous asset restored", QUALITY,
     {"track_id": T, "quality_job_id": T, "audio_file_id": T, "previous_audio_file_id": T, "backup_id": T},
     "A recording's previous asset was brought back from its backup and is preferred again."),
    # Phase 37 (Sonara Watch). Shared catalog events fire once however many people monitor the release; dates keep
    # their precision (YYYY, YYYY-MM or YYYY-MM-DD) and confidence (official, catalog, unconfirmed, conflicting).
    ("watch.release_date_changed", "Release date changed", WATCH,
     {"release_group_id": T, "title": T, "artist_id": T, "musicbrainz_artist_id": T, "old_date": T, "new_date": T,
      "old_precision": T, "new_precision": T, "confidence": T, "provider": T},
     "A catalog changed the expected date of a release (earlier, later or more precise). Both dates stay in the "
     "release's date history."),
    ("watch.release_delayed", "Release delayed", WATCH,
     {"release_group_id": T, "title": T, "artist_id": T, "musicbrainz_artist_id": T, "old_date": T, "new_date": T,
      "old_precision": T, "new_precision": T, "confidence": T, "provider": T},
     "A release's expected date moved later."),
    ("watch.release_cancelled", "Release cancelled or withdrawn", WATCH,
     {"release_group_id": T, "title": T, "artist_id": T, "musicbrainz_artist_id": T, "previous_lifecycle": T,
      "lifecycle": T, "provider": T},
     "A release was cancelled or withdrawn (lifecycle cancelled or withdrawn). Music already in the library stays."),
    ("watch.release_available", "Release out", WATCH,
     {"release_group_id": T, "title": T, "artist_id": T, "musicbrainz_artist_id": T, "lifecycle": T,
      "release_date": T, "date_precision": T, "provider": T},
     "A release became released (its day began) or available (a catalog lists its tracklist). A catalog listing "
     "isn't a download source: acquisition still searches authorized sources."),
    ("watch.catalog_changed", "Catalog changed", WATCH,
     {"change_event_id": T, "change_type": T, "subject_kind": T, "field": T, "release_group_id": T,
      "edition_id": T, "artist_id": T, "musicbrainz_artist_id": T, "provider": T, "confidence": T,
      "is_new_release": B},
     "Something changed in the catalog of what people monitor: an addition, update, removal, correction, an "
     "announcement from a feed (confidence unconfirmed), or a newly found older release (is_new_release false)."),
    ("watch.collaboration_discovered", "Collaboration discovered", WATCH,
     {"change_event_id": T, "artist_id": T, "musicbrainz_artist_id": T, "collaborator_musicbrainz_artist_id": T,
      "collaborator": T, "role": T, "release_group_id": T, "title": T},
     "An artist whose credits someone watches appears on another artist's release in one of the roles watched; "
     f"role is {_CREDIT_ROLES}. Compilations aren't collaborations."),
    ("watch.music_video_discovered", "Music video discovered", WATCH,
     {"change_event_id": T, "music_video_id": T, "artist_id": T, "track_id": T, "kind": T, "title": T,
      "provider": T},
     "A music video of a monitored artist or watched channel was found (videos have no reliable release dates: "
     "they're dated when found)."),
    ("watch.monitoring_failed", "Monitoring check failed", WATCH,
     {"provider": T, "reference_kind": T, "reference_id": T, "failures": N, "error_code": T, "next_attempt_at": D},
     "A provider kept failing for something monitored; Sonara keeps the last verified state and tries again later."),
    ("watch.quota_reached", "Monitoring budget reached", WATCH,
     {"quota": T, "provider": T, "limit": N, "used": N, "deferred": N, "resets_at": D},
     "A monitoring budget ran out (a provider's daily requests, the catalog total, discoveries per refresh): the "
     "rest waits for the next run. At most once a day per budget."),
    ("watch.monitoring_paused", "Your monitoring paused", WATCH,
     {"followed_artist_id": T, "target_id": T, "artist_id": T, "musicbrainz_artist_id": T, "name": T, "reason": T},
     "You paused monitoring an artist or target (reason person), or it was paused because you're over the server's "
     "limit (reason cap). Nothing was removed."),
    ("watch.monitoring_resumed", "Your monitoring resumed", WATCH,
     {"followed_artist_id": T, "target_id": T, "artist_id": T, "musicbrainz_artist_id": T, "name": T},
     "Monitoring of an artist or target you paused (or that was over the limit) runs again."),
    ("watch.release_approaching", "Release coming up", WATCH,
     {"release_group_id": T, "reminder_id": T, "title": T, "artist_id": T, "release_date": T,
      "date_precision": T, "days_before": N},
     "One of your release reminders is due (days_before days ahead; only releases with a day date get these)."),
    ("watch.release_due", "Release day", WATCH,
     {"release_group_id": T, "reminder_id": T, "title": T, "artist_id": T, "release_date": T},
     "A release you're reminded of comes out today where you are."),
    ("watch.discovery_matched", "Discovery search match", WATCH,
     {"target_id": T, "target_kind": T, "item_key": T, "release_group_id": T, "external_recording_id": T,
      "music_video_id": T, "title": T, "confidence": N},
     "One of your monitoring targets (a discovery search, a label, a composition…) found something new for you."),
    ("watch.playlist_changed", "External playlist changed", WATCH,
     {"subscription_id": T, "playlist_id": T, "sync_run_id": T, "added": N, "removed": N, "reordered": N,
      "metadata_changed": N, "replaced": N, "newly_available": N},
     "An external playlist you watch changed. Removals there never delete your music."),
    # Phase 38 (Sonara Migration): one event per job step, never one per record (records_imported is batched). They
    # are about the person who owns the migration. A workflow can react to a migration but never approve one.
    ("migration.created", "Migration created", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "plan_id": T, "adapter": T, "kind": T},
     "A migration job was created from a plan (kind import or sync; adapter is the source type, such as subsonic, "
     "plex or spotify_export). Rollbacks send migration.rollback_started instead, and exports no migration event."),
    ("migration.preview_completed", "Migration preview ready", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "records": N, "matched": N, "unmatched": N,
      "conflicts": N, "unsupported": N, "destructive": N, "expires_at": D},
     "The dry run of a migration finished and waits for approval (nothing was written). destructive counts the "
     "proposed operations that replace or remove something; the preview expires at expires_at."),
    ("migration.approved", "Migration approved", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "approved_by_id": T, "automation_policy": T},
     "A migration's preview was approved, by a person or, for a scheduled sync or a sync the owner's own workflow "
     "asked for, as its owner under that standing approval (automation_policy says how automations treat its "
     "imported data: suppress, defer, allow_selected or allow_all)."),
    ("migration.started", "Migration started", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "kind": T},
     "An approved migration began writing to Sonara."),
    ("migration.stage_completed", "Migration stage finished", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "category": T, "stage": T, "state": T,
      "imported": N, "matched": N, "skipped": N, "failed": N, "review": N},
     "One category of a migration (playlists, history, media…) finished a stage (fetch, match, apply, media or "
     "verify); state is completed, completed_with_errors, failed or skipped."),
    ("migration.records_imported", "Migration records imported", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "category": T, "stage": T, "count": N,
      "imported": N, "matched": N, "skipped": N, "failed": N},
     "A batch of records was handled (at most one event per batch of up to 1,000 records, never one per record)."),
    ("migration.match_required", "Migration needs review", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "review_items": N, "categories": L, "kinds": L},
     "A migration finished and left items for a person to decide in the review queue: review_items counts them, "
     "categories lists their categories (playlists, history…) and kinds what they are (unmatched_recording, "
     "ambiguous_listen, playlist_conflict, unsupported_smart_rule…)."),
    ("migration.paused", "Migration paused", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "reason": T},
     "A migration paused or started waiting (reason person: someone paused it; storage: Sonara Storage is copying "
     "or its job is paused; window: outside the transfer window; source: the source asked to wait, didn't answer or "
     "is being read by another migration; resources: other migrations or a library scan are running). It resumes "
     "from its last checkpoint. Limits send migration.quota_reached instead."),
    ("migration.resumed", "Migration resumed", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T},
     "A paused or waiting migration runs again from its last checkpoint."),
    ("migration.quota_reached", "Migration quota reached", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "quota": T},
     "A migration's file copies wait at a limit: quota is quota when the storage destination is full, budget when "
     "Sonara Storage's budget or a restriction on background work there holds them back. The rest waits and goes on "
     "by itself once the limit allows."),
    ("migration.completed", "Migration completed", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "kind": T, "imported": N, "matched": N,
      "skipped": N, "duplicates_prevented": N},
     "A migration finished with nothing failed and nothing left to review."),
    ("migration.partially_completed", "Migration partly completed", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "kind": T, "imported": N, "matched": N,
      "skipped": N, "failed": N, "review": N},
     "A migration finished, but some records failed or wait for review (the report lists them)."),
    ("migration.failed", "Migration failed", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "step": T, "error": T},
     "A migration stopped with an error. What it already imported stays (roll it back to remove it)."),
    ("migration.rollback_started", "Migration rollback started", MIGRATION,
     {"migration_job_id": T, "rollback_of_id": T, "migration_source_id": T},
     "Rolling back a migration began (rollback_of_id is the migration being undone)."),
    ("migration.rollback_completed", "Migration rolled back", MIGRATION,
     {"migration_job_id": T, "rollback_of_id": T, "migration_source_id": T, "removed": N, "restored": N, "kept": N,
      "review": N},
     "A migration was rolled back: what it created and nobody changed since was removed, earlier values restored; "
     "kept counts what stayed because it changed after the import or is used elsewhere. Source files are never "
     "touched."),
    ("migration.sync_completed", "Migration sync completed", MIGRATION,
     {"migration_job_id": T, "migration_source_id": T, "adapter": T, "imported": N, "updated": N,
      "removed_at_source": N},
     "An incremental sync from a source finished: imported counts what's new, updated what already existed in "
     "Sonara and took the source's changes, removed_at_source what disappeared at the source (Sonara keeps it)."),
):  # fmt: skip
    describe_event(_event, _label, _group, _payload, _description, resolves=_event != "track.removed")

# Phase 40 (Sonara Vault): the 16 vault.* events, described once in the Vault registry (payload keys and types)
for _vault_event in vault_registry.EVENTS.values():
    describe_event(
        _vault_event.name, _vault_event.label, VAULT, dict(_vault_event.payload), _vault_event.description
    )

# Phase 41 (Sonara Time Machine): the 10 timemachine.* events, described once in the Time Machine registry
for _tm_event in timemachine_registry.EVENTS.values():
    describe_event(
        _tm_event.name, _tm_event.label, TIME_MACHINE, dict(_tm_event.payload), _tm_event.description
    )

# Phase 42 (Sonara Blend): the 14 blend.* events, described once in the Blend registry
for _blend_event in blend_registry.EVENTS.values():
    describe_event(
        _blend_event.name, _blend_event.label, BLEND, dict(_blend_event.payload), _blend_event.description
    )

# Phase 43 (Sonara Insights): the 8 insights.* events, described once in the Insights registry
for _insights_event in insights_registry.EVENTS.values():
    describe_event(
        _insights_event.name,
        _insights_event.label,
        INSIGHTS,
        dict(_insights_event.payload),
        _insights_event.description,
    )


# Phase 44 (Sonara Visualizer): the 6 visualizer.* events, described once in the Visualizer's registry
for _visualizer_event in visualizer_registry.EVENTS.values():
    describe_event(
        _visualizer_event.name,
        _visualizer_event.label,
        VISUALIZER,
        dict(_visualizer_event.payload),
        _visualizer_event.description,
    )


def is_private(event_type: str) -> bool:
    """Whether an event says something about what a person listened to that only they may have: it starts personal
    workflows, not those of the whole server, nor one other people take part in."""
    event = insights_registry.EVENTS.get(event_type)
    return event is not None and event.listening


class EventTrigger(NodeType):
    """``trigger.<event>``: starts a run for each matching event (who receives which events: §7)."""

    category = "trigger"
    icon = "zap"
    idempotent = True
    dry_run = "safe"
    fields = (
        Field("filter", "Only when", "condition", expressions=False,
              help="Optional: events that don't match never start a run (nothing is recorded)."),
    )  # fmt: skip

    def __init__(self, event_type: str) -> None:
        info = EVENTS.get(event_type) or EventInfo(
            _humanize(event_type), event_type.split(".")[0].capitalize(), {}
        )
        self.event_type = event_type
        self.type = f"trigger.{event_type}"
        self.label = info.label
        self.group = info.group
        scope = HOOK_EVENTS.get(event_type, ("system", ""))[0]
        self.description = info.description or (
            f"When this happens in your own activity: {info.label.lower()}." if scope == "user"
            else f"When this happens in Sonara: {info.label.lower()}.")  # fmt: skip
        payload = dict(info.payload)
        if scope == "user":
            payload.setdefault(
                "user_id", "text"
            )  # the person it's about (always the owner, for personal workflows)
        self.produces = tuple(_produces(payload, resolves=info.resolves))
        if is_private(event_type):
            self.scopes = ("personal",)

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        if user is None or user.has_permission("flow.manage"):
            return True, None
        from sonara.services.hooks import person_permissions

        scope, _ = HOOK_EVENTS.get(self.event_type, ("system", "library:read"))
        missing = [p for p in person_permissions(self.event_type) if not user.has_permission(p)]
        if scope == "system" and missing:
            return False, f"Needs the permission {missing[0]} (or a system workflow)."
        return True, None

    def summarize(self, config: dict[str, Any]) -> str:
        return f"When: {self.label.lower()}" + (" (filtered)" if config.get("filter") else "")

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output=ctx.execution.trigger_data)


def _humanize(event_type: str) -> str:
    return event_type.replace(".", " ").replace("_", " ").capitalize()


def _produces(payload: dict[str, str], *, resolves: bool = True) -> list[Produced]:
    out: list[Produced] = []
    offered: set[str] = set()

    def offer(entity: str) -> None:
        if not resolves or entity in offered or entity not in ENTITIES:
            return
        offered.add(entity)
        for path, value_type, label in ENTITY_PRODUCES.get(entity, (("id", "text", "id"),)):
            out.append(Produced(f"{entity}.{path}", value_type, f"{ENTITIES[entity].label} {label}"))

    for key, kind in payload.items():
        out.append(Produced(key, kind, key.replace(".", " ").replace("_", " ").capitalize()))
        if key in KEYS:
            offer(KEYS[key])
    for entity in named_together(payload):
        offer(entity)
    out.append(Produced("event.id", "text", "Event id"))
    out.append(Produced("event.at", "date", "Event time"))
    return out


def register_event_triggers() -> None:
    """(Re)generate ``trigger.<event>`` for every event in ``HOOK_EVENTS``."""
    from sonara.services.flow.nodes import NODES

    for event_type in HOOK_EVENTS:
        trigger = EventTrigger(event_type)
        NODES[trigger.type] = trigger


register_event_triggers()


# --- schedule --------------------------------------------------------------------------------------------------

SCHEDULE_MODES = tuple(Option(v, label) for v, label in (
    ("interval", "Every few minutes"), ("hourly", "Hourly"), ("daily", "Daily"), ("weekly", "Weekly"),
    ("monthly", "Monthly"), ("quarterly", "Quarterly"), ("yearly", "Yearly"),
    ("once", "Once, at a date and time"), ("cron", "Custom (cron)")))  # fmt: skip
MONTHS_OF_QUARTER = tuple(Option(v, label) for v, label in (
    ("1", "First month (January, April, July, October)"), ("2", "Second month (February, May, August, November)"),
    ("3", "Third month (March, June, September, December)")))  # fmt: skip
MONTHS = tuple(Option(str(n), calendar.month_name[n]) for n in range(1, 13))
WEEKDAYS = tuple(Option(v, label) for v, label in (
    ("mon", "Monday"), ("tue", "Tuesday"), ("wed", "Wednesday"), ("thu", "Thursday"), ("fri", "Friday"),
    ("sat", "Saturday"), ("sun", "Sunday")))  # fmt: skip


class ScheduleTrigger(NodeType):
    type = "trigger.schedule"
    category = "trigger"
    group = "Schedule"
    label = "On a schedule"
    description = "Runs every few minutes, hourly, daily, weekly, monthly, quarterly, yearly, once, or on a cron " \
                  "schedule. After downtime, missed runs are caught up once."  # fmt: skip
    icon = "clock"
    idempotent = True
    dry_run = "safe"
    fields = (
        Field("mode", "Repeat", "select", required=True, default="daily", options=SCHEDULE_MODES, expressions=False),
        Field("every_minutes", "Every (minutes)", "number", default=60, min=1, max=10080, expressions=False,
              show_if={"field": "mode", "equals": "interval"}),
        Field("minute", "At minute", "number", default=0, min=0, max=59, expressions=False,
              show_if={"field": "mode", "equals": "hourly"}),
        Field("time", "At", "text", default="08:00", expressions=False, placeholder="08:00",
              help="Time of day (daily and longer), 24-hour HH:MM."),
        Field("days", "On", "multiselect", default=["mon"], options=WEEKDAYS, expressions=False,
              show_if={"field": "mode", "equals": "weekly"}),
        Field("month_of_quarter", "In its", "select", default="1", options=MONTHS_OF_QUARTER, expressions=False,
              show_if={"field": "mode", "equals": "quarterly"}),
        Field("month", "In", "select", default="1", options=MONTHS, expressions=False,
              show_if={"field": "mode", "equals": "yearly"}),
        Field("day_of_month", "Day of the month", "number", default=1, min=1, max=31, expressions=False,
              show_if={"field": "mode", "equals": ["monthly", "quarterly", "yearly"]},
              help="Days a month doesn't have (31) run on its last day."),
        Field("at", "At", "datetime", expressions=False, show_if={"field": "mode", "equals": "once"}),
        Field("cron", "Cron expression", "cron", expressions=False, show_if={"field": "mode", "equals": "cron"},
              placeholder="0 8 * * 1-5"),
        Field("timezone", "Time zone", "text", default="UTC", expressions=False, placeholder="Europe/Berlin"),
    )  # fmt: skip
    produces = (
        Produced("scheduled_for", "date", "Scheduled for"),
        Produced("fired_at", "date", "Started at"),
    )

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        from sonara.services.flow.schedule import problems

        return problems(config)

    def summarize(self, config: dict[str, Any]) -> str:
        from sonara.services.flow.schedule import describe

        return describe(config)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output=ctx.execution.trigger_data)


register(ScheduleTrigger())


# --- manual ----------------------------------------------------------------------------------------------------

MANUAL_ENTITIES = tuple(Option(v, label) for v, label in (
    ("none", "Nothing"), ("track", "A track"), ("album", "An album"), ("artist", "An artist"),
    ("playlist", "A playlist")))  # fmt: skip


class ManualTrigger(NodeType):
    type = "trigger.manual"
    category = "trigger"
    group = "Manual"
    label = "Run manually"
    description = "Runs when someone starts it: from the editor, a menu on a track, album, artist or playlist, or " \
                  "the API (POST /flow/workflows/{id}/run)."  # fmt: skip
    icon = "play"
    idempotent = True
    dry_run = "safe"
    fields = (
        Field("entity", "Runs on", "select", default="none", options=MANUAL_ENTITIES, expressions=False,
              help="What it's started on; that item is trigger.track (or album, artist, playlist)."),
    )  # fmt: skip
    produces = (
        Produced("entity_type", "text", "Item type"), Produced("entity_id", "text", "Item id"),
        Produced("input", "object", "Input"), Produced("started_by.name", "text", "Started by"),
        *(Produced(f"track.{p}", t, f"Track {label}") for p, t, label in ENTITY_PRODUCES["track"]),
    )  # fmt: skip

    def summarize(self, config: dict[str, Any]) -> str:
        entity = config.get("entity") or "none"
        return "Manually" if entity == "none" else f"Manually, on a {entity}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output=ctx.execution.trigger_data)


register(ManualTrigger())


# --- webhook ---------------------------------------------------------------------------------------------------


class WebhookTrigger(NodeType):
    type = "trigger.webhook"
    category = "trigger"
    group = "External"
    label = "Webhook received"
    description = "Runs when something posts JSON to this workflow's secret address (shown once after publishing). " \
                  "With a signing secret, requests must carry an HMAC-SHA256 signature."  # fmt: skip
    icon = "webhook"
    idempotent = True
    dry_run = "safe"
    outputs = (Port("out", "Received"),)
    fields = (
        Field("secret", "Signing secret", "text", expressions=False, secret=True,
              help="Optional. Requests must then send X-Sonara-Timestamp and X-Sonara-Signature: "
                   "sha256=HMAC-SHA256(secret, timestamp + '.' + body)."),
    )  # fmt: skip
    produces = (Produced("body", "object", "Body"), Produced("received_at", "date", "Received at"),
                Produced("headers.content_type", "text", "Content type"))  # fmt: skip

    def summarize(self, config: dict[str, Any]) -> str:
        return "Webhook" + (" (signed)" if config.get("secret") else "")

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output=ctx.execution.trigger_data)


register(WebhookTrigger())
