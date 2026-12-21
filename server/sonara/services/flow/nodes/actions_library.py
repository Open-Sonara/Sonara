"""Library actions: scans, recognition, fingerprints, analysis, enrichment, genres, moods, tags, metadata edits and
locks, organizing and moving files, the review queue and the Inbox quarantine.

Each action calls the service its API route calls, with ``ctx.db``. Metadata is written through the metadata
editor (``services/metadata/editor.py``), so an edit is a change set in the history (undoable there) and locks the
fields it changes, as edits in the editor do. **Locked fields are left alone**: an action that would change a
locked field skips it and says so in its output, unless its "Change locked fields" option is on (the workflow's
owner could change them in the editor too). Enrichment and recognition keep their own lock rules.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.models import AudioFile, InboxItem, LibraryRoot, Mood, Tag, Track, TrackRecognition
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes import _common as common

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import User
    from sonara.services.flow.runtime import RunContext

GROUP = "Library"
TRACK = common.TRACK
WHEN = (
    Option("now", "Now (the step waits for the answer)"),
    Option("queue", "Queue it for the background runner"),
)
KINDS = (Option("incremental", "Changed files only"), Option("full", "Every file again"))
CHANGE_LOCKED = Field(
    "change_locked", "Change locked fields", "boolean", default=False, expressions=False,
    help="Off: fields someone locked are left alone (the step reports them). On: change them anyway, as the "
         "editor would.",
)  # fmt: skip
CONFIRM = Field(
    "confirm_permanent", "I understand this moves the file", "boolean", default=False, expressions=False,
    help="Required: the file leaves its current folder. Nothing is deleted. Imported workflows have this off.",
)  # fmt: skip
EDITABLE = ("title", "artists", "featured_artists", "album", "album_artist", "track_number", "disc_number", "year",
            "explicit", "isrc", "composer", "languages")  # fmt: skip
LOCKABLE = ("title", "artists", "featured_artists", "album", "track_number", "disc_number", "year", "explicit",
            "isrc", "composer", "genres", "moods", "activities", "languages")  # fmt: skip
_LISTS = ("artists", "featured_artists", "languages")
_NUMBERS = ("track_number", "disc_number", "year")


def _audio(db: Session, track: Track) -> AudioFile:
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or audio.status != "present":
        raise StepError("not_found", "The track's audio file is not available.", retry=False)
    return audio


def _root(ctx: RunContext, value: Any) -> LibraryRoot:
    root_id = as_uuid(value)
    root = ctx.db.get(LibraryRoot, root_id) if root_id else None
    if root is None:
        raise StepError("not_found", "That library folder doesn't exist.", retry=False)
    return root


def _audit(ctx: RunContext, action: str, target_type: str, target_id: Any, details: dict[str, Any]) -> None:
    from sonara.services import audit

    audit.record(ctx.db, action, actor=ctx.owner, target_type=target_type, target_id=target_id,
                 details={**details, "workflow_id": str(ctx.workflow.id), "execution_id": str(ctx.execution.id)})  # fmt: skip


def _locked(ctx: RunContext, track: Track) -> set[str]:
    from sonara.services.metadata import history

    return history.locked_fields(ctx.db, "track", track.id)


def _edit(ctx: RunContext, track: Track, changes: dict[str, Any], *, lock: tuple[str, ...] = ()) -> None:
    from sonara.services.metadata import editor

    with common.service_errors():
        editor.edit_one(ctx.db, ctx.owner, track, changes, lock, ())


# --- scans -------------------------------------------------------------------------------------------------------


def _scan(ctx: RunContext, root: LibraryRoot | None, kind: str, sub_path: str | None) -> NodeResult:
    from sonara.services.library import scanner

    with common.service_errors():
        scan, created = scanner.request_scan(ctx.db, root_id=root.id if root else None, kind=kind,
                                             trigger="automation", sub_path=sub_path)  # fmt: skip
    if created:
        _audit(ctx, "library.scan", "library_scan", scan.id,
               {"kind": kind, "root_id": str(root.id) if root else None, "sub_path": scan.sub_path})  # fmt: skip
    return NodeResult(output={"scan_id": str(scan.id), "created": created, "state": scan.state,
                              "sub_path": scan.sub_path})  # fmt: skip


SCAN_PRODUCES = (Produced("scan_id", "text", "Scan"), Produced("created", "boolean", "New scan (false: one was running)"),
                 Produced("state", "text", "State"))  # fmt: skip


@node
class ScanLibrary(NodeType):
    type = "action.library.scan"
    category = "action"
    group = GROUP
    label = "Scan library"
    description = (
        "Scans every library folder, or one, for new, changed and missing files (in the background)."
    )
    icon = "scan"
    fields = (
        Field("root_id", "Library folder", "library_root", help="Empty: every library folder."),
        Field("kind", "Scan", "select", default="incremental", options=KINDS, expressions=False),
    )
    produces = SCAN_PRODUCES
    permission = "library.scan"
    scopes = ("system",)
    idempotent = True  # the scan request is written in the step's transaction; the scan runs after commit
    emits = ("library.scan_requested", "library.scan_completed", "track.discovered", "track.imported",
             "track.metadata_updated", "track.genre_assigned", "track.file_missing", "track.removed", "album.added",
             "artist.added")  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        where = (
            common.quote(_root(ctx, config["root_id"]).name)
            if config.get("root_id")
            else "every library folder"
        )
        return f"Scan {where} ({'every file' if config.get('kind') == 'full' else 'changed files'})"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        root = _root(ctx, config["root_id"]) if config.get("root_id") else None
        return _scan(ctx, root, str(config.get("kind") or "incremental"), None)


@node
class ScanFolder(NodeType):
    type = "action.library.scan_folder"
    category = "action"
    group = GROUP
    label = "Scan a folder"
    description = "Scans one folder inside a library folder (only files under it are read or marked missing)."
    icon = "folder-search"
    fields = (
        Field("root_id", "Library folder", "library_root", required=True),
        Field("sub_path", "Folder inside it", "text", required=True, placeholder="Artist/Album",
              help="Relative to the library folder, with / between folders."),
        Field("kind", "Scan", "select", default="incremental", options=KINDS, expressions=False),
    )  # fmt: skip
    produces = (*SCAN_PRODUCES, Produced("sub_path", "text", "Folder"))
    permission = "library.scan"
    scopes = ("system",)
    idempotent = True
    emits = ScanLibrary.emits

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Scan the folder {common.quote(config.get('sub_path'))} of {common.quote(_root(ctx, config['root_id']).name)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        sub_path = expr.to_text(config.get("sub_path")).strip()
        if not sub_path.strip("/\\ "):
            raise StepError("config_invalid", "Name the folder to scan.", retry=False)
        return _scan(ctx, _root(ctx, config["root_id"]), str(config.get("kind") or "incremental"), sub_path)


# --- recognition, fingerprints, analysis, enrichment -------------------------------------------------------------


@node
class IdentifyRecording(NodeType):
    type = "action.library.identify"
    category = "action"
    group = GROUP
    label = "Identify recording"
    description = "Recognizes the track by its sound (fingerprint, then the enabled recognition services). Clear " \
                  "matches are applied when automatic applying is on; the rest wait in the recognition review."  # fmt: skip
    icon = "audio-lines"
    fields = (TRACK, Field("when", "When", "select", default="now", options=WHEN, expressions=False))
    produces = (Produced("status", "text", "Result (applied, matched, review, no_match, failed, queued)"),
                Produced("best_score", "number", "Best score (0-1)"), Produced("candidates", "number", "Candidates"),
                Produced("recording_id", "text", "Applied MusicBrainz recording"))  # fmt: skip
    permission = "metadata.edit"
    emits = ("track.identification_requested", "track.identified", "track.identification_failed",
             "track.metadata_updated", "track.genre_assigned")  # fmt: skip
    lease_s = 900

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        how = "now" if config.get("when") != "queue" else "in the background"
        return f"Identify {common.quote(common.title(ctx, config['track_id']))} by its sound {how}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.recognition import service as recognition
        from sonara.worker import dispatch

        track = common.track(ctx, config["track_id"])
        cfg = recognition.settings(ctx.db)
        if not cfg.enabled:
            raise StepError("disabled", "Recognition is turned off in the settings.", retry=False)
        with common.service_errors():
            recognition.queue_tracks(ctx.db, [track.id])
            if config.get("when") == "queue":
                dispatch.enqueue_after_commit(ctx.db, "recognition.run", queue="default")
                return NodeResult(output={"status": "queued", "best_score": None, "candidates": 0,
                                          "recording_id": None})  # fmt: skip
            job = ctx.db.scalar(select(TrackRecognition).where(TrackRecognition.track_id == track.id))
            assert job is not None
            job = recognition.recognize(ctx.db, job, cfg)
        if job.status in ("failed", "queued") and job.error:
            raise StepError("recognition_failed" if job.status == "failed" else "unavailable", job.error,
                            retry=job.status == "queued")  # fmt: skip
        return NodeResult(output={"status": job.status, "best_score": job.best_score,
                                  "candidates": len(job.candidates or []),
                                  "recording_id": str(job.applied_recording_id) if job.applied_recording_id else None})  # fmt: skip


@node
class GenerateFingerprint(NodeType):
    type = "action.library.fingerprint"
    category = "action"
    group = GROUP
    label = "Generate fingerprint"
    description = "Computes the track's Chromaprint fingerprint now (used for duplicates and recognition)."
    icon = "fingerprint"
    fields = (TRACK,)
    produces = (Produced("status", "text", "Status"), Produced("duration_s", "number", "Duration (s)"))
    permission = "metadata.edit"
    idempotent = True  # reads the file and stores the result in the step's transaction

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        from sonara.services.analysis import fingerprint

        if fingerprint.fpcalc_binary() is None:
            return False, "fpcalc (Chromaprint) isn't installed on the server."
        return super().availability(db, user)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Fingerprint {common.quote(common.title(ctx, config['track_id']))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.analysis import fingerprint
        from sonara.services.analysis import service as analysis

        track = common.track(ctx, config["track_id"])
        audio = _audio(ctx.db, track)
        if fingerprint.fpcalc_binary() is None:
            raise StepError("unavailable", "fpcalc (Chromaprint) isn't installed on the server.", retry=False)
        with common.service_errors():
            row = analysis.fingerprint(ctx.db, audio)
        if row.status != "ok":
            raise StepError(
                "fingerprint_failed", row.error or "The file could not be fingerprinted.", retry=False
            )
        return NodeResult(output={"status": row.status, "duration_s": row.duration_s})


@node
class AnalyzeAudio(NodeType):
    type = "action.library.analyze"
    category = "action"
    group = GROUP
    label = "Analyze audio"
    description = (
        "Analyzes the track now with FFmpeg: tempo, key, loudness, energy, danceability and waveform."
    )
    icon = "activity"
    fields = (TRACK,)
    produces = (Produced("bpm", "number", "BPM"), Produced("key", "text", "Key"), Produced("camelot", "text", "Camelot"),
                Produced("energy", "number", "Energy"), Produced("danceability", "number", "Danceability"),
                Produced("loudness_lufs", "number", "Loudness (LUFS)"))  # fmt: skip
    permission = "metadata.edit"
    idempotent = True
    emits = ("track.analysis_completed",)
    lease_s = 1800

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        from sonara.services.analysis import decode

        if decode.ffmpeg_binary() is None:
            return False, "FFmpeg isn't installed on the server."
        return super().availability(db, user)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Analyze the audio of {common.quote(common.title(ctx, config['track_id']))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.analysis import decode
        from sonara.services.analysis import service as analysis

        track = common.track(ctx, config["track_id"])
        try:
            with common.service_errors():
                features = analysis.analyze_track_now(ctx.db, track)
        except decode.FFmpegMissing as exc:
            raise StepError("unavailable", str(exc), retry=False) from exc
        if features.status != "ok":
            raise StepError(
                "analysis_failed", features.error or "The file could not be decoded.", retry=False
            )
        return NodeResult(output={"bpm": features.bpm, "key": features.musical_key, "mode": features.mode,
                                  "camelot": features.camelot, "energy": features.energy,
                                  "danceability": features.danceability, "loudness_lufs": features.loudness_lufs,
                                  "duration_ms": analysis.lengths(track, features)[0]})  # fmt: skip


@node
class RefreshMetadata(NodeType):
    type = "action.library.enrich"
    category = "action"
    group = GROUP
    label = "Refresh metadata"
    description = "Looks the track up on MusicBrainz (and Last.fm tags when configured) and applies a confident " \
                  "match. Locked fields stay as they are; uncertain matches wait in the metadata review."  # fmt: skip
    icon = "sparkles"
    fields = (TRACK, Field("when", "When", "select", default="now", options=WHEN, expressions=False))
    produces = (Produced("status", "text", "Result (matched, review, no_match, error, queued)"),
                Produced("score", "number", "Match score"), Produced("recording_id", "text", "MusicBrainz recording"))  # fmt: skip
    permission = "metadata.edit"
    emits = ("track.metadata_updated", "track.genre_assigned")
    lease_s = 900

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        how = "now" if config.get("when") != "queue" else "at the next enrichment run"
        return f"Refresh the metadata of {common.quote(common.title(ctx, config['track_id']))} {how}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.providers.metadata import musicbrainz as mb
        from sonara.services.metadata import enrichment
        from sonara.worker import dispatch

        track = common.track(ctx, config["track_id"])
        cfg = enrichment.config(ctx.db)
        if not cfg.musicbrainz and not cfg.lastfm:
            raise StepError(
                "disabled", "Metadata enrichment is turned off in the library settings.", retry=False
            )
        if config.get("when") == "queue":
            enrichment.request_refresh(ctx.db, [track.id])
            dispatch.enqueue_after_commit(ctx.db, "metadata.enrich", queue="default")
            return NodeResult(output={"status": "queued", "score": None, "recording_id": None})
        out: dict[str, Any] = {"status": "skipped", "score": None, "recording_id": None}
        with common.service_errors():
            if cfg.musicbrainz:
                try:
                    state = enrichment.enrich_track(ctx.db, track, cfg, actor=ctx.owner)
                except mb.Unavailable as exc:
                    raise StepError(
                        "unavailable", f"MusicBrainz can't be reached: {exc}", retry=True
                    ) from exc
                out = {"status": state.status, "score": state.score,
                       "recording_id": str(state.recording_id) if state.recording_id else None}  # fmt: skip
            if cfg.lastfm:
                lastfm = enrichment.enrich_lastfm(ctx.db, track, cfg)
                out["lastfm"] = lastfm.status
        return NodeResult(output=out)


# --- genres, moods, tags -----------------------------------------------------------------------------------------


def _merge(current: list[uuid.UUID], chosen: list[uuid.UUID], mode: str) -> list[uuid.UUID]:
    if mode == "replace":
        return chosen
    if mode == "remove":
        return [i for i in current if i not in chosen]
    return list(dict.fromkeys([*current, *chosen]))


MODES = (Option("add", "Add (keep the others)"), Option("replace", "Replace all"), Option("remove", "Remove"))


@node
class AssignGenre(NodeType):
    type = "action.library.assign_genre"
    category = "action"
    group = GROUP
    label = "Assign genre"
    description = "Adds, replaces or removes genres on the track (as a metadata edit; locked genres stay)."
    icon = "tag"
    fields = (
        TRACK,
        Field("genre_id", "Genre(s)", "genre", required=True, help="One genre, or a list from an earlier step."),
        Field("mode", "How", "select", default="add", options=MODES, expressions=False),
        CHANGE_LOCKED,
    )  # fmt: skip
    produces = (Produced("changed", "boolean", "Changed"), Produced("genres", "list", "Genres now"),
                Produced("skipped", "text", "Why nothing changed"))  # fmt: skip
    permission = "metadata.edit"
    idempotent = True
    emits = ("track.metadata_updated", "track.genre_assigned")

    def _plan(
        self, ctx: RunContext, config: dict[str, Any]
    ) -> tuple[Track, list[uuid.UUID], list[uuid.UUID]]:
        from sonara.services.metadata import genres as genre_service

        track = common.track(ctx, config["track_id"])
        chosen = common.ids(config.get("genre_id"), limit=20, what="genres")
        if not chosen:
            raise StepError("config_invalid", "Choose a genre.", retry=False)
        with common.service_errors():
            genre_service.require_genres(ctx.db, chosen)
        current = [g.id for g, _, _ in genre_service.track_genres(ctx.db, [track.id]).get(track.id, [])]
        return track, current, _merge(current, chosen, str(config.get("mode") or "add"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        track, _, wanted = self._plan(ctx, config)
        if "genres" in _locked(ctx, track) and not config.get("change_locked"):
            return f"Leave the genres of {common.quote(track.title)} alone: they are locked"
        return f"Set the genres of {common.quote(track.title)} to {', '.join(_genre_names(ctx, wanted)) or 'none'}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        track, current, wanted = self._plan(ctx, config)
        if "genres" in _locked(ctx, track) and not config.get("change_locked"):
            return NodeResult(
                output={"changed": False, "genres": _genre_names(ctx, current), "skipped": "locked"}
            )
        if wanted == current:
            return NodeResult(
                output={"changed": False, "genres": _genre_names(ctx, current), "skipped": "unchanged"}
            )
        _edit(ctx, track, {"genres": wanted})
        return NodeResult(output={"changed": True, "genres": _genre_names(ctx, wanted), "skipped": None})


def _genre_names(ctx: RunContext, ids: list[uuid.UUID]) -> list[str]:
    from sonara.models import Genre

    names = dict(ctx.db.execute(select(Genre.id, Genre.name).where(Genre.id.in_(ids))).all()) if ids else {}
    return [names[i] for i in ids if i in names]


@node
class AssignMood(NodeType):
    type = "action.library.assign_mood"
    category = "action"
    group = GROUP
    label = "Assign mood"
    description = (
        "Adds, replaces or removes moods or activities on the track (as a metadata edit; locked ones stay)."
    )
    icon = "smile"
    fields = (
        TRACK,
        Field("mood_id", "Mood(s) or activities", "mood", required=True, help="One, or a list of the same kind."),
        Field("mode", "How", "select", default="add", options=MODES, expressions=False),
        CHANGE_LOCKED,
    )  # fmt: skip
    produces = (AssignGenre.produces[0], Produced("moods", "list", "Moods now"), AssignGenre.produces[2])
    permission = "metadata.edit"
    idempotent = True
    emits = ("track.metadata_updated",)

    def _plan(
        self, ctx: RunContext, config: dict[str, Any]
    ) -> tuple[Track, str, list[uuid.UUID], list[uuid.UUID]]:
        from sonara.services.metadata import categories

        track = common.track(ctx, config["track_id"])
        chosen = common.ids(config.get("mood_id"), limit=20, what="moods")
        kinds = (
            dict(ctx.db.execute(select(Mood.id, Mood.kind).where(Mood.id.in_(chosen))).all())
            if chosen
            else {}
        )
        if not chosen or len(kinds) != len(chosen):
            raise StepError("config_invalid", "Choose moods or activities that exist.", retry=False)
        if len(set(kinds.values())) > 1:
            raise StepError(
                "config_invalid", "Choose moods or activities, not both in one step.", retry=False
            )
        kind = next(iter(kinds.values()))
        field = "moods" if kind == "mood" else "activities"
        effective = categories.effective_moods(ctx.db, [track.id]).get(track.id, [])
        of_kind = (
            dict(ctx.db.execute(select(Mood.id, Mood.kind).where(Mood.id.in_(effective))).all())
            if effective
            else {}
        )
        current = [m for m in effective if of_kind.get(m) == kind]
        return track, field, current, _merge(current, chosen, str(config.get("mode") or "add"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        track, field, _, wanted = self._plan(ctx, config)
        if field in _locked(ctx, track) and not config.get("change_locked"):
            return f"Leave the {field} of {common.quote(track.title)} alone: they are locked"
        return f"Set the {field} of {common.quote(track.title)} to {', '.join(_mood_names(ctx, wanted)) or 'none'}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        track, field, current, wanted = self._plan(ctx, config)
        if field in _locked(ctx, track) and not config.get("change_locked"):
            return NodeResult(
                output={"changed": False, "moods": _mood_names(ctx, current), "skipped": "locked"}
            )
        if wanted == current:
            return NodeResult(
                output={"changed": False, "moods": _mood_names(ctx, current), "skipped": "unchanged"}
            )
        _edit(ctx, track, {field: wanted})
        return NodeResult(output={"changed": True, "moods": _mood_names(ctx, wanted), "skipped": None})


def _mood_names(ctx: RunContext, ids: list[uuid.UUID]) -> list[str]:
    names = dict(ctx.db.execute(select(Mood.id, Mood.name).where(Mood.id.in_(ids))).all()) if ids else {}
    return [names[i] for i in ids if i in names]


TAG_TRACKS = Field("track_id", "Track(s)", "track", required=True, default="{{trigger.track.id}}",
                   help="One track, or a list of tracks from an earlier step.")  # fmt: skip


def _tag(ctx: RunContext, name: Any, *, create: bool) -> Tag | None:
    from sonara.services.discovery import tags

    text = " ".join(expr.to_text(name).split())
    if not text:
        raise StepError("config_invalid", "Name the tag.", retry=False)
    found = ctx.db.scalar(select(Tag).where(Tag.slug == tags.slugify(text)))
    if found is None and create:
        with common.service_errors():
            found = tags.create_tag(ctx.db, ctx.owner, text)
    return found


@node
class AddTag(NodeType):
    type = "action.library.add_tag"
    category = "action"
    group = GROUP
    label = "Add tag"
    description = (
        "Puts a custom tag on the tracks (tags are shared across the library and usable in smart playlists)."
    )
    icon = "tags"
    fields = (
        TAG_TRACKS,
        Field("tag", "Tag", "text", required=True, placeholder="Workout"),
        Field("create", "Create the tag if it doesn't exist", "boolean", default=True, expressions=False),
    )  # fmt: skip
    produces = (Produced("tag", "object", "Tag ({id, name})"), Produced("tracks", "number", "Tracks"))
    permission = "metadata.edit"
    idempotent = True

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = common.tracks(ctx, config["track_id"])
        what = common.quote(found[0].title) if len(found) == 1 else f"{len(found)} tracks"
        return f"Tag {what} with {common.quote(config.get('tag'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.discovery import smart, tags

        found = common.tracks(ctx, config["track_id"])
        tag = _tag(ctx, config.get("tag"), create=bool(config.get("create", True)))
        if tag is None:
            raise StepError("not_found", f"There is no tag {common.quote(config.get('tag'))}.", retry=False)
        with common.service_errors():
            count = tags.bulk(ctx.db, ctx.owner, [t.id for t in found], add=[tag.id], remove=[])
        smart.mark_dirty(ctx.db)
        return NodeResult(output={"tag": {"id": str(tag.id), "name": tag.name}, "tracks": count})


@node
class RemoveTag(NodeType):
    type = "action.library.remove_tag"
    category = "action"
    group = GROUP
    label = "Remove tag"
    description = "Takes a custom tag off the tracks (the tag itself stays)."
    icon = "tag-x"
    fields = (TAG_TRACKS, Field("tag", "Tag", "text", required=True))
    produces = AddTag.produces
    permission = "metadata.edit"
    idempotent = True

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = common.tracks(ctx, config["track_id"])
        what = common.quote(found[0].title) if len(found) == 1 else f"{len(found)} tracks"
        return f"Remove the tag {common.quote(config.get('tag'))} from {what}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.discovery import smart, tags

        found = common.tracks(ctx, config["track_id"])
        tag = _tag(ctx, config.get("tag"), create=False)
        if tag is None:
            return NodeResult(output={"tag": None, "tracks": 0})
        with common.service_errors():
            count = tags.bulk(ctx.db, ctx.owner, [t.id for t in found], add=[], remove=[tag.id])
        smart.mark_dirty(ctx.db)
        return NodeResult(output={"tag": {"id": str(tag.id), "name": tag.name}, "tracks": count})


# --- metadata edits and locks ------------------------------------------------------------------------------------


def _value(name: str, value: Any) -> Any:
    if name in _LISTS:
        if isinstance(value, list):
            return [expr.to_text(v).strip() for v in value if expr.to_text(v).strip()]
        return [part.strip() for part in expr.to_text(value).split(",") if part.strip()]
    if name in _NUMBERS:
        if value is None or value == "":
            return None
        number = expr.to_number(value)
        if number is None or not float(number).is_integer():
            raise StepError("config_invalid", f"“{name}” must be a whole number.", retry=False)
        return int(number)
    if name == "explicit":
        return value if isinstance(value, bool) else expr.to_bool(value)
    if name in ("isrc", "composer", "album_artist") and (value is None or value == ""):
        return None
    return expr.to_text(value)


@node
class UpdateMetadata(NodeType):
    type = "action.library.update_metadata"
    category = "action"
    group = GROUP
    label = "Update metadata"
    description = "Changes the chosen fields of the track through the metadata editor (undoable in the history). " \
                  "Locked fields are left alone unless you allow it."  # fmt: skip
    icon = "pencil"
    fields = (
        TRACK,
        Field("changes", "Fields", "key_value", required=True,
              help="Field → value. Fields: " + ", ".join(EDITABLE) + ". Lists (artists, languages) can be text "
                   "separated by commas."),
        CHANGE_LOCKED,
    )  # fmt: skip
    produces = (
        Produced("changed", "list", "Fields changed"),
        Produced("skipped_locked", "list", "Locked fields left alone"),
    )
    permission = "metadata.edit"
    idempotent = True
    emits = ("track.metadata_updated",)
    custom_fields = ("changes",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        changes = config.get("changes")
        if isinstance(changes, dict):
            unknown = sorted(set(changes) - set(EDITABLE))
            if unknown:
                return [("changes", f"“{unknown[0]}” can't be changed here. Fields: {', '.join(EDITABLE)}.")]
        elif changes not in (None, "") and not (isinstance(changes, str) and expr.has_expressions(changes)):
            return [("changes", "List the fields to change and their values.")]
        return []

    def _plan(self, ctx: RunContext, config: dict[str, Any]) -> tuple[Track, dict[str, Any], list[str]]:
        track = common.track(ctx, config["track_id"])
        raw = config.get("changes")
        if not isinstance(raw, dict) or not raw:
            raise StepError("config_invalid", "List the fields to change and their values.", retry=False)
        unknown = sorted(set(raw) - set(EDITABLE))
        if unknown:
            raise StepError("config_invalid", f"“{unknown[0]}” can't be changed by this action.", retry=False)
        locked = _locked(ctx, track) if not config.get("change_locked") else set()
        changes: dict[str, Any] = {}
        skipped: list[str] = []
        for name, value in raw.items():
            if ("album" if name == "album_artist" else name) in locked:
                skipped.append(name)
            else:
                changes[name] = _value(name, value)
        return track, changes, skipped

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        track, changes, skipped = self._plan(ctx, config)
        text = f"Change {', '.join(changes) or 'nothing'} on {common.quote(track.title)}"
        return text + (f" (locked, left alone: {', '.join(skipped)})" if skipped else "")

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        track, changes, skipped = self._plan(ctx, config)
        if changes:
            _edit(ctx, track, changes)
        return NodeResult(output={"changed": sorted(changes), "skipped_locked": skipped})


@node
class LockMetadata(NodeType):
    type = "action.library.lock_metadata"
    category = "action"
    group = GROUP
    label = "Lock metadata"
    description = (
        "Locks fields of the track so scans and enrichment never change them (as the editor's lock does)."
    )
    icon = "lock"
    fields = (
        TRACK,
        Field("fields", "Fields", "multiselect", required=True, expressions=False,
              options=tuple(Option(name, name.replace("_", " ").capitalize()) for name in LOCKABLE)),
    )  # fmt: skip
    produces = (
        Produced("locked", "list", "Fields locked now"),
        Produced("already", "list", "Already locked"),
    )
    permission = "metadata.edit"
    idempotent = True

    def _plan(self, ctx: RunContext, config: dict[str, Any]) -> tuple[Track, list[str], list[str]]:
        track = common.track(ctx, config["track_id"])
        wanted = [f for f in config.get("fields") or [] if f in LOCKABLE]
        if not wanted:
            raise StepError("config_invalid", "Choose the fields to lock.", retry=False)
        locked = _locked(ctx, track)
        return track, [f for f in wanted if f not in locked], [f for f in wanted if f in locked]

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        track, new, _ = self._plan(ctx, config)
        return f"Lock {', '.join(new) or 'nothing new'} on {common.quote(track.title)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        track, new, already = self._plan(ctx, config)
        if new:
            _edit(ctx, track, {}, lock=tuple(new))
        return NodeResult(output={"locked": new, "already": already})


# --- files: organize, move, quarantine ---------------------------------------------------------------------------


def _confirm(config: dict[str, Any]) -> None:
    if config.get("confirm_permanent") is not True:
        raise StepError("confirmation_required", "Turn on “I understand this moves the file” to let this step move "
                        "files.", retry=False)  # fmt: skip


MOVE_PRODUCES = (Produced("moved", "boolean", "Moved (false: already in place)"), Produced("from", "text", "From"),
                 Produced("to", "text", "To"), Produced("library", "text", "Library"))  # fmt: skip


def _relocate(
    ctx: RunContext, config: dict[str, Any], target: LibraryRoot | None, *, apply: bool
) -> dict[str, Any]:
    from sonara.services.library import relocate

    track = common.track(ctx, config["track_id"])
    with common.service_errors():
        plan = relocate.plan(ctx.db, track, target)
        source = f"{plan.source_root.name}/{plan.audio.relative_path}"
        if apply:
            relocate.apply(ctx.db, plan)
            _audit(ctx, "library.file_moved", "track", track.id,
                   {"from": source, "to": f"{plan.target_root.name}/{plan.relative}"})  # fmt: skip
    return {"moved": not plan.unchanged, "from": source, "to": f"{plan.target_root.name}/{plan.relative}",
            "library": plan.target_root.name, "title": track.title}  # fmt: skip


@node
class OrganizeFile(NodeType):
    type = "action.library.organize"
    category = "action"
    group = GROUP
    label = "Organize file"
    description = "Moves the track's file to the place its library's organization template gives it. Managed, " \
                  "writable libraries only; nothing is deleted, and the track keeps its playlists and history."  # fmt: skip
    icon = "folder-tree"
    fields = (TRACK, CONFIRM)
    produces = MOVE_PRODUCES
    permission = "library.manage"
    scopes = ("system",)
    destructive = True

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        plan = _relocate(ctx, config, None, apply=False)
        if not plan["moved"]:
            return f"Leave {common.quote(plan['title'])} where it is: it's already in place"
        return f"Move {common.quote(plan['title'])} from {plan['from']} to {plan['to']}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        _confirm(config)
        return NodeResult(
            output={k: v for k, v in _relocate(ctx, config, None, apply=True).items() if k != "title"}
        )


@node
class MoveToLibrary(NodeType):
    type = "action.library.move"
    category = "action"
    group = GROUP
    label = "Move recording to another library"
    description = "Moves the track's file into another managed library folder, at the place that library's " \
                  "template gives it. The file is verified before the original is removed; nothing is deleted."  # fmt: skip
    icon = "folder-input"
    fields = (TRACK, Field("root_id", "To library folder", "library_root", required=True), CONFIRM)
    produces = MOVE_PRODUCES
    permission = "library.manage"
    scopes = ("system",)
    destructive = True

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        plan = _relocate(ctx, config, _root(ctx, config["root_id"]), apply=False)
        if not plan["moved"]:
            return f"Leave {common.quote(plan['title'])} where it is: it's already in place"
        return f"Move {common.quote(plan['title'])} from {plan['from']} to {plan['to']}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        _confirm(config)
        out = _relocate(ctx, config, _root(ctx, config["root_id"]), apply=True)
        return NodeResult(output={k: v for k, v in out.items() if k != "title"})


@node
class FlagForReview(NodeType):
    type = "action.library.flag_review"
    category = "action"
    group = GROUP
    label = "Flag recording for review"
    description = "Puts the track in the metadata review queue (Metadata → Review → MusicBrainz matches) for a " \
                  "person to check its identity and details. Nothing about the track changes."  # fmt: skip
    icon = "flag"
    fields = (TRACK,)
    produces = (Produced("queued", "boolean", "In the review queue"),)
    permission = "metadata.edit"
    idempotent = True

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Put {common.quote(common.title(ctx, config['track_id']))} in the metadata review queue"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.metadata import enrichment

        track = common.track(ctx, config["track_id"])
        with common.service_errors():
            enrichment.flag_for_review(ctx.db, track)
        return NodeResult(output={"queued": True})


@node
class QuarantineFile(NodeType):
    type = "action.library.quarantine"
    category = "action"
    group = GROUP
    label = "Move eligible file to quarantine"
    description = "Moves a file the Inbox left in its folder (an unsupported file, or a duplicate it skipped) to " \
                  "the quarantine folder, where it can be retried, restored or deleted by a person."  # fmt: skip
    icon = "shield-alert"
    fields = (
        Field("item_id", "Inbox item", "text", required=True, help="The Inbox item's id (from an Inbox event)."),
        CONFIRM,
    )  # fmt: skip
    produces = (Produced("quarantined", "boolean", "Quarantined"), Produced("path", "text", "Place in the quarantine"),
                Produced("reason", "text", "Reason"))  # fmt: skip
    permission = "library.manage"
    scopes = ("system",)
    destructive = True

    def _item(self, ctx: RunContext, config: dict[str, Any]) -> InboxItem:
        item_id = as_uuid(config.get("item_id"))
        item = ctx.db.get(InboxItem, item_id) if item_id else None
        if item is None:
            raise StepError("not_found", "That Inbox item doesn't exist.", retry=False)
        return item

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        item = self._item(ctx, config)
        return f"Move {common.quote(Path(item.source_path).name)} from the Inbox to the quarantine ({item.reason})"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.inbox import service as inbox

        _confirm(config)
        item = self._item(ctx, config)
        with common.service_errors():
            inbox.quarantine_later(ctx.db, item)
        _audit(ctx, "inbox.quarantine", "inbox_item", item.id, {"reason": item.reason})
        return NodeResult(output={"quarantined": True, "path": item.quarantine_path, "reason": item.reason})
