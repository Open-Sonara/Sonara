"""A listener's own data: a complete export, and deleting listening history (all or recent)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, select, text
from sqlalchemy.orm import Session, selectinload

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Device,
    EqPreset,
    Favorite,
    ListeningEvent,
    Playlist,
    PlaylistEntry,
    PlaylistFolder,
    RecommendationHide,
    SmartPlaylist,
    TimeMachineMonth,
    TimeMachineState,
    Track,
    TrackEq,
    User,
    UserRating,
    UserTrackStatistics,
)
from sonara.services import preference_changes, private_sessions, scrobble

EXPORT_FORMAT = "sonara-user-export"
EXPORT_VERSION = 1
_BATCH = 2000


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _describe(tracks: dict[uuid.UUID, Track], track_id: uuid.UUID | None) -> dict[str, Any]:
    track = tracks.get(track_id) if track_id else None
    if track is None:
        return {"title": None, "artists": None, "album": None}
    return {
        "title": track.title,
        "artists": ", ".join(a.name for a in track.display_artists),
        "album": track.album.title if track.album else None,
        "duration_ms": track.duration_ms,
        "isrc": track.isrc,
        "musicbrainz_recording_id": str(track.musicbrainz_recording_id)
        if track.musicbrainz_recording_id
        else None,
    }


def _tracks(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, Track]:
    if not ids:
        return {}
    return {
        t.id: t
        for t in db.scalars(
            select(Track).where(in_values(Track.id, ids)).options(selectinload(Track.artist_links))
        ).unique()
    }


# Phase 43: what the player said about a play, where it said it (``docs/DATABASE.md``, listening_events)
_PLAY_DETAILS = ("client", "source_kind", "source_ref", "wall_ms", "covered_ms", "start_position_ms",
                 "end_position_ms", "speed", "offline", "shuffle", "repeat_mode", "delivered", "detail")  # fmt: skip


def _list(name: str, items: Iterable[dict[str, Any]]) -> Iterator[str]:
    yield f', "{name}": ['
    for index, item in enumerate(items):
        yield ("," if index else "") + json.dumps(item, ensure_ascii=False)
    yield "]"


def export(db: Session, user_id: uuid.UUID) -> Iterator[str]:
    """Yield the user's data as one JSON document, section by section, without holding it all in memory."""
    user = db.get(User, user_id)
    assert user is not None
    prefs = user.preferences
    head = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": utcnow().isoformat(),
        "account": {"username": user.username, "display_name": user.display_name, "email": user.email,
                    "created_at": _iso(user.created_at), "roles": user.role_codes,
                    "history_enabled": user.history_enabled},
        "preferences": {
            "theme": prefs.theme, "accent_color": prefs.accent_color, "streaming_quality": prefs.streaming_quality,
            "custom_bitrate_kbps": prefs.custom_bitrate_kbps, "custom_codec": prefs.custom_codec,
            "remote_streaming_quality": prefs.remote_streaming_quality,
            "remote_custom_bitrate_kbps": prefs.remote_custom_bitrate_kbps,
            "remote_custom_codec": prefs.remote_custom_codec, "muted_notifications": prefs.muted_notifications,
            "preferences": prefs.preferences,
        } if prefs else None,
    }  # fmt: skip
    yield json.dumps(head, ensure_ascii=False)[:-1]

    yield ', "private_sessions": ' + json.dumps(private_sessions.export(db, user.id))  # Phase 42
    yield ', "scrobbling": ' + json.dumps(scrobble.export(db, user.id), ensure_ascii=False)  # Phase 43

    folders = list(db.scalars(select(PlaylistFolder).where(PlaylistFolder.owner_id == user.id)))
    folder_names = {f.id: f.name for f in folders}
    yield ', "playlist_folders": ' + json.dumps(
        [{"name": f.name, "parent": folder_names.get(f.parent_id) if f.parent_id else None} for f in folders],
        ensure_ascii=False,
    )

    yield ', "playlists": ['
    playlists = list(
        db.scalars(select(Playlist).where(Playlist.owner_id == user.id).order_by(Playlist.position))
    )
    for index, playlist in enumerate(playlists):
        entries = list(
            db.scalars(
                select(PlaylistEntry)
                .where(PlaylistEntry.playlist_id == playlist.id)
                .order_by(PlaylistEntry.position)
            )
        )
        tracks = _tracks(db, {e.track_id for e in entries if e.track_id})
        smart = db.get(SmartPlaylist, playlist.id)
        item = {
            "name": playlist.name, "description": playlist.description, "kind": playlist.kind,
            "visibility": playlist.visibility, "folder": folder_names.get(playlist.folder_id) if playlist.folder_id else None,
            "created_at": _iso(playlist.created_at),
            "rules": {"rules": smart.rules, "sort": smart.sort, "sort_direction": smart.sort_direction,
                      "limit_tracks": smart.limit_tracks, "limit_minutes": smart.limit_minutes} if smart else None,
            "tracks": [
                {**(_describe(tracks, e.track_id) if e.track_id in tracks
                    else {"title": e.title_snapshot, "artists": e.artist_snapshot, "album": None}),
                 "added_at": _iso(e.added_at)}
                for e in entries
            ],
        }  # fmt: skip
        yield ("," if index else "") + json.dumps(item, ensure_ascii=False)
        db.expunge_all()
    yield "]"

    favorites = list(
        db.scalars(select(Favorite).where(Favorite.user_id == user_id).order_by(Favorite.created_at))
    )
    names: dict[tuple[str, uuid.UUID], str] = {}
    for kind, model, column in (("album", Album, Album.title), ("artist", Artist, Artist.name),
                                ("playlist", Playlist, Playlist.name)):  # fmt: skip
        ids = [f.entity_id for f in favorites if f.entity_type == kind]
        if ids:
            for entity_id, name in db.execute(select(model.id, column).where(in_values(model.id, ids))).all():
                names[(kind, entity_id)] = name
    liked_tracks = _tracks(db, {f.entity_id for f in favorites if f.entity_type == "track"})
    yield ', "favorites": ' + json.dumps(
        [
            {"type": f.entity_type, "liked_at": _iso(f.created_at),
             **(_describe(liked_tracks, f.entity_id) if f.entity_type == "track"
                else {"name": names.get((f.entity_type, f.entity_id))})}
            for f in favorites
        ],
        ensure_ascii=False,
    )  # fmt: skip

    ratings = list(db.scalars(select(UserRating).where(UserRating.user_id == user_id)))
    rated = _tracks(db, {r.track_id for r in ratings})
    yield ', "ratings": ' + json.dumps(
        [
            {**_describe(rated, r.track_id), "rating": r.rating, "updated_at": _iso(r.updated_at)}
            for r in ratings
        ],
        ensure_ascii=False,
    )

    hides = list(db.scalars(select(RecommendationHide).where(RecommendationHide.user_id == user_id)))
    yield ', "hidden_from_recommendations": ' + json.dumps(
        [{"type": h.entity_type, "id": str(h.entity_id), "hidden_at": _iso(h.created_at)} for h in hides]
    )

    devices = list(db.scalars(select(Device).where(Device.user_id == user_id).order_by(Device.created_at)))
    yield ', "devices": ' + json.dumps(
        [{"name": d.name, "type": d.device_type, "client": d.client_name, "created_at": _iso(d.created_at),
          "last_active_at": _iso(d.last_active_at), "group": d.group_name} for d in devices],
        ensure_ascii=False,
    )  # fmt: skip

    # Phase 43: the videos they watched, their streaming traffic per day, and the downloads they asked for
    from sonara.services import acquisition_log
    from sonara.services.storage import metering
    from sonara.services.videos import plays as video_plays

    yield ', "video_plays": ' + json.dumps(video_plays.export(db, user_id), ensure_ascii=False)
    yield from _list("transfers", metering.export(db, user_id))
    yield from _list("downloads", acquisition_log.export(db, user_id))
    db.expunge_all()

    # Phase 32: saved equalizer presets and songs' own EQs (the default EQ is in the preferences above).
    presets = list(db.scalars(select(EqPreset).where(EqPreset.user_id == user_id).order_by(EqPreset.name)))
    song_eqs = list(
        db.scalars(select(TrackEq).where(TrackEq.user_id == user_id).order_by(TrackEq.updated_at))
    )
    eq_tracks = _tracks(db, {e.track_id for e in song_eqs})
    yield ', "equalizer": ' + json.dumps(
        {"presets": [{"name": p.name, "preamp_db": p.preamp_db, "bands": p.bands, "updated_at": _iso(p.updated_at)}
                     for p in presets],
         "songs": [{**_describe(eq_tracks, e.track_id), "mode": e.mode, "preamp_db": e.preamp_db, "bands": e.bands,
                    "updated_at": _iso(e.updated_at)} for e in song_eqs]},
        ensure_ascii=False,
    )  # fmt: skip
    db.expunge_all()

    # Sonara Watch (Phase 37, §53.46): follows, targets, reminders, notifications sent, Discovery Inbox decisions,
    # calendar feeds (never their tokens), generated playlists, Radar snapshots and the monitoring history
    from sonara.services.watch import privacy as watch_privacy

    yield ', "watch": ' + json.dumps(watch_privacy.export(db, user_id), ensure_ascii=False, default=str)
    db.expunge_all()

    # Sonara Time Machine (Phase 41): memories, life chapters, listening eras, exclusions, preferences, images (by
    # id), shares made, soundtracks, approved substitutions and dismissed forgotten favorites (before the history)
    from sonara.services.timemachine import privacy as timemachine_privacy

    yield ', "time_machine": ' + json.dumps(
        timemachine_privacy.export(db, user_id), ensure_ascii=False, default=str
    )
    db.expunge_all()

    # Sonara Blend (Phase 42): their memberships with their switches, what they agreed to and when, invitations, votes
    # (also anonymous ones), notes, suggestions, exclusions, tracks they added and their stored taste
    from sonara.services.blend import privacy as blend_privacy

    yield ', "blends": ' + json.dumps(blend_privacy.export(db, user_id), ensure_ascii=False, default=str)
    db.expunge_all()

    yield ', "track_statistics": ['
    first = True
    last_track: uuid.UUID | None = None
    while True:
        stmt = select(UserTrackStatistics).where(UserTrackStatistics.user_id == user_id)
        if last_track is not None:
            stmt = stmt.where(UserTrackStatistics.track_id > last_track)
        rows = list(db.scalars(stmt.order_by(UserTrackStatistics.track_id).limit(_BATCH)))
        if not rows:
            break
        tracks = _tracks(db, {r.track_id for r in rows})
        for r in rows:
            stat: dict[str, Any] = {**_describe(tracks, r.track_id), "plays": r.play_count, "completed": r.complete_count,
                    "partial": r.partial_count, "skips": r.skip_count, "listened_ms": r.total_listened_ms,
                    "last_played_at": _iso(r.last_played_at)}  # fmt: skip
            yield ("" if first else ",") + json.dumps(stat, ensure_ascii=False)
            first = False
        last_track = rows[-1].track_id
        db.expunge_all()
    yield "]"

    yield ', "listening_history": ['
    first = True
    cursor: tuple[datetime, uuid.UUID] | None = None
    while True:
        events = select(ListeningEvent).where(ListeningEvent.user_id == user_id)
        if cursor is not None:
            events = events.where(
                (ListeningEvent.started_at > cursor[0])
                | and_(ListeningEvent.started_at == cursor[0], ListeningEvent.id > cursor[1])
            )
        batch = list(db.scalars(events.order_by(ListeningEvent.started_at, ListeningEvent.id).limit(_BATCH)))
        if not batch:
            break
        tracks = _tracks(db, {e.track_id for e in batch if e.track_id})
        for ev in batch:
            event: dict[str, Any] = {
                "started_at": _iso(ev.started_at), "ended_at": _iso(ev.ended_at), **_describe(tracks, ev.track_id),
                "played_ms": ev.played_ms, "counted": ev.counted, "completed": ev.completed, "skipped": ev.skipped,
                "context": ev.context_type, **{k: v for k in _PLAY_DETAILS if (v := getattr(ev, k)) is not None},
            }  # fmt: skip
            if ev.origin is not None:
                # imported history (Phase 38): say so, and keep an unmatched play's names
                event["imported"] = True
                event["time_precision"] = ev.time_precision or "second"
                event["duration_known"] = ev.duration_source != "unknown"
                if event.get("title") is None:
                    event.update({"title": ev.title_snapshot, "artists": ev.artist_snapshot,
                                  "album": ev.album_snapshot})  # fmt: skip
            if ev.device_label:
                event["device"] = ev.device_label
            yield ("" if first else ",") + json.dumps(event, ensure_ascii=False)
            first = False
        cursor = (batch[-1].started_at, batch[-1].id)
        db.expunge_all()
    yield "]"

    yield ', "preference_changes": ['  # Phase 43: when likes, ratings, playlists and hides changed
    first = True
    for changes in preference_changes.export(db, user_id):
        yield ("" if first else ",") + ",".join(json.dumps(change, ensure_ascii=False) for change in changes)
        first = False
        db.expunge_all()
    yield "]}\n"


