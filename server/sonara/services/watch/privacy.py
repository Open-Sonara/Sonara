"""WP: a person's Watch data in the privacy export and delete flows (§53.46): follows, monitoring targets, reminders,
the notification ledger, Discovery Inbox decisions, the music videos Watch showed them (``watch_video_discoveries``),
calendar feeds (never their tokens), Radar snapshots and generated playlists, and their ``collection_history`` rows. Shared catalog facts (release groups, change events,
availability, provider usage) belong to no one and stay.

Deleting comes in two sizes (``DELETE /me/watch-data?scope=…``):

* ``history`` — the monitoring history: the person's history rows with Watch's actions and Collections' monitoring
  ones (``insights.MONITORING_ACTIONS``), reminders that already went out or were cancelled, the notification ledger,
  Discovery Inbox decisions, the music videos Watch showed them (never the videos, their links or a downloaded copy)
  and Radar snapshot playlists. What they follow and monitor stays. Afterwards dismissed
  discoveries can show up again and a notification already sent can come once more.
* ``all`` — the history plus everything they set up: monitoring stops for every artist (``monitoring.stop``: its
  collection is archived, never its music) and the follows go, monitoring targets, all reminders, calendar feeds
  (their links stop working), ``preferences.watch``; generated playlists stay as the person's ordinary smart
  playlists.

Owned music, playlists the person made, likes, listening history and collections they made stay either way.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from sonara.models import (
    CollectionHistory,
    FollowedArtist,
    MonitoringTarget,
    Playlist,
    ReleaseReminder,
    SmartPlaylist,
    User,
    UserPreferences,
    WatchCalendarFeed,
    WatchInboxState,
    WatchNotificationLedger,
    WatchVideoDiscovery,
)
from sonara.services.watch.insights import MONITORING_ACTIONS

Scope = Literal["history", "all"]
SCOPES = ("history", "all")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _id(value: Any) -> str | None:
    return str(value) if value is not None else None


def export(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """The person's Watch data for ``services/privacy.py``'s export (JSON-serializable; no tokens)."""
    follows = [{
        "id": str(f.id), "name": f.name, "artist_id": _id(f.artist_id), "musicbrainz_artist_id": _id(f.musicbrainz_artist_id),
        "provider": f.provider, "external_id": f.external_id, "followed": f.followed, "followed_at": _iso(f.followed_at),
        "notify": f.notify, "monitoring": f.monitoring, "monitoring_started_at": _iso(f.monitoring_started_at),
        "monitoring_paused_reason": f.monitoring_paused_reason, "profile_id": _id(f.profile_id),
        "collection_id": _id(f.collection_id), "acquisition_mode": f.acquisition_mode,
        "overrides": dict(f.overrides or {}), "created_at": _iso(f.created_at),
    } for f in db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user_id)
                          .order_by(FollowedArtist.created_at))]  # fmt: skip
    targets = [{
        "id": str(t.id), "kind": t.kind, "name": t.name, "reference": {"provider": t.ref_provider, "kind": t.ref_kind,
                                                                       "id": t.ref_external_id},
        "module_type": t.module_type, "artist_id": _id(t.artist_id), "composition_id": _id(t.composition_id),
        "filters": dict(t.filters or {}), "profile_id": _id(t.profile_id), "overrides": dict(t.overrides or {}),
        "monitoring": t.monitoring, "acquisition_mode": t.acquisition_mode, "state": t.state,
        "paused_reason": t.paused_reason, "origin": t.origin, "priority": t.priority, "created_at": _iso(t.created_at),
        "paused_at": _iso(t.paused_at), "archived_at": _iso(t.archived_at), "last_matched_at": _iso(t.last_matched_at),
    } for t in db.scalars(select(MonitoringTarget).where(MonitoringTarget.user_id == user_id)
                          .order_by(MonitoringTarget.created_at))]  # fmt: skip
    reminders = [{
        "id": str(r.id), "release_group_id": str(r.release_group_id), "offset_days": r.offset_days,
        "due_on": _iso(r.due_on), "precision": r.precision, "state": r.state, "origin": r.origin,
        "sent_at": _iso(r.sent_at), "created_at": _iso(r.created_at),
    } for r in db.scalars(select(ReleaseReminder).where(ReleaseReminder.user_id == user_id)
                          .order_by(ReleaseReminder.created_at))]  # fmt: skip
    ledger = [{"subject_key": n.subject_key, "event": n.event, "variant": n.variant, "sent_at": _iso(n.sent_at)}
              for n in db.scalars(select(WatchNotificationLedger).where(WatchNotificationLedger.user_id == user_id)
                                  .order_by(WatchNotificationLedger.sent_at))]  # fmt: skip
    inbox = [{"item_key": s.item_key, "state": s.state, "snooze_until": _iso(s.snooze_until),
              "updated_at": _iso(s.updated_at)}
             for s in db.scalars(select(WatchInboxState).where(WatchInboxState.user_id == user_id)
                                 .order_by(WatchInboxState.created_at))]  # fmt: skip
    videos = [{"music_video_id": str(v.music_video_id), "kind": v.kind, "policy": v.policy, "state": v.state,
               "source": v.source, "target_id": _id(v.target_id), "artist_id": _id(v.artist_id),
               "track_id": _id(v.track_id), "message": v.message, "discovered_at": _iso(v.discovered_at),
               "decided_at": _iso(v.decided_at)}
              for v in db.scalars(select(WatchVideoDiscovery).where(WatchVideoDiscovery.user_id == user_id)
                                  .order_by(WatchVideoDiscovery.discovered_at))]  # fmt: skip
    # calendar feeds: never the token, its hash or the encrypted copy
    feeds = [{"id": str(c.id), "name": c.name, "filters": dict(c.filters or {}), "created_at": _iso(c.created_at),
              "last_used_at": _iso(c.last_used_at), "revoked_at": _iso(c.revoked_at)}
             for c in db.scalars(select(WatchCalendarFeed).where(WatchCalendarFeed.user_id == user_id)
                                 .order_by(WatchCalendarFeed.created_at))]  # fmt: skip
    generated = [{"playlist_id": str(pid), "generator": generator, "refresh_hours": hours}
                 for pid, generator, hours in db.execute(
                     select(SmartPlaylist.playlist_id, SmartPlaylist.generator, SmartPlaylist.refresh_hours)
                     .where(SmartPlaylist.generated_for_id == user_id))]  # fmt: skip
    snapshots = [{"playlist_id": str(pid), "name": name, "created_at": _iso(at)}
                 for pid, name, at in db.execute(select(Playlist.id, Playlist.name, Playlist.created_at).where(
                     Playlist.owner_id == user_id, Playlist.kind == "snapshot").order_by(Playlist.created_at))]  # fmt: skip
    history = [{"action": h.action, "at": _iso(h.created_at), "count": h.count, "verified": h.verified,
                "collection_id": _id(h.collection_id), "release_group_id": _id(h.release_group_id),
                "details": dict(h.details or {})}
               for h in db.scalars(select(CollectionHistory).where(CollectionHistory.user_id == user_id,
                                                                   CollectionHistory.action.in_(MONITORING_ACTIONS))
                                   .order_by(CollectionHistory.created_at))]  # fmt: skip
    row = db.get(UserPreferences, user_id)
    preferences = (row.preferences or {}).get("watch") if row is not None else None
    return {"follows": follows, "targets": targets, "reminders": reminders, "notifications_sent": ledger,
            "discovery_inbox": inbox, "video_discoveries": videos, "calendar_feeds": feeds, "generated_playlists": generated,
            "radar_snapshots": snapshots, "history": history,
            "preferences": preferences if isinstance(preferences, dict) else {}}  # fmt: skip


def _count(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def delete(
    db: Session, user_id: uuid.UUID, *, scope: Scope = "all", before: datetime | None = None
) -> dict[str, int]:
    """Delete the person's Watch data (counts per table). Owned music, playlists they made and likes stay.
    ``scope`` ``history``: only the monitoring history (see the module docstring). ``before`` (Phase 40, a deletion
    re-applied after a restore): only rows created before it; generated playlists and ``preferences.watch`` have no
    time and are left as they are."""
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")

    def older(column: Any) -> tuple[Any, ...]:
        return () if before is None else (column < before,)

    counts: dict[str, int] = {}
    counts["history"] = _count(db.execute(sql_delete(CollectionHistory).where(
        CollectionHistory.user_id == user_id, CollectionHistory.action.in_(MONITORING_ACTIONS),
        *older(CollectionHistory.created_at))))  # fmt: skip
    done = ReleaseReminder.state != "pending"
    counts["reminders"] = _count(db.execute(sql_delete(ReleaseReminder).where(
        ReleaseReminder.user_id == user_id, *(() if scope == "all" else (done,)),
        *older(ReleaseReminder.created_at))))  # fmt: skip
    counts["notifications_sent"] = _count(db.execute(sql_delete(WatchNotificationLedger).where(
        WatchNotificationLedger.user_id == user_id, *older(WatchNotificationLedger.sent_at))))  # fmt: skip
    counts["discovery_inbox"] = _count(db.execute(sql_delete(WatchInboxState).where(
        WatchInboxState.user_id == user_id, *older(WatchInboxState.created_at))))  # fmt: skip
    counts["video_discoveries"] = _count(db.execute(sql_delete(WatchVideoDiscovery).where(
        WatchVideoDiscovery.user_id == user_id, *older(WatchVideoDiscovery.created_at))))  # fmt: skip
    snapshots = list(db.scalars(select(Playlist).where(Playlist.owner_id == user_id, Playlist.kind == "snapshot",
                                                       *older(Playlist.created_at))))  # fmt: skip
    for playlist in snapshots:
        db.delete(playlist)
    counts["radar_snapshots"] = len(snapshots)
    if scope == "all":
        counts.update(_delete_setup(db, user_id, before))
    db.flush()
    return counts


def _delete_setup(db: Session, user_id: uuid.UUID, before: datetime | None = None) -> dict[str, int]:
    """What the person set up: follows (monitoring stopped first), targets, calendar feeds, preferences; generated
    playlists become ordinary smart playlists. ``before``: only what was set up before it (nothing timeless)."""
    from sonara.services.collections import monitoring

    def older(column: Any) -> tuple[Any, ...]:
        return () if before is None else (column < before,)

    counts: dict[str, int] = {}
    user = db.get(User, user_id)
    follows = list(db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user_id,
                                                           *older(FollowedArtist.created_at))))  # fmt: skip
    for follow in follows:
        if follow.monitoring != "disabled" and user is not None:
            monitoring.stop(db, user, follow, actor_id=user_id, reason="privacy")
        db.delete(follow)
    db.flush()
    # stopping wrote history rows of its own (stamped with this transaction's time): they go too
    written = () if before is None else (or_(CollectionHistory.created_at < before,
                                             CollectionHistory.created_at >= func.now()),)  # fmt: skip
    db.execute(sql_delete(CollectionHistory).where(CollectionHistory.user_id == user_id,
                                                   CollectionHistory.action.in_(MONITORING_ACTIONS), *written))  # fmt: skip
    counts["follows"] = len(follows)
    counts["targets"] = _count(db.execute(sql_delete(MonitoringTarget).where(
        MonitoringTarget.user_id == user_id, *older(MonitoringTarget.created_at))))  # fmt: skip
    counts["calendar_feeds"] = _count(db.execute(sql_delete(WatchCalendarFeed).where(
        WatchCalendarFeed.user_id == user_id, *older(WatchCalendarFeed.created_at))))  # fmt: skip
    if before is not None:
        return counts
    counts["generated_playlists"] = _count(db.execute(update(SmartPlaylist).where(
        SmartPlaylist.generated_for_id == user_id).values(generator=None, generated_for_id=None, refresh_hours=None)))  # fmt: skip
    row = db.get(UserPreferences, user_id)
    if row is not None and isinstance(row.preferences, dict) and "watch" in row.preferences:
        row.preferences = {k: v for k, v in row.preferences.items() if k != "watch"}
        counts["preferences"] = 1
    else:
        counts["preferences"] = 0
    return counts


__all__ = ["SCOPES", "delete", "export"]
