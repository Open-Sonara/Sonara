"""Monitoring translation and activation (builder MC; decisions §9, §12, spec §54.28, §54.30).

:func:`write_monitors` turns ``MonitorRecord`` s (Lidarr, bundles, streaming follows) into Sonara's own monitoring,
**paused** until a person reviews it, and is the ``monitoring`` and ``collections`` categories' writer:

==============  ===================================================================================================
record kind     becomes
==============  ===================================================================================================
``artist``      monitoring on the person's ``followed_artists`` row (by library artist, MusicBrainz id or provider
                id; created without following unless ``options.followed``), paused ``imported``, automatic
                acquisition ``disabled``; its artist collection is created paused (origin ``migration``).
                ``options``: ``mode`` (a Sonara mode) or ``monitor_new_items`` (Lidarr: all, new, none) and
                ``monitor_existing``, ``release_types`` (Lidarr album types, mapped), ``followed``.
                ``monitored`` false: only followed when ``options.followed``, else skipped.
``release``     a ``release_group`` collection (by release-group MusicBrainz id, from Sonara's catalog or a library
                album), paused, acquisition off. Unknown to Sonara's catalog: a review item (never a made-up
                release).
``label``       a Watch label target (MusicBrainz label id, or a unique name), created paused ``imported``.
``collection``  ``options.collection`` (a portable ``sonara-collection`` file: a paused collection, monitoring and
                acquisition off, ``needs_review``), ``options.profile`` (Lidarr's ``monitorNewItems``, root-folder
                monitor option and metadata profile: a **suggested** monitoring profile, ``needs_review``,
                acquisition "suggest") and ``options.subscription`` (``{url, name?, mode?}``: an external playlist
                subscription created **disabled**, acquisition ``none``, without its first sync: MX32).
==============  ===================================================================================================

The plan's category option ``follow_artists`` (``plan.categories.monitoring.options``) also follows every artist the
source lists, as ``options.followed`` does for one (the monitoring still starts paused).

Monitoring already in Sonara (Collections or Watch, same catalog identity) is never duplicated or changed
(``duplicates_prevented``); what a run already imported is recognized by its mapping. Rows over a person's caps
(monitored artists and releases, follows, targets: MD16, MX23) become ``over_limit`` review items instead of
failing the batch. Completeness is never copied: Collections recalculates it against this library.

"Review imported monitoring": :func:`activation_preview` (what would start, the requests it would cost per day and
week, the caps, and the acquisition effects: none, automatic acquisition stays off) and :func:`activate`, which resumes
the chosen kinds **staggered** (MX47): first checks are spread evenly over a window long enough to stay within half of
``collections.catalog_requests_per_day`` and never longer than the refresh interval, at most :data:`ACTIVATE_PER_CALL`
rows per call.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Collection,
    CollectionProfile,
    ExternalCatalogReference,
    FollowedArtist,
    MigrationJob,
    MigrationJournalEntry,
    MonitoringTarget,
    ReleaseGroup,
    SourceSubscription,
    User,
)
from sonara.services.migrate import mappings, reviews
from sonara.services.migrate.engine import BatchResult, PreviewContext, StageContext

PAUSE = "imported"
ACTIVATE_PER_CALL = 500
BUDGET_SHARE = 0.5  # first checks use at most this share of the daily catalog budget
ARTIST_REQUESTS = 2  # an artist check: its discography listing, then what changed (an estimate, shown as one)
RELEASE_REQUESTS = 1
TARGET_REQUESTS = 1
ACTIVATION_KINDS = ("artists", "releases", "targets", "subscriptions", "collections")
# over a limit: the next run (Retry) monitors it once there's room, or the person skips it
REVIEW_ACTIONS = ["retry", "skip", "defer", "dismiss"]
# Lidarr's album types (primary and secondary) as Sonara's release words
LIDARR_TYPES = {"album": "album", "ep": "ep", "single": "single", "broadcast": "broadcast", "other": "other",
                "live": "live", "compilation": "compilation", "soundtrack": "soundtrack", "remix": "remix",
                "dj-mix": "dj_mix", "mixtape/street": "mixtape", "demo": "demo", "spokenword": "spokenword",
                "interview": "interview", "audiobook": "audiobook", "audio drama": "audio_drama",
                "field recording": "field_recording"}  # fmt: skip
SECONDARY_WORDS = ("live", "compilation", "soundtrack", "remix", "dj_mix", "mixtape", "demo", "spokenword",
                   "interview", "audiobook", "audio_drama", "field_recording")  # fmt: skip
# Lidarr's root-folder "monitor" option as Sonara monitoring (mode, existing, future)
MONITOR_OPTIONS = {"all": ("full", True, True), "future": ("future", False, True), "missing": ("existing", True, False),
                   "existing": ("existing", True, False), "latest": ("future", False, True),
                   "first": ("existing", True, False), "none": ("manual", False, False)}  # fmt: skip


# --- helpers ------------------------------------------------------------------------------------------------------


def _key(record: Any) -> str:
    return f"{record.kind}:{record.source_id}"[:500]


def _mbid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except (ValueError, TypeError):
        return None


def _release_types(raw: Any) -> list[str]:
    out: list[str] = []
    for value in raw or []:
        word = LIDARR_TYPES.get(str(value).strip().lower(), str(value).strip().lower())
        if word in LIDARR_TYPES.values() and word not in out:
            out.append(word)
    return out


def artist_settings(options: dict[str, Any]) -> dict[str, Any]:
    """Sonara monitoring settings for an imported artist (acquisition always ``disabled`` until reviewed)."""
    from sonara.services.collections.monitoring import ARTIST_MODES

    settings: dict[str, Any] = {"acquisition_mode": "disabled"}
    mode = options.get("mode")
    if mode in ARTIST_MODES:
        settings["mode"] = mode
    else:
        new_items = str(options.get("monitor_new_items") or "").lower()
        future = new_items in ("all", "new") if new_items else bool(options.get("monitor_future", True))
        existing = bool(options.get("monitor_existing", False))
        settings["mode"] = "full" if future and existing else ("future" if future else
                                                               ("existing" if existing else "manual"))  # fmt: skip
        settings["future"], settings["existing"] = future, existing
    types = _release_types(options.get("release_types"))
    if types:
        settings["release_types"] = types
    return settings


def profile_settings(options: dict[str, Any]) -> dict[str, Any]:
    """A suggested monitoring profile from Lidarr's defaults (``monitor_new_items``, ``monitor_option``,
    ``primary_types``, ``secondary_types``): acquisition only suggested, nothing downloads on its own."""
    option = str(options.get("monitor_option") or "").lower()
    mode, existing, future = MONITOR_OPTIONS.get(option, ("future", False, True))
    new_items = str(options.get("monitor_new_items") or "").lower()
    if new_items == "none":
        future = False
        mode = "existing" if existing else "manual"
    elif new_items in ("all", "new") and existing:
        mode, future = "full", True
    settings: dict[str, Any] = {
        "mode": mode,
        "existing": existing,
        "future": future,
        "acquisition_mode": "suggest",
    }
    primary = _release_types(options.get("primary_types"))
    if primary:
        settings["release_types"] = primary
    if options.get("secondary_types") is not None:  # the secondary types allowed ("Studio": none)
        allowed = set(_release_types(options.get("secondary_types")))
        excluded = [w for w in SECONDARY_WORDS if w not in allowed]
        if excluded:
            settings["excluded_release_types"] = excluded
    return settings


class _Room:
    """What one person may still add in this batch (MD16): monitored artists and releases, follows, targets."""

    def __init__(self, db: Session, user: User) -> None:
        from sonara.services.collections import monitoring
        from sonara.services.collections.base import settings as collection_settings
        from sonara.services.watch import base as watch_base
        from sonara.services.watch import usage

        cfg, wcfg = collection_settings(db), watch_base.settings(db)
        self.artists = cfg.max_monitored_artists_per_user - monitoring.monitored_count(db, user.id)
        self.releases = cfg.max_monitored_releases_per_user - monitoring.monitored_release_count(db, user.id)
        self.follows = wcfg.max_followed_artists_per_user - usage.count(db, user.id, "follow")
        self.targets = wcfg.max_targets_per_user - usage.count(db, user.id, "targets")
        self.labels = int(getattr(wcfg, usage.CAP_SETTINGS["label"])) - usage.count(db, user.id, "label")


def _over_limit(ctx: StageContext, user: User, record: Any, what: str, maximum: int | None, result: BatchResult,
                mapping_id: uuid.UUID | None = None) -> None:  # fmt: skip
    made = reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=user.id, kind="over_limit",
                       source_key=_key(record), category=ctx.category,
                       payload={"name": record.name, "kind": record.kind, "musicbrainz_id": record.musicbrainz_id,
                                "limit": what, "maximum": maximum, "entity_type": "monitor",
                                "source_user_id": ctx.scope.source_user_id,
                                "message": f"Over your limit of {what}: monitor it after making room."},
                       actions=REVIEW_ACTIONS, mapping_id=mapping_id)  # fmt: skip
    result.review += int(made is not None)


def _unsupported(ctx: StageContext, user: User, record: Any, message: str, result: BatchResult, *,
                 actions: list[str] | None = None, **extra: Any) -> None:  # fmt: skip
    made = reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=user.id,
                       kind="unsupported_monitoring_rule", source_key=_key(record), category=ctx.category,
                       payload={"name": record.name, "kind": record.kind, "musicbrainz_id": record.musicbrainz_id,
                                "message": message, "entity_type": "monitor",
                                "source_user_id": ctx.scope.source_user_id, **extra},
                       actions=actions or ["skip", "defer", "dismiss"])  # fmt: skip
    result.review += int(made is not None)


def _map(ctx: StageContext, record: Any, dest_type: str, dest_id: uuid.UUID | None, *, state: str = "exact",
         method: str = "mbid", **details: Any) -> uuid.UUID:  # fmt: skip
    mapping = mappings.upsert(ctx.db, ctx.source.id, "monitor", _key(record),
                              source_user_id=ctx.scope.source_user_id, dest_type=dest_type, dest_id=dest_id,
                              state=state, method=method, source_hash=mappings.source_hash(record),
                              details={"kind": record.kind, "name": record.name[:200], "category": ctx.category,
                                       **details},
                              job_id=ctx.job.id)  # fmt: skip
    return mapping.id


_DEST_TABLES = {"followed_artist": FollowedArtist, "collection": Collection, "monitoring_target": MonitoringTarget,
                "collection_profile": CollectionProfile, "subscription": SourceSubscription}  # fmt: skip


def _already(ctx: StageContext, mapping: Any) -> bool:
    """Whether an earlier run imported this record and its row is still there (a record waiting in the review queue,
    such as a follow created while monitoring was over the limit, isn't done: Retry monitors it)."""
    if mapping is None or mapping.dest_id is None or mapping.state == "review":
        return False
    model = _DEST_TABLES.get(str(mapping.dest_type))
    return model is not None and ctx.db.get(model, mapping.dest_id) is not None


# --- the writer ---------------------------------------------------------------------------------------------------


def write_monitors(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Write ``MonitorRecord`` s as paused Sonara monitoring for the scope's person (see the module docstring)."""
    result = BatchResult()
    db = ctx.db
    user = db.get(User, ctx.user_id) if ctx.user_id else None
    if user is None or not user.is_active:
        for record in records:
            result.fail(_key(record), "No active Sonara account receives this data.", "MonitorRecord")
        return result
    known = mappings.get_many(db, ctx.source.id, "monitor", [_key(r) for r in records],
                              source_user_id=ctx.scope.source_user_id)  # fmt: skip
    room = _Room(db, user)
    for record in records:
        mapping = known.get(_key(record))
        if mappings.skipped(mapping):
            result.skipped += 1
            continue
        if _already(ctx, mapping):
            result.matched += 1
            continue
        try:
            with db.begin_nested():
                _write_one(ctx, user, record, room, result)
        except SonaraError as exc:
            result.fail(_key(record), exc.message, "MonitorRecord")
    return result


def _write_one(ctx: StageContext, user: User, record: Any, room: _Room, result: BatchResult) -> None:
    if record.kind == "artist":
        _artist(ctx, user, record, room, result)
    elif record.kind == "release":
        _release(ctx, user, record, room, result)
    elif record.kind == "label":
        _label(ctx, user, record, room, result)
    elif record.kind == "collection":
        _collection(ctx, user, record, result)
    else:
        result.fail(_key(record), f"Unknown kind of monitoring: {record.kind}.", "MonitorRecord")


def _monitoring_on(db: Session) -> tuple[bool, str | None]:
    from sonara.services.collections.base import settings as collection_settings

    cfg = collection_settings(db)
    if not cfg.enabled:
        return False, "Sonara Collections is turned off on this server."
    if not cfg.monitoring_enabled:
        return False, "Monitoring is turned off on this server (Collections → Settings)."
    return True, None


def _artist(ctx: StageContext, user: User, record: Any, room: _Room, result: BatchResult) -> None:
    from sonara.services.collections import monitoring
    from sonara.services.external_discovery import following

    db = ctx.db
    options = dict(record.options or {})
    # the record says so, or the plan's ``monitoring`` option ``follow_artists`` (follow every artist the source lists)
    want_follow = bool(options.get("followed")) or bool(
        ((ctx.options or {}).get("options") or {}).get("follow_artists")
    )
    if not record.monitored and not want_follow:
        result.skipped += 1
        return
    mbid = _mbid(record.musicbrainz_id)
    provider, external_id = next(iter((record.provider_ids or {}).items()), (None, None))
    artist, title, mbid = following._identity(
        db, name=record.name, artist_id=None, musicbrainz_artist_id=mbid
    )
    row = following.find(db, user.id, artist=artist, musicbrainz_artist_id=mbid, provider=provider,
                         external_id=external_id, name=title)  # fmt: skip
    method = "mbid" if mbid else ("provider_id" if provider else "metadata")
    if row is not None and (row.monitoring != "disabled" or not record.monitored):
        if want_follow and not row.followed and room.follows > 0:
            following.start_following(db, user, row)
            room.follows -= 1
        # already monitored in Collections or Watch: left as the person set it
        result.duplicates_prevented += 1
        _map(ctx, record, "followed_artist", row.id, method=method, existing=True)
        return
    created = row is None
    before = None if row is None else {"monitoring": row.monitoring, "followed": row.followed,
                                       "monitoring_paused_at": row.monitoring_paused_at,
                                       "monitoring_paused_reason": row.monitoring_paused_reason}  # fmt: skip
    if want_follow and (row is None or not row.followed):
        if room.follows <= 0:
            _over_limit(ctx, user, record, "followed artists", None, result)
            return
        row = following.follow(db, user, name=title, artist_id=artist.id if artist else None, provider=provider,
                               external_id=external_id, musicbrainz_artist_id=mbid)  # fmt: skip
        room.follows -= 1
    if not record.monitored:  # only followed
        assert row is not None
        _journal_follow(ctx, row, created, before, record)
        result.imported += 1
        return
    on, why = _monitoring_on(db)
    if not on or not user.has_permission("collections.use"):
        reason = why or "This account can't monitor artists (it needs collections.use)."
        if row is not None and created:
            _journal_follow(ctx, row, True, None, record)
        _unsupported(ctx, user, record, reason + " The monitoring waits here until it can start.", result,
                     actions=["retry", "skip", "defer", "dismiss"])  # fmt: skip
        return
    if room.artists <= 0:
        mapping_id = None
        if row is not None and created:
            _journal_follow(ctx, row, True, None, record)
            mapping_id = _map(ctx, record, "followed_artist", row.id, method=method, state="review")
        _over_limit(ctx, user, record, "monitored artists", None, result, mapping_id)
        return
    if row is None:
        row = following.monitor_row(db, user, artist_id=artist.id if artist else None, musicbrainz_artist_id=mbid,
                                    provider=provider, external_id=external_id, name=title)  # fmt: skip
    collection_before = row.collection_id
    monitoring.monitor_follow(db, user, row, artist_settings(options), origin="migration", actor_id=None,
                              paused=PAUSE)  # fmt: skip
    room.artists -= 1
    _journal_follow(ctx, row, created, before, record)
    if row.collection_id is not None and row.collection_id != collection_before:
        collection = db.get(Collection, row.collection_id)
        if collection is not None and collection.origin == "migration":
            ctx.journal("created", "collections", collection.id)
    _map(ctx, record, "followed_artist", row.id, method=method, profile_source_id=record.profile_source_id)
    result.imported += 1


def _journal_follow(ctx: StageContext, row: FollowedArtist, created: bool, before: dict[str, Any] | None,
                    record: Any) -> None:  # fmt: skip
    if created:
        ctx.journal("created", "followed_artists", row.id)
    else:
        ctx.journal("updated", "followed_artists", row.id, before=before or {})


def _group_for(db: Session, mbid: uuid.UUID | None) -> uuid.UUID | None:
    """The release group of a release-group MusicBrainz id: Sonara's catalog, or a library album of it."""
    if mbid is None:
        return None
    group_id = db.scalar(
        select(ReleaseGroup.id).where(ReleaseGroup.musicbrainz_release_group_id == mbid).limit(1)
    )
    if group_id is not None:
        return group_id
    album = db.scalar(select(Album).where(Album.musicbrainz_release_group_id == mbid).limit(1))
    if album is None:
        return None
    from sonara.services.collections import monitoring

    group, _ = monitoring.album_group(db, album)
    return group


def _release(ctx: StageContext, user: User, record: Any, room: _Room, result: BatchResult) -> None:
    from sonara.services.collections import monitoring

    db = ctx.db
    if not record.monitored:
        result.skipped += 1
        return
    on, why = _monitoring_on(db)
    if not on or not user.has_permission("collections.use"):
        _unsupported(ctx, user, record, (why or "This account can't monitor releases (it needs collections.use).")
                     + " The monitoring waits here until it can start.", result,
                     actions=["retry", "skip", "defer", "dismiss"])  # fmt: skip
        return
    group_id = _group_for(db, _mbid(record.musicbrainz_id))
    if group_id is None:
        _unsupported(ctx, user, record, "This release isn't in Sonara's catalog yet. It can be monitored once its "
                     "artist's discography is known (monitor the artist, then retry).", result,
                     actions=["retry", "skip", "defer", "dismiss"])  # fmt: skip
        return
    existing = monitoring.group_collection(db, user, group_id)
    if existing is not None and existing.monitoring != "disabled" and existing.state != "archived":
        result.duplicates_prevented += 1
        _map(ctx, record, "collection", existing.id, existing=True)
        return
    if room.releases <= 0:
        _over_limit(ctx, user, record, "monitored releases", None, result)
        return
    collection = monitoring.monitor_release_group(db, user, group_id, {"mode": "selected",
                                                                       "acquisition_mode": "disabled"},
                                                  paused=True, origin="migration")  # fmt: skip
    room.releases -= 1
    if existing is None:
        ctx.journal("created", "collections", collection.id)
    else:
        ctx.journal("updated", "collections", collection.id,
                    before={"monitoring": existing.monitoring, "state": "archived"})  # fmt: skip
    _map(ctx, record, "collection", collection.id)
    result.imported += 1


def _label(ctx: StageContext, user: User, record: Any, room: _Room, result: BatchResult) -> None:
    from sonara.services.watch import targets

    db = ctx.db
    if not record.monitored:
        result.skipped += 1
        return
    if not user.has_permission("collections.use"):
        _unsupported(
            ctx, user, record, "This account can't monitor labels (it needs collections.use).", result
        )
        return
    mbid = _mbid(record.musicbrainz_id)
    if mbid is not None:
        existing = db.scalar(select(MonitoringTarget).where(
            MonitoringTarget.user_id == user.id, MonitoringTarget.kind == "label",
            MonitoringTarget.ref_provider == "musicbrainz", MonitoringTarget.ref_external_id == str(mbid),
            MonitoringTarget.state != "archived"))  # fmt: skip
        if existing is not None:
            result.duplicates_prevented += 1
            _map(ctx, record, "monitoring_target", existing.id, existing=True)
            return
    if room.labels <= 0 or room.targets <= 0:
        _over_limit(ctx, user, record, "monitored labels" if room.labels <= 0 else "monitoring targets", None,
                    result)  # fmt: skip
        return
    subject = {"musicbrainz_label_id": str(mbid)} if mbid else {"name": record.name}
    view = targets.create(db, user, {"kind": "label", "subject": subject, "name": record.name,
                                     "monitoring": "future", "acquisition_mode": "disabled"},
                          origin="migration", paused=PAUSE)  # fmt: skip
    room.labels -= 1
    room.targets -= 1
    ctx.journal("created", "monitoring_targets", view.id)
    _map(ctx, record, "monitoring_target", view.id, method="mbid" if mbid else "metadata")
    result.imported += 1


def _collection(ctx: StageContext, user: User, record: Any, result: BatchResult) -> None:
    from sonara.services.collections import portable
    from sonara.services.collections import profiles as collection_profiles

    db = ctx.db
    options = dict(record.options or {})
    done = False
    if isinstance(options.get("collection"), dict):
        collection, _ = portable.import_file(db, user, options["collection"], origin="migration",
                                             name=record.name or None)  # fmt: skip
        ctx.journal("created", "collections", collection.id)
        _map(ctx, record, "collection", collection.id, method="manual")
        done = True
    if isinstance(options.get("profile"), dict):
        raw = dict(options["profile"])
        name = plain_text(raw.get("name") or record.name, 100) or "Imported monitoring"
        content = {"format": collection_profiles.FORMAT, "format_version": collection_profiles.FORMAT_VERSION,
                   "name": name, "description": f"Suggested from {ctx.source.name}'s monitoring defaults. Review it "
                   "before using it: nothing is acquired automatically.", "settings": profile_settings(raw)}  # fmt: skip
        profile, _ = collection_profiles.import_portable(db, user, content, origin="import", name=name)
        profile.origin = "migration"
        db.flush()
        ctx.journal("created", "collection_profiles", profile.id)
        if not done:
            _map(ctx, record, "collection_profile", profile.id, method="manual")
        done = True
    if isinstance(options.get("subscription"), dict):
        _subscription(ctx, user, record, dict(options["subscription"]), result, mapped=done)
        done = True
    if not done:
        _unsupported(ctx, user, record, "Sonara can't translate this collection setting.", result,
                     options=sorted(options)[:20])  # fmt: skip
        return
    result.imported += 1


def _subscription(ctx: StageContext, user: User, record: Any, raw: dict[str, Any], result: BatchResult, *,
                  mapped: bool) -> None:  # fmt: skip
    from sonara.services import subscriptions

    url = str(raw.get("url") or "").strip()
    if not url:
        raise ValidationFailed({"subscription.url": ["the playlist's address"]})
    schedule, cron = subscriptions.defaults(ctx.db)
    mode = str(raw["mode"]) if raw.get("mode") in ("sync", "snapshot", "metadata_only") else "sync"
    try:
        sub = subscriptions.create(ctx.db, user, url=url, name=plain_text(raw.get("name") or record.name, 200) or None,
                                   mode=mode, acquisition_mode="none", schedule=schedule, cron=cron,
                                   removal_policy="keep", min_duration_s=None, max_duration_s=None, max_entries=500,
                                   enabled=False)  # fmt: skip
    except Conflict as exc:
        existing = (exc.details or {}).get("subscription_id")
        result.duplicates_prevented += 1
        if existing and not mapped:
            _map(ctx, record, "subscription", _mbid(existing), method="provider_id", existing=True)
        return
    if sub.playlist_id is not None:
        # its managed playlist goes with it on rollback, unless someone used or changed it since (the generic rules)
        ctx.journal("created", "playlists", sub.playlist_id)
    ctx.journal("created", "source_subscriptions", sub.id)
    if not mapped:
        _map(ctx, record, "subscription", sub.id, method="provider_id")


# --- previews -----------------------------------------------------------------------------------------------------


def estimate(pctx: PreviewContext) -> Any:
    """The adapter's counts, with what the caps and server settings will do (nothing written)."""
    est = pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)
    if pctx.category != "monitoring" or not est.records:
        return est
    on, why = _monitoring_on(pctx.db)
    if not on:
        est.warnings.append(f"{why} Monitored artists and releases wait in the review queue until it's on.")
    for scope in pctx.users:
        user = pctx.db.get(User, scope.user_id) if scope.user_id else None
        if user is None:
            continue
        room = _Room(pctx.db, user)
        if est.records > room.artists:
            over = est.records - max(0, room.artists)
            est.warnings.append(f"Up to {over} monitored artists or releases are over {user.display_name or user.username}'s "
                                "monitoring limit: they'll wait in the review queue.")  # fmt: skip
            est.review = (est.review or 0) + over
    est.warnings.append("Imported monitoring starts paused, with automatic acquisition off: review it after the "
                        "migration to start it.")  # fmt: skip
    return est


# --- what a job imported ------------------------------------------------------------------------------------------


def _journaled(db: Session, job: MigrationJob, table: str) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    for value in db.scalars(select(MigrationJournalEntry.target_id).where(
            MigrationJournalEntry.job_id == job.id, MigrationJournalEntry.target_table == table,
            MigrationJournalEntry.op.in_(("created", "updated")), MigrationJournalEntry.revert_state.is_(None))
            .order_by(MigrationJournalEntry.created_at, MigrationJournalEntry.id)):  # fmt: skip
        found = _mbid(value)
        if found is not None and found not in ids:
            ids.append(found)
    return ids


def _paused(db: Session, job: MigrationJob, by: User | None) -> dict[str, list[Any]]:
    """The job's imported monitoring still waiting (paused ``imported``, disabled subscriptions, paused
    collections), in the order it was imported; only ``by`` 's own rows unless they hold ``migration.manage``."""
    mine = by is None or by.has_permission("migration.manage")

    def own(owner_id: uuid.UUID | None) -> bool:
        return mine or (by is not None and owner_id == by.id)

    follows = [db.get(FollowedArtist, i) for i in _journaled(db, job, "followed_artists")]
    collections = [db.get(Collection, i) for i in _journaled(db, job, "collections")]
    targets_ = [db.get(MonitoringTarget, i) for i in _journaled(db, job, "monitoring_targets")]
    subs = [db.get(SourceSubscription, i) for i in _journaled(db, job, "source_subscriptions")]
    profiles_ = [db.get(CollectionProfile, i) for i in _journaled(db, job, "collection_profiles")]
    linked = {f.collection_id for f in follows if f is not None and f.collection_id}
    return {
        "artists": [f for f in follows if f is not None and f.monitoring != "disabled"
                    and f.monitoring_paused_reason == PAUSE and own(f.user_id)],
        "releases": [c for c in collections if c is not None and c.kind in ("release", "release_group")
                     and c.state == "paused" and own(c.owner_id)],
        "collections": [c for c in collections if c is not None and c.kind not in ("release", "release_group")
                        and c.id not in linked and c.state == "paused" and own(c.owner_id)],
        "targets": [t for t in targets_ if t is not None and t.state == "paused" and t.paused_reason == PAUSE
                    and own(t.user_id)],
        "subscriptions": [s for s in subs if s is not None and not s.enabled and own(s.owner_id)],
        "profiles": [p for p in profiles_ if p is not None and p.needs_review and own(p.owner_id)],
    }  # fmt: skip


def imported_summary(db: Session, job: MigrationJob) -> dict[str, int]:
    """How much of the job's imported monitoring still waits paused, per kind (the follow-up preview)."""
    return {kind: len(rows) for kind, rows in _paused(db, job, None).items()}


def _target_requests_per_week(targets_: Iterable[MonitoringTarget]) -> float:
    from sonara.services.watch.targets import INTERVALS

    return sum(7 * 24 * 60 / INTERVALS.get(t.kind, 24 * 60) * TARGET_REQUESTS for t in targets_)


def _window_hours(db: Session, first_checks: int) -> int:
    """How long first checks are spread over: within ``BUDGET_SHARE`` of the daily catalog budget, at least an hour,
    never longer than the refresh interval."""
    from sonara.services.collections.base import settings as collection_settings

    cfg = collection_settings(db)
    per_day = max(1, int(cfg.catalog_requests_per_day * BUDGET_SHARE))
    hours = math.ceil(first_checks / per_day * 24) if first_checks else 1
    return max(1, min(int(cfg.refresh_interval_hours), hours))


def _check_job(db: Session, job: MigrationJob, by: User) -> None:
    from sonara.services.migrate import engine

    engine.can_control(by, job)
    if job.kind not in ("import", "sync"):
        raise Conflict("Only imports and syncs bring in monitoring.", details={"reason": "no_monitoring"})


def activation_preview(db: Session, job: MigrationJob, by: User) -> dict[str, Any]:
    """What activating the job's imported monitoring would do: targets, expected requests, acquisition effects."""
    from sonara.services.collections import limits, monitoring
    from sonara.services.collections.base import settings as collection_settings

    _check_job(db, job, by)
    waiting = _paused(db, job, by)
    cfg = collection_settings(db)
    artists, releases, targets_ = waiting["artists"], waiting["releases"], waiting["targets"]
    first = (
        len(artists) * ARTIST_REQUESTS + len(releases) * RELEASE_REQUESTS + len(targets_) * TARGET_REQUESTS
    )
    per_week = ((len(artists) * ARTIST_REQUESTS + len(releases) * RELEASE_REQUESTS) * 168
                / max(1, cfg.refresh_interval_hours) + _target_requests_per_week(targets_))  # fmt: skip
    window = _window_hours(db, first)
    people = {f.user_id for f in artists}
    limits_out = []
    for user_id in sorted(people, key=str):
        active = int(db.scalar(select(func.count()).select_from(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled",
            FollowedArtist.monitoring_paused_at.is_(None))) or 0)  # fmt: skip
        waiting_here = sum(1 for f in artists if f.user_id == user_id)
        room = max(0, cfg.max_monitored_artists_per_user - active)
        limits_out.append({"user_id": user_id, "active": active, "waiting": waiting_here,
                           "maximum": cfg.max_monitored_artists_per_user, "room": room,
                           "over_limit": max(0, waiting_here - room)})  # fmt: skip
    on, why = _monitoring_on(db)
    acquiring = [c for c in waiting["releases"] + waiting["collections"] if c.acquisition_mode != "disabled"]
    return {
        "job_id": job.id,
        "can_activate": on and any(waiting[k] for k in ACTIVATION_KINDS),
        "monitoring_enabled": on, "unavailable_reason": why,
        "items": {kind: len(rows) for kind, rows in waiting.items()},
        "requests": {"first_checks": first, "per_week": round(per_week), "per_day": round(per_week / 7),
                     "daily_budget": cfg.catalog_requests_per_day, "used_today": limits.catalog_used(db),
                     "estimate": True},
        "stagger": {"window_hours": window, "per_call": ACTIVATE_PER_CALL,
                    "refresh_interval_hours": cfg.refresh_interval_hours},
        "limits": limits_out,
        "acquisition": {"automatic": False, "acquiring": len(acquiring),
                        "note": "Automatic acquisition stays off for everything imported. Turn it on per artist, "
                                "release, collection or subscription, or in a monitoring profile, once you've "
                                "reviewed it."},
        "profiles": [{"id": p.id, "name": p.name} for p in waiting["profiles"]],
        "monitored_artists": len(monitoring.monitored_artist_ids(db, by.id)),
    }  # fmt: skip


def _slot(anchor: datetime, window: int, index: int, total: int) -> datetime:
    return anchor + timedelta(seconds=window * 3600 * (index + 0.5) / max(1, total))


def _schedule(refs: Iterable[ExternalCatalogReference], before: dict[tuple[str, str, str], datetime | None],
              slot: datetime) -> None:  # fmt: skip
    """First check at ``slot``, unless the reference is already due earlier for someone else."""
    for ref in refs:
        was = before.get((ref.provider, ref.kind, ref.external_id))
        ref.next_refresh_at = was if was is not None and was <= slot else slot


def _snapshot(refs: Iterable[ExternalCatalogReference]) -> dict[tuple[str, str, str], datetime | None]:
    return {(r.provider, r.kind, r.external_id): r.next_refresh_at for r in refs}


def activate(db: Session, job: MigrationJob, by: User, selection: dict[str, Any]) -> dict[str, Any]:
    """Resume the selected imported monitoring, staggered over the refresh intervals.

    ``selection``: ``kinds`` (default: artists, releases, targets, subscriptions and collections). Each row is resumed
    as its owner, with the owner's permissions and caps (a row over a cap stays paused: ``limited``). Automatic
    acquisition stays off. ``remaining`` > 0: call again for the next :data:`ACTIVATE_PER_CALL`."""
    from sonara.services import audit, subscriptions
    from sonara.services.collections import monitoring
    from sonara.services.collections import service as collection_service
    from sonara.services.migrate import events
    from sonara.services.watch import monitors
    from sonara.services.watch import targets as watch_targets

    _check_job(db, job, by)
    on, why = _monitoring_on(db)
    if not on:
        raise Conflict(
            f"{why} Imported monitoring can start once it's on.", details={"reason": "monitoring_disabled"}
        )
    kinds = selection.get("kinds") or list(ACTIVATION_KINDS)
    if not isinstance(kinds, list) or any(k not in ACTIVATION_KINDS for k in kinds):
        raise ValidationFailed({"selection.kinds": [f"some of {', '.join(ACTIVATION_KINDS)}"]})
    waiting = _paused(db, job, by)
    queue: list[tuple[str, Any]] = [
        (kind, row) for kind in ACTIVATION_KINDS if kind in kinds for row in waiting[kind]
    ]
    # the spread is kept across calls: the same anchor and window for the whole activation
    state = dict((job.intent or {}).get("monitoring_activation") or {})
    now = utcnow()
    if not state.get("anchor"):
        artists, releases, targets_ = waiting["artists"], waiting["releases"], waiting["targets"]
        first = (
            len(artists) * ARTIST_REQUESTS
            + len(releases) * RELEASE_REQUESTS
            + len(targets_) * TARGET_REQUESTS
        )
        state = {"anchor": now.isoformat(), "window_hours": _window_hours(db, first), "done": 0,
                 "total": len(queue)}  # fmt: skip
    anchor = datetime.fromisoformat(str(state["anchor"]))
    window, done, total = int(state["window_hours"]), int(state.get("done") or 0), max(int(state.get("total") or 0),
                                                                                        len(queue))  # fmt: skip
    owners: dict[uuid.UUID, User | None] = {}

    def owner(user_id: uuid.UUID | None) -> User | None:
        if user_id is None:
            return None
        if user_id not in owners:
            owners[user_id] = db.get(User, user_id)
        return owners[user_id]

    counts = dict.fromkeys(ACTIVATION_KINDS, 0)
    limited = 0
    failed: list[dict[str, Any]] = []
    first_at: datetime | None = None
    last_at: datetime | None = None
    capped: set[tuple[str, uuid.UUID]] = set()  # (kind, person) at a cap: the rest of theirs stays paused
    attempts = 0
    remaining = 0
    for kind, row in queue:
        person_id = getattr(row, "user_id", None) or getattr(row, "owner_id", None)
        if person_id is not None and (kind, person_id) in capped:
            limited += 1
            continue
        if attempts >= ACTIVATE_PER_CALL:
            remaining += 1
            continue
        attempts += 1
        slot = max(now, _slot(anchor, window, done, total))
        person = owner(person_id)
        if person is None or not person.is_active:
            failed.append({"kind": kind, "id": row.id, "reason": "The account is gone or disabled."})
            continue
        try:
            with db.begin_nested():
                if kind == "artists":
                    refs = monitoring.follow_refs(db, row, create=True)
                    before = _snapshot(refs)
                    monitors.resume(db, person, row.id)
                    _schedule(monitoring.follow_refs(db, row), before, slot)
                elif kind == "releases":
                    refs = (
                        monitoring.ensure_group_refs(db, row.release_group_id) if row.release_group_id else []
                    )
                    before = _snapshot(refs)
                    collection_service.resume(db, person, row)
                    _schedule(refs, before, slot)
                elif kind == "targets":
                    ref = watch_targets.reference_of(db, row)
                    before = _snapshot([ref] if ref is not None else [])
                    watch_targets.resume(db, person, row.id)
                    if ref is not None:
                        _schedule([ref], before, slot)
                elif kind == "subscriptions":
                    subscriptions.update_subscription(db, person, row, {"enabled": True})
                else:
                    collection_service.resume(db, person, row)
        except Conflict as exc:
            if (exc.details or {}).get("limit"):
                limited += 1
                capped.add((kind, person.id))
            else:
                failed.append({"kind": kind, "id": row.id, "reason": exc.message})
            continue
        except (Forbidden, NotFound, ValidationFailed) as exc:
            failed.append({"kind": kind, "id": row.id, "reason": exc.message})
            continue
        counts[kind] += 1
        done += 1
        first_at = first_at or slot
        last_at = slot
    state.update({"done": done, "total": total, "last_at": now.isoformat()})
    job.intent = {**(job.intent or {}), "monitoring_activation": state}
    audit.record(db, "migration.monitoring_activated", actor=by, target_type="migration_job", target_id=job.id,
                 details={**counts, "limited": limited, "failed": len(failed), "window_hours": window})  # fmt: skip
    db.flush()
    events.job_changed(db, job)
    return {"job_id": job.id, "activated": counts, "limited": limited, "failed": failed[:50], "remaining": remaining,
            "window_hours": window, "first_check_at": first_at, "last_check_at": last_at}  # fmt: skip


# --- suggestions (Flow's "Suggest monitoring") --------------------------------------------------------------------

SUGGEST_MAX = 100


def _suggestion_artists(db: Session, job: MigrationJob, user: User) -> list[tuple[uuid.UUID | None, uuid.UUID | None,
                                                                                    str, str]]:  # fmt: skip
    """(artist id, MusicBrainz id, name, reason) the job's imported data points to for ``user``: artists they follow
    without monitoring, artists they favorited, then their most played artists in the job's imported play counts."""
    from sonara.models import Artist, Favorite, ImportedPlayStatistic, TrackArtist

    out: list[tuple[uuid.UUID | None, uuid.UUID | None, str, str]] = []
    for follow_id in _journaled(db, job, "followed_artists"):
        row = db.get(FollowedArtist, follow_id)
        if row is not None and row.user_id == user.id and row.followed and row.monitoring == "disabled":
            out.append((row.artist_id, row.musicbrainz_artist_id, row.name,
                        "You follow this artist in the source you migrated from."))  # fmt: skip
    prefix = f"{user.id}:artist:"
    favorites = [str(v)[len(prefix):] for v in db.scalars(select(MigrationJournalEntry.target_id).where(
        MigrationJournalEntry.job_id == job.id, MigrationJournalEntry.target_table == "favorites",
        MigrationJournalEntry.op == "created", MigrationJournalEntry.revert_state.is_(None),
        MigrationJournalEntry.target_id.startswith(prefix)).limit(SUGGEST_MAX))]  # fmt: skip
    ids = [i for i in (_mbid(v) for v in favorites) if i is not None]
    if ids:
        for artist in db.scalars(select(Artist).where(Artist.id.in_(ids), Favorite.user_id == user.id,
                                                      Favorite.entity_type == "artist",
                                                      Favorite.entity_id == Artist.id)):  # fmt: skip
            out.append((artist.id, artist.musicbrainz_id, artist.name, "You liked this artist in the source you "
                        "migrated from."))  # fmt: skip
    plays = func.sum(ImportedPlayStatistic.play_count)
    rows = db.execute(select(Artist.id, Artist.musicbrainz_id, Artist.name, plays)
                      .join(TrackArtist, TrackArtist.artist_id == Artist.id)
                      .join(ImportedPlayStatistic, ImportedPlayStatistic.track_id == TrackArtist.track_id)
                      .where(ImportedPlayStatistic.job_id == job.id, ImportedPlayStatistic.user_id == user.id,
                             TrackArtist.role == "primary")
                      .group_by(Artist.id, Artist.musicbrainz_id, Artist.name).having(plays > 0)
                      .order_by(plays.desc(), Artist.id).limit(SUGGEST_MAX)).all()  # fmt: skip
    for artist_id, mbid, name, count in rows:
        out.append((artist_id, mbid, name, f"You played this artist {int(count)} times in the source you migrated "
                    "from."))  # fmt: skip
    return out


def suggest(db: Session, job: MigrationJob, by: User, *, limit: int = 25) -> dict[str, int]:
    """Suggest monitoring for artists the job's imported data points to (Flow's "Suggest monitoring"): proposals in
    the person's Discovery Inbox (``enrollment_proposed``, like automatic enrollment above its confirmation
    threshold), never monitors. Skips artists they monitor, declined, or were suggested in the last 30 days, and
    "Various Artists". ``{suggested, skipped}``."""
    from sonara.services.collections import enroll
    from sonara.services.collections import monitoring as collection_monitoring
    from sonara.services.watch import history as watch_history

    _check_job(db, job, by)
    if not by.has_permission("collections.use"):
        raise Forbidden(
            "Suggesting monitoring needs collections.use.", details={"missing": ["collections.use"]}
        )
    monitored = collection_monitoring.monitored_artist_ids(db, by.id)
    monitored_mb = set(db.scalars(select(FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == by.id, FollowedArtist.monitoring != "disabled",
        FollowedArtist.musicbrainz_artist_id.isnot(None))))  # fmt: skip
    declined = collection_monitoring.declined(db, by.id)
    proposed = enroll._proposed(db, by.id)
    suggested = skipped = 0
    seen: set[str] = set()
    for artist_id, mbid, name, reason in _suggestion_artists(db, job, by):
        keys = {enroll._key(artist_id, None), enroll._key(None, mbid)} - {None}
        if not keys or keys & seen:
            continue
        seen |= {k for k in keys if k}
        if suggested >= max(1, min(int(limit), SUGGEST_MAX)):
            skipped += 1
            continue
        if (artist_id in monitored or (mbid is not None and mbid in monitored_mb) or str(artist_id) in declined
                or keys & proposed or (name or "").strip().casefold() in enroll.SKIP_NAMES):  # fmt: skip
            skipped += 1
            continue
        watch_history.record(db, "enrollment_proposed", user_id=by.id, details={
            "artist_id": str(artist_id) if artist_id else None,
            "musicbrainz_artist_id": str(mbid) if mbid else None, "artist": name, "rule": "migration",
            "reason": reason, "migration_job_id": str(job.id)})  # fmt: skip
        suggested += 1
    return {"suggested": suggested, "skipped": skipped}


def _register() -> None:
    from sonara.services.migrate import engine

    for category in ("monitoring", "collections"):
        engine.register_category(category, estimate=estimate, apply=write_monitors, batch_size=200)


_register()


__all__ = ["ACTIVATE_PER_CALL", "PAUSE", "activate", "activation_preview", "artist_settings", "estimate",
           "imported_summary", "profile_settings", "suggest", "write_monitors"]  # fmt: skip