def delete_history(db: Session, user: User, *, since: datetime | None = None) -> int:
    """Delete all listening history, or only events that started at or after ``since``.

    Per-track statistics are rebuilt from what remains, so play counts, skips and "last played" stay
    consistent with the history. Deleting everything also deletes imported play counts (``imported_play_statistics``);
    deleting recent history keeps them (they're totals as of a date, not plays in a period). Video plays go the same
    way (``video_plays``; since a date: the videos watched since then). The stored Rewind reports it was counted in go
    too and are made again from what is left when they're opened (``rewind.report.history_deleted``). Time Machine's
    rollups and what it derived go (``timemachine.privacy.history_deleted``);
    memories and life chapters stay. Recorded as a Sonara Vault operation (``privacy.delete``).
    """
    from sonara.services.vault import protection

    operation = protection.guard(
        db,
        "privacy.delete",
        actor_id=user.id,
        origin=protection.current_origin(),
        entities=[("user", str(user.id))],
        summary="Deleting listening history" + (" since a date" if since is not None else ""),
    )
    deleted = _delete_history(db, user, since=since)
    protection.finish(db, operation.id, status="completed")
    return deleted


def _delete_history(db: Session, user: User, *, since: datetime | None) -> int:
    from sonara.services.blend import privacy as blend_privacy
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.rewind import report as rewind_report
    from sonara.services.vault import deletions

    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    # Phase 40: recorded, so restoring an older backup doesn't bring the history back
    deletions.history_deleted(db, user, since=since, actor_id=user.id)
    from sonara.services.timemachine import aggregates as timemachine_aggregates
    from sonara.services.timemachine import privacy as timemachine_privacy

    # Phase 41: Time Machine's rollups go with the history (all of them, or the months from ``since`` on), and so
    # does what it derived from it (milestones, forgotten favorites, comparisons, proposed listening eras)
    timemachine_aggregates.forget(db, user.id, since=since)
    timemachine_privacy.history_deleted(db, user.id, since=since)
    private_sessions.history_deleted(
        db, user.id, since=since
    )  # Phase 42: when they listened privately goes too
    preference_changes.history_deleted(db, user.id, since=since)  # Phase 43: when likes and ratings changed
    scrobble.history_deleted(db, user.id, since=since)  # Phase 43: what waits to be sent goes too
    from sonara.services.videos import plays as video_plays

    video_plays.forget(db, user.id, since=since)  # Phase 43: and the videos they watched
    rewind_report.history_deleted(db, user.id, since=since)  # Phase 43: the Rewinds it was counted in
    if since is None:
        from sonara.models import ImportedPlayStatistic

        result = db.execute(delete(ListeningEvent).where(ListeningEvent.user_id == user.id))
        db.execute(delete(UserTrackStatistics).where(UserTrackStatistics.user_id == user.id))
        # imported play counts are listening history too ("delete all" leaves nothing to count)
        db.execute(delete(ImportedPlayStatistic).where(ImportedPlayStatistic.user_id == user.id))
        mark_dirty(db, owner_id=user.id)
        blend_privacy.history_deleted(db, user.id)  # Phase 42: and what Blends made of it
        return int(getattr(result, "rowcount", 0) or 0)
    affected = set(
        db.scalars(
            select(ListeningEvent.track_id).where(
                ListeningEvent.user_id == user.id,
                ListeningEvent.started_at >= since,
                ListeningEvent.track_id.isnot(None),
            )
        )
    )
    result = db.execute(
        delete(ListeningEvent).where(ListeningEvent.user_id == user.id, ListeningEvent.started_at >= since)
    )
    if affected:
        rebuild_track_statistics(db, user.id, [t for t in affected if t is not None])
    mark_dirty(db, owner_id=user.id)
    blend_privacy.history_deleted(db, user.id, since=since)  # Phase 42: and what Blends made of it
    return int(getattr(result, "rowcount", 0) or 0)


