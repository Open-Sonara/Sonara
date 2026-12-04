"""Smart playlists: rule-based playlists whose entries are refreshed automatically.

Matching tracks are materialized as ordinary playlist entries, so playback, sharing and export work as for
any playlist. A smart playlist is marked *dirty* when the library or its metadata changes, and when its
owner listens, likes or rates something; dirty playlists refresh in the background within a few minutes and
right away when opened. Every playlist also refreshes on a schedule (every six hours).

The owner's version preferences apply unless the rules use ``version_type``: excluded versions stay out, and when
the playlist would hold several recordings of one composition (confirmed links) of which one is the preferred kind
(``prefer_types``, or the original with ``prefer_original``), only the preferred one is kept. A shuffled playlist
(sort ``random``) keeps versions of one composition apart when the owner turned on ``separate_versions``, as the
players' shuffle does.
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.ordering import keys_after
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import Genre, Mood, Playlist, PlaylistEntry, SmartPlaylist, Track, User
from sonara.services import playlists as playlist_service
from sonara.services.discovery import rules as rule_engine

logger = logging.getLogger(__name__)
MAX_TRACKS = 5000
SCHEDULED_REFRESH = timedelta(hours=6)


@dataclass(slots=True)
class Config:
    rules: dict[str, Any]
    sort: str
    sort_direction: str
    limit_tracks: int | None
    limit_minutes: int | None


def validate_config(db: Session, *, rules: Any, sort: str, sort_direction: str, limit_tracks: int | None,
                    limit_minutes: int | None) -> Config:  # fmt: skip
    normalized = rule_engine.validate(rules, db)
    if sort not in rule_engine.SORTS:
        raise ValidationFailed({"sort": [f"one of {', '.join(rule_engine.SORTS)}"]})
    if sort_direction not in ("asc", "desc"):
        raise ValidationFailed({"sort_direction": ["asc or desc"]})
    if limit_tracks is not None and not 1 <= limit_tracks <= MAX_TRACKS:
        raise ValidationFailed({"limit_tracks": [f"1-{MAX_TRACKS}"]})
    if limit_minutes is not None and not 1 <= limit_minutes <= 6000:
        raise ValidationFailed({"limit_minutes": ["1-6000"]})
    return Config(normalized, sort, sort_direction, limit_tracks, limit_minutes)


@dataclass(slots=True)
class Evaluation:
    track_ids: list[uuid.UUID]
    matched: int
    duration_ms: int


def evaluate(db: Session, owner_id: uuid.UUID, config: Config, seed: int) -> Evaluation:
    from sonara.services.versions import prefs as version_prefs

    condition = rule_engine.compile_rules(db, config.rules, owner_id)
    base = select(Track.id, Track.duration_ms).where(Track.available.is_(True), condition)
    prefs = version_prefs.load(db, owner_id)
    versions_ruled = rule_engine.mentions(config.rules, "version_type")
    if not versions_ruled:
        # The owner's excluded versions stay out unless the rules ask for versions explicitly.
        excluded = version_prefs.exclusion_filter(prefs)
        if excluded is not None:
            base = base.where(excluded)
    matched = int(db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    cap = min(config.limit_tracks or MAX_TRACKS, MAX_TRACKS)
    prefer = not versions_ruled and prefs.mode in ("prefer_types", "prefer_original")
    ordered = base.order_by(*rule_engine.sort_columns(config.sort, config.sort_direction, owner_id, seed))
    # With a preference, some recordings may give way to a preferred version: read further than the cap.
    rows = db.execute(ordered.limit(MAX_TRACKS if prefer else cap)).all()
    durations = {track_id: duration or 0 for track_id, duration in rows}
    order = [track_id for track_id, _ in rows]
    if prefer:
        order = prefer_versions(db, order, prefs)
    ids: list[uuid.UUID] = []
    total = 0
    budget = config.limit_minutes * 60_000 if config.limit_minutes else None
    for track_id in order[:cap]:
        length = durations[track_id]
        if budget is not None and ids and total + length > budget:
            break
        ids.append(track_id)
        total += length
    if config.sort == "random" and prefs.separate_versions:
        ids = spread_versions(db, ids)
    return Evaluation(ids, matched, total)


def prefer_versions(db: Session, track_ids: list[uuid.UUID], prefs: Any) -> list[uuid.UUID]:
    """Where several recordings of one composition (confirmed links) are listed and at least one is of a kind the
    owner prefers, keep only the preferred one (at the first one's place); other recordings stay as they are."""
    from sonara.services import statistics as stats
    from sonara.services.versions.service import active_types

    works = stats.confirmed_compositions(db, track_ids)
    groups: dict[uuid.UUID, list[uuid.UUID]] = {}
    for track_id in track_ids:
        for work in works.get(track_id, [])[:1]:  # a mashup is grouped with the first song it performs
            groups.setdefault(work, []).append(track_id)
    crowded = {work: ids for work, ids in groups.items() if len(ids) > 1}
    if not crowded:
        return track_ids
    types = active_types(db, [t for ids in crowded.values() for t in ids])
    chosen: dict[uuid.UUID, uuid.UUID] = {}
    for work, ids in crowded.items():
        ranks = {t: prefs.rank(types.get(t, []))[0] for t in ids}
        best = min(ranks.values())
        if (prefs.mode == "prefer_types" and best >= len(prefs.preferred_types)) or (
            prefs.mode == "prefer_original" and best != 0
        ):
            continue  # none of them is the preferred kind: keep them all
        chosen[work] = min(ids, key=lambda t: (ranks[t], ids.index(t)))
    member_of = {t: work for work in chosen for t in crowded[work]}
    out: list[uuid.UUID] = []
    placed: set[uuid.UUID] = set()
    for track_id in track_ids:
        group = member_of.get(track_id)
        if group is None:
            out.append(track_id)
        elif group not in placed:  # the preferred one takes the place of the first recording listed
            placed.add(group)
            out.append(chosen[group])
    return out


def spread_versions(db: Session, track_ids: list[uuid.UUID], gap: int = 8) -> list[uuid.UUID]:
    """The shuffle rule of the players (``spreadVersions`` in the web app): recordings of one composition at least
    ``gap`` places apart where possible, nothing dropped. Compositions as tracks carry them (``composition_id``)."""
    from sonara.services.versions.service import primary_compositions

    works = primary_compositions(db, track_ids)
    if len(set(works.values())) == len(works):
        return track_ids
    out: list[uuid.UUID] = []
    last: dict[uuid.UUID, int] = {}
    pending = list(track_ids)
    while pending:
        pos = len(out)
        pick, best = 0, -1
        for i, track_id in enumerate(pending):
            work = works.get(track_id)
            at = last.get(work) if work is not None else None
            if at is None or pos - at >= gap:
                pick = i
                break
            if pos - at > best:
                pick, best = i, pos - at
        track_id = pending.pop(pick)
        work = works.get(track_id)
        if work is not None:
            last[work] = pos
        out.append(track_id)
    return out


def _config(sp: SmartPlaylist) -> Config:
    return Config(sp.rules, sp.sort, sp.sort_direction, sp.limit_tracks, sp.limit_minutes)


def refresh(db: Session, playlist: Playlist, sp: SmartPlaylist) -> bool:
    """Re-evaluate the rules and rewrite the entries if they changed. Returns True when they changed."""
    try:
        result = evaluate(db, playlist.owner_id, _config(sp), sp.random_seed)
    except SonaraError as exc:  # e.g. a genre the rules use was deleted
        sp.error = exc.message[:500]
        sp.dirty = False
        sp.refreshed_at = utcnow()
        db.flush()
        return False
    current = list(
        db.scalars(
            select(PlaylistEntry.track_id)
            .where(PlaylistEntry.playlist_id == playlist.id)
            .order_by(PlaylistEntry.position)
        )
    )
    changed = current != result.track_ids
    if changed:
        db.execute(delete(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id))
        positions = keys_after(None, len(result.track_ids))
        rows = [{"id": uuid7(), "playlist_id": playlist.id, "track_id": t, "position": p,
                 "added_by_id": playlist.owner_id} for t, p in zip(result.track_ids, positions, strict=True)]  # fmt: skip
        for start in range(0, len(rows), 1000):
            db.execute(insert(PlaylistEntry).values(rows[start : start + 1000]))
        db.flush()
        playlist_service._touch(db, playlist)
    sp.matched, sp.error, sp.dirty, sp.refreshed_at = result.matched, None, False, utcnow()
    db.flush()
    return changed


def get(db: Session, user: User, playlist_id: uuid.UUID) -> tuple[Playlist, SmartPlaylist]:
    playlist = playlist_service.get_visible(db, playlist_id, user)
    sp = db.get(SmartPlaylist, playlist.id)
    if playlist.kind != "smart" or sp is None:
        raise NotFound("Smart playlist not found.")
    return playlist, sp


def get_own(db: Session, user: User, playlist_id: uuid.UUID) -> tuple[Playlist, SmartPlaylist]:
    playlist, sp = get(db, user, playlist_id)
    if playlist.owner_id != user.id:
        raise Forbidden("Only the owner can change this smart playlist.")
    return playlist, sp


def create(db: Session, user: User, *, name: str, description: str, folder_id: uuid.UUID | None, visibility: str,
           config: Config) -> tuple[Playlist, SmartPlaylist]:  # fmt: skip
    playlist = playlist_service.create_playlist(db, user, name=name, description=description, folder_id=folder_id,
                                                visibility=visibility)  # fmt: skip
    playlist.kind = "smart"
    sp = SmartPlaylist(playlist_id=playlist.id, rules=config.rules, sort=config.sort,
                       sort_direction=config.sort_direction, limit_tracks=config.limit_tracks,
                       limit_minutes=config.limit_minutes, random_seed=random.randint(1, 2**31 - 1))  # noqa: S311  # fmt: skip
    db.add(sp)
    db.flush()
    refresh(db, playlist, sp)
    return playlist, sp


def update_config(db: Session, playlist: Playlist, sp: SmartPlaylist, config: Config) -> None:
    sp.rules, sp.sort, sp.sort_direction = config.rules, config.sort, config.sort_direction
    sp.limit_tracks, sp.limit_minutes = config.limit_tracks, config.limit_minutes
    refresh(db, playlist, sp)


def reshuffle(db: Session, playlist: Playlist, sp: SmartPlaylist) -> None:
    sp.random_seed = random.randint(1, 2**31 - 1)  # noqa: S311 - ordering, not security
    refresh(db, playlist, sp)


def ensure_fresh(db: Session, playlist: Playlist, viewer: User | None = None) -> None:
    """Refresh a dirty or stale smart playlist when its owner opens it (in their own, possibly restricted,
    session). Other viewers see the last refresh; the scheduled job catches up within minutes."""
    if playlist.kind != "smart" or (viewer is not None and viewer.id != playlist.owner_id):
        return
    sp = db.get(SmartPlaylist, playlist.id)
    if sp is None:
        return
    stale = sp.refreshed_at is None or sp.refreshed_at < utcnow() - SCHEDULED_REFRESH
    if sp.dirty or stale:
        refresh(db, playlist, sp)


def mark_dirty(db: Session, *, owner_id: uuid.UUID | None = None) -> None:
    """The library changed (no owner) or one person's listening data changed (their playlists)."""
    stmt = update(SmartPlaylist).values(dirty=True)
    if owner_id is not None:
        stmt = stmt.where(
            SmartPlaylist.playlist_id.in_(select(Playlist.id).where(Playlist.owner_id == owner_id))
        )
    db.execute(stmt.execution_options(synchronize_session=False))


def refresh_due(*, limit: int = 200) -> int:
    session_factory = get_sessionmaker()
    with session_factory() as db:
        ids = list(
            db.scalars(
                select(SmartPlaylist.playlist_id)
                .where(
                    or_(
                        SmartPlaylist.dirty.is_(True),
                        SmartPlaylist.refreshed_at.is_(None),
                        SmartPlaylist.refreshed_at < utcnow() - SCHEDULED_REFRESH,
                    )
                )
                .order_by(SmartPlaylist.refreshed_at.nulls_first())
                .limit(limit)
            )
        )
    done = 0
    for playlist_id in ids:
        with session_factory() as db:
            playlist = db.get(Playlist, playlist_id)
            sp = db.get(SmartPlaylist, playlist_id)
            if playlist is None or sp is None:
                continue
            from sonara.services import restrictions

            owner = db.get(User, playlist.owner_id)
            if owner is not None:
                restrictions.apply(db, owner)  # match only what the owner may see
                db.expire_all()
                playlist = db.get(Playlist, playlist_id)
                sp = db.get(SmartPlaylist, playlist_id)
                if playlist is None or sp is None:
                    continue
            try:
                refresh(db, playlist, sp)
                db.commit()
                done += 1
            except Exception:
                logger.exception("smart playlist refresh failed", extra={"playlist_id": str(playlist_id)})
                db.rollback()
    return done


# --- templates ---------------------------------------------------------------------------------------------------


def templates(db: Session) -> list[dict[str, Any]]:
    """The specification's example smart playlists, built from this library's genres and moods."""
    genre = {slug: str(gid) for gid, slug in db.execute(select(Genre.id, Genre.slug)).all()}
    mood = {slug: str(mid) for mid, slug in db.execute(select(Mood.id, Mood.slug)).all()}

    def any_of(field: str, ids: list[str | None]) -> dict[str, Any]:
        return {"match": "any", "rules": [{"field": field, "op": "eq", "value": i} for i in ids if i]}

    out: list[dict[str, Any]] = [
        {"name": "Recently Added", "description": "Tracks added in the last 30 days.", "sort": "added",
         "rules": {"match": "all", "rules": [{"field": "added", "op": "in_last", "value": 30}]}},
        {"name": "Forgotten Favorites", "description": "Liked tracks you haven't played in 90 days.", "sort": "random",
         "rules": {"match": "all", "rules": [{"field": "favorite", "op": "eq", "value": True},
                                             {"field": "last_played", "op": "not_in_last", "value": 90}]}},
        {"name": "My 2000s Collection", "description": "Released between 2000 and 2009.", "sort": "year",
         "rules": {"match": "all", "rules": [{"field": "year", "op": "between", "value": 2000, "value2": 2009}]}},
        {"name": "Hidden Gems", "description": "Rated 4 or more with fewer than five plays.", "sort": "rating",
         "rules": {"match": "all", "rules": [{"field": "rating", "op": "gt", "value": 3},
                                             {"field": "play_count", "op": "lt", "value": 5}]}},
    ]  # fmt: skip
    gaming = any_of("genre", [genre.get("electronic"), genre.get("rock")])
    if gaming["rules"]:
        out.append({"name": "Gaming Mix", "description": "Electronic or rock music with high energy.", "sort": "random",
                    "rules": {"match": "all", "rules": [gaming, {"field": "energy", "op": "gt", "value": 0.7}]}})  # fmt: skip
    late = any_of("genre", [genre.get("ambient"), genre.get("jazz")])
    late["rules"] += any_of("mood", [mood.get("relaxed")])["rules"]
    if late["rules"]:
        out.append({"name": "Late Night", "description": "Low-energy ambient, jazz or chill music.", "sort": "random",
                    "rules": {"match": "all", "rules": [late, {"field": "energy", "op": "lt", "value": 0.4}]}})  # fmt: skip
    out.append({"name": "Workout Mix", "description": "High energy at workout tempos.", "sort": "random",
                "rules": {"match": "all", "rules": [{"field": "energy", "op": "gt", "value": 0.7},
                                                    {"field": "bpm", "op": "between", "value": 115, "value2": 165}]}})  # fmt: skip
    out.extend(collection_templates(db))
    for item in out:
        item.setdefault("sort_direction", "desc")
    return out


def collection_templates(db: Session) -> list[dict[str, Any]]:
    """Phase 35 (§51.28): the official smart playlists over Sonara Collections. Each is offered only when the rule
    fields it uses exist on this server and its rules validate (album completeness, album type, collections and cloud
    copies come with the collection fields), so nothing that can't work is listed. Smart playlists hold library
    tracks only, so recordings that aren't in the library never reach a queue. Offline copies live on each device,
    so "Available Offline Collection" can't be a server-side smart playlist and isn't offered."""
    from sonara.core.errors import ValidationFailed
    from sonara.services.discovery import rules as rule_engine

    year = utcnow().year
    completion = rule_engine.FIELDS.get("album_completion")
    scale = (
        1.0
        if completion is not None and completion.maximum is not None and completion.maximum <= 1
        else 100.0
    )

    def cond(field: str, op: str, value: Any = None, value2: Any = None) -> dict[str, Any]:
        out: dict[str, Any] = {"field": field, "op": op}
        if value is not None:
            out["value"] = value
        if value2 is not None:
            out["value2"] = value2
        return out

    candidates: list[dict[str, Any]] = [
        {"name": "Recently Completed Albums", "sort": "added",
         "description": "Tracks added in the last 30 days to albums you now own completely.",
         "rules": [cond("album_complete", "eq", True), cond("added", "in_last", 30)]},
        {"name": "Almost Complete Albums", "sort": "album", "sort_direction": "asc",
         "description": "Albums you own at least three quarters of, but not all.",
         "rules": [cond("album_completion", "between", 0.75 * scale, 0.99 * scale), cond("album_complete", "eq", False)]},
        {"name": "Recently Acquired Missing Songs", "sort": "added",
         "description": "Recordings added in the last 30 days that one of your collections wanted.",
         "rules": [cond("collection", "not_empty"), cond("added", "in_last", 30)]},
        {"name": "Original Recordings", "sort": "artist", "sort_direction": "asc",
         "description": "Recordings marked as the original version of their song.",
         "rules": [cond("version_type", "eq", "original")]},
        {"name": "Favorite Artists' Discographies", "sort": "year", "sort_direction": "asc",
         "description": "Everything in the library by artists you liked, oldest release first.",
         "rules": [cond("artist_liked", "eq", True)]},
        {"name": "Newly Released Music", "sort": "added",
         "description": f"Music released in {year - 1} or {year}.",
         "rules": [cond("year", "between", year - 1, year)]},
        {"name": "Exclusive Bonus Tracks", "sort": "album", "sort_direction": "asc",
         "description": "Bonus tracks that only some editions of an album have.",
         "rules": [cond("bonus_track", "eq", True)]},
        {"name": "Alternative Versions Collection", "sort": "random",
         "description": "Covers, remixes, live recordings and other versions.",
         "rules": [cond("version_type", "not_empty")]},
        {"name": "Complete Soundtracks", "sort": "album", "sort_direction": "asc",
         "description": "Soundtrack albums you own completely.",
         "rules": [cond("album_type", "eq", "soundtrack"), cond("album_complete", "eq", True)]},
        {"name": "Available Cloud Collection", "sort": "added",
         "description": "Recordings with a verified copy on cloud storage.",
         "rules": [cond("cloud_replica", "eq", True)]},
    ]  # fmt: skip
    out = []
    for item in candidates:
        tree = {"match": "all", "rules": item.pop("rules")}
        if any(c["field"] not in rule_engine.FIELDS for c in tree["rules"]):
            continue
        try:
            item["rules"] = rule_engine.validate(tree, db)
        except ValidationFailed:
            continue
        item["collections"] = True
        out.append(item)
    return out