def delete_watch_data(db: Session, user: User, *, scope: str = "history") -> dict[str, int]:
    """Sonara Watch (Phase 37, §53.46): delete the person's monitoring history (``history``) or all their Watch data
    (``all``); counts per kind (``services/watch/privacy.py``)."""
    from sonara.services.vault import deletions
    from sonara.services.watch import privacy as watch_privacy

    if scope not in watch_privacy.SCOPES:
        raise ValidationFailed({"scope": ["history or all"]})
    deletions.watch_data_deleted(
        db, user, scope=scope, actor_id=user.id
    )  # Phase 40: re-applied after restores
    return watch_privacy.delete(db, user.id, scope="all" if scope == "all" else "history")


# Per user and track: plays = max(event count, max over imported aggregates s of (s.play_count + counted events
# after s.as_of)), the same for skips and listening time, last played = the latest of all (decisions §10: never a sum
# of sources; "150 plays stay 150 plays"). complete/partial counts come from events only. imported_* keep the share
# imported history adds, so milestones and live counters can use native plays only.
_REBUILD_SQL = """
WITH ids AS (SELECT DISTINCT unnest(CAST(:ids AS uuid[])) AS track_id),
ev AS (
    SELECT e.track_id,
           count(*) FILTER (WHERE e.counted) AS plays,
           count(*) FILTER (WHERE e.completed) AS complete,
           count(*) FILTER (WHERE e.counted AND e.ended_at IS NOT NULL AND NOT e.completed) AS partial,
           count(*) FILTER (WHERE e.skipped) AS skips,
           coalesce(sum(e.played_ms), 0) AS ms,
           max(e.started_at) FILTER (WHERE e.counted) AS last_played,
           count(*) FILTER (WHERE e.counted AND e.origin IS NULL) AS native_plays,
           coalesce(sum(e.played_ms) FILTER (WHERE e.origin IS NULL), 0) AS native_ms
    FROM listening_events e JOIN ids ON ids.track_id = e.track_id
    WHERE e.user_id = :user_id
    GROUP BY e.track_id
),
/*sealed*/
agg AS (
    SELECT a.track_id,
           max(a.play_count + after.plays) AS plays,
           max(a.skip_count + after.skips) AS skips,
           max(coalesce(a.listened_ms, 0) + after.ms) AS ms,
           max(a.last_played_at) AS last_played
    FROM imported_play_statistics a
    JOIN ids ON ids.track_id = a.track_id
    CROSS JOIN LATERAL (
        SELECT count(*) FILTER (WHERE e.counted) AS plays, count(*) FILTER (WHERE e.skipped) AS skips,
               coalesce(sum(e.played_ms), 0) AS ms
        FROM listening_events e
        WHERE e.user_id = a.user_id AND e.track_id = a.track_id AND e.started_at > a.as_of
    ) after
    WHERE a.user_id = :user_id
    GROUP BY a.track_id
),
combined AS (
    SELECT coalesce(ev.track_id, agg.track_id) AS track_id,
           greatest(coalesce(ev.plays, 0), coalesce(agg.plays, 0)) AS play_count,
           coalesce(ev.complete, 0) AS complete_count,
           coalesce(ev.partial, 0) AS partial_count,
           greatest(coalesce(ev.skips, 0), coalesce(agg.skips, 0)) AS skip_count,
           greatest(coalesce(ev.ms, 0), coalesce(agg.ms, 0)) AS total_listened_ms,
           greatest(ev.last_played, agg.last_played) AS last_played_at,
           coalesce(ev.native_plays, 0) AS native_plays,
           coalesce(ev.native_ms, 0) AS native_ms
    FROM ev FULL OUTER JOIN agg ON agg.track_id = ev.track_id
)
INSERT INTO user_track_statistics (user_id, track_id, play_count, complete_count, partial_count, skip_count,
                                   total_listened_ms, last_played_at, imported_play_count, imported_listened_ms)
SELECT :user_id, track_id, play_count, complete_count, partial_count, skip_count, total_listened_ms, last_played_at,
       play_count - native_plays, total_listened_ms - native_ms
FROM combined
"""
_REBUILD = text(_REBUILD_SQL.replace("/*sealed*/", ""))
# For people with summarized plays (Phase 43, ``timemachine/sealing.py``): what those months counted per recording and day
# is added to the events. Plays after an imported total was read (``as_of``): by their day, and on that day itself by
# ``sealed_after``, counted when the month was summarized.
_REBUILD_SEALED = text(
    _REBUILD_SQL.replace("ev AS (", "events AS (")
    .replace(
        "/*sealed*/",
        """sealed AS (
    SELECT m.track_id, m.source_key = 'native' AS native, m.month + (d.key::int - 1) AS day,
           coalesce((d.value->'t'->>0)::bigint, 0) AS plays, coalesce((d.value->'t'->>1)::bigint, 0) AS complete,
           coalesce((d.value->'t'->>2)::bigint, 0) AS partial, coalesce((d.value->'t'->>3)::bigint, 0) AS skips,
           coalesce((d.value->>'listened_ms')::bigint, 0) AS ms, m.last_at
    FROM timemachine_months m JOIN ids ON ids.track_id = m.track_id
    CROSS JOIN LATERAL jsonb_each(m.by_day) d
    WHERE m.user_id = :user_id AND m.sealed
),
ev AS (
    SELECT track_id, sum(plays) AS plays, sum(complete) AS complete, sum(partial) AS partial, sum(skips) AS skips,
           sum(ms) AS ms, max(last_played) AS last_played, sum(native_plays) AS native_plays,
           sum(native_ms) AS native_ms
    FROM (
        SELECT * FROM events
        UNION ALL
        SELECT track_id, sum(plays), sum(complete), sum(partial), sum(skips), sum(ms), max(last_at),
               coalesce(sum(plays) FILTER (WHERE native), 0), coalesce(sum(ms) FILTER (WHERE native), 0)
        FROM sealed GROUP BY track_id
    ) both_kinds
    GROUP BY track_id
),""",
    )
    .replace(
        """max(a.play_count + after.plays) AS plays,
           max(a.skip_count + after.skips) AS skips,
           max(coalesce(a.listened_ms, 0) + after.ms) AS ms,""",
        """max(a.play_count + after.plays + summed.plays) AS plays,
           max(a.skip_count + after.skips + summed.skips) AS skips,
           max(coalesce(a.listened_ms, 0) + after.ms + summed.ms) AS ms,""",
    )
    .replace(
        """    ) after
""",
        """    ) after
    CROSS JOIN LATERAL (
        SELECT coalesce(sum(s.plays), 0) + coalesce((a.sealed_after->>0)::bigint, 0) AS plays,
               coalesce(sum(s.skips), 0) + coalesce((a.sealed_after->>1)::bigint, 0) AS skips,
               coalesce(sum(s.ms), 0) + coalesce((a.sealed_after->>2)::bigint, 0) AS ms
        FROM sealed s
        WHERE s.track_id = a.track_id AND s.day > CASE WHEN a.sealed_after IS NULL THEN (a.as_of AT TIME ZONE :tz)::date
          ELSE (date_trunc('month', a.as_of AT TIME ZONE :tz) + interval '1 month - 1 day')::date END
    ) summed
""",
    )
)
REBUILD_CHUNK = 1000


def _user_track_ids(db: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
    """Every track a person has statistics, events, summarized plays or imported play counts for."""
    from sonara.models import ImportedPlayStatistic

    ids: set[uuid.UUID] = set(
        db.scalars(select(UserTrackStatistics.track_id).where(UserTrackStatistics.user_id == user_id))
    )
    ids.update(db.scalars(select(ListeningEvent.track_id).where(ListeningEvent.user_id == user_id,
                                                                ListeningEvent.track_id.isnot(None))
                          .distinct()))  # fmt: skip
    ids.update(db.scalars(select(ImportedPlayStatistic.track_id).where(ImportedPlayStatistic.user_id == user_id,
                                                                       ImportedPlayStatistic.track_id.isnot(None))
                          .distinct()))  # fmt: skip
    ids.update(db.scalars(select(TimeMachineMonth.track_id).where(
        TimeMachineMonth.user_id == user_id, TimeMachineMonth.sealed, TimeMachineMonth.track_id.isnot(None)
    ).distinct()))  # fmt: skip
    return sorted(i for i in ids if i is not None)


def rebuild_track_statistics(db: Session, user_id: uuid.UUID, track_ids: Iterable[uuid.UUID] | None = None, *,
                             commit: bool = False) -> int:  # fmt: skip
    """Recompute per-track play statistics from the listening history and imported play counts (after deleting or
    importing plays), with the combination rule above. ``track_ids`` None: every track of the person. Works in
    chunks of :data:`REBUILD_CHUNK` tracks (one array parameter each, whatever the count); ``commit`` commits after
    each chunk (a large import's final rebuild keeps its transactions short). Returns how many tracks were rebuilt."""
    db.flush()  # plays added through the session count (sessions here don't autoflush)
    ids = (
        _user_track_ids(db, user_id) if track_ids is None else sorted({t for t in track_ids if t is not None})
    )
    tz = db.scalar(select(TimeMachineState.tz).where(TimeMachineState.user_id == user_id,
                                                     TimeMachineState.sealed_before.isnot(None)))  # fmt: skip
    for start in range(0, len(ids), REBUILD_CHUNK):
        chunk = ids[start : start + REBUILD_CHUNK]
        db.execute(delete(UserTrackStatistics).where(UserTrackStatistics.user_id == user_id,
                                                     in_values(UserTrackStatistics.track_id, chunk)))  # fmt: skip
        params = {"user_id": user_id, "ids": chunk}
        db.execute(*((_REBUILD, params) if tz is None else (_REBUILD_SEALED, {**params, "tz": tz})))
        if commit:
            db.commit()
    return len(ids)
