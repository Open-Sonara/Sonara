"""B3 (acquisition): the acquisition priority engine (§51.19). Scores missing recordings with the weights of settings
``collections.priority_weights`` (favorites, play counts of the person who wants it — never another person's
listening — almost-complete releases, recent releases, missing originals, explicit requests, confidence, available
sources, size, storage and bandwidth) plus ``age_per_day`` so nothing is starved; ``priority_override`` wins.
Fairness is applied when choosing what to submit, not by job priority alone; the score maps into the download job's
-10..10 priority band for dispatch order.

Whose listening counts: the people who want the recording (owners of personal and shared collections that need it,
people whose wishlist entry points at it). For a recording only system collections want, server-wide totals stand in
(no one person's history is used). The factors that read listening data are never shown to anyone but the person
they come from (``missing.get`` shows the viewer's own).

The effective priority is the recording's manual override, else the highest override a collection gave its
requirement, else the score.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Collection,
    CollectionRequirement,
    Favorite,
    MissingOriginalRecord,
    MissingRecording,
    ReleaseEdition,
    ReleaseEditionStats,
    Track,
    TrackArtist,
    UserTrackStatistics,
    WishlistItem,
)
from sonara.services.collections.base import settings

ARTIST_PLAYS = 20  # plays of an artist's recordings that make them "frequently played" for a person
RELEASE_PLAYS = 10
SERVER_FACTOR = 3  # server-wide totals (system collections) need this many times more
ALMOST_COMPLETE = 0.9
RECENT_DAYS = 90
LARGE_MS = 15 * 60 * 1000  # longer than this: a large download
MAX_AGE_DAYS = 3650
PERSONAL = ("favorite_artist", "frequently_played_artist", "frequently_played_release")
_OPEN_ORIGINALS = ("missing", "candidate", "wishlisted", "acquiring", "rejected")
_CLOSED_WISHLIST = ("added", "dismissed")


@dataclass(slots=True)
class _Context:
    """What one batch of recordings needs, read in a few set-based queries."""

    collections: dict[uuid.UUID, list[tuple[uuid.UUID, uuid.UUID | None, str, int, int]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    requirement_overrides: dict[uuid.UUID, int] = field(default_factory=dict)
    wishers: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=lambda: defaultdict(set))
    favorites: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=lambda: defaultdict(set))
    artist_plays: dict[tuple[uuid.UUID, uuid.UUID], int] = field(default_factory=dict)
    artist_plays_total: dict[uuid.UUID, int] = field(default_factory=dict)
    editions: dict[uuid.UUID, tuple[uuid.UUID | None, str | None, int | None]] = field(default_factory=dict)
    album_plays: dict[tuple[uuid.UUID, uuid.UUID], int] = field(default_factory=dict)
    album_plays_total: dict[uuid.UUID, int] = field(default_factory=dict)
    edition_complete: dict[uuid.UUID, float] = field(default_factory=dict)
    originals: set[tuple[str, uuid.UUID]] = field(default_factory=set)
    low_storage: bool = False
    low_bandwidth: bool = False


def job_priority(score_value: int) -> int:
    """The download job priority (-10..10) for a score."""
    return max(-10, min(10, round(score_value / 10)))


def effective(missing: MissingRecording, requirement_override: int | None = None) -> int:
    """The priority a recording is ordered by: its override, a collection's override, else its score."""
    if missing.priority_override is not None:
        return int(missing.priority_override)
    if requirement_override is not None:
        return int(requirement_override)
    return int(missing.priority_score)


def _people(ctx: _Context, missing_id: uuid.UUID) -> tuple[set[uuid.UUID], bool]:
    """(people who want it, whether a system collection wants it)."""
    people = {owner for _, owner, _, _, _ in ctx.collections.get(missing_id, []) if owner is not None}
    people |= ctx.wishers.get(missing_id, set())
    system = any(scope == "system" for _, _, scope, _, _ in ctx.collections.get(missing_id, []))
    return people, system


def _recent(edition: tuple[uuid.UUID | None, str | None, int | None] | None, today: date) -> bool:
    if edition is None:
        return False
    _, released, year = edition
    if released and len(released) >= 10:
        try:
            when = date.fromisoformat(released[:10])
        except ValueError:
            when = None
        if when is not None:
            return today - timedelta(days=RECENT_DAYS) <= when <= today
    return year is not None and year >= today.year and not released


def _load(db: Session, rows: list[MissingRecording], *, environment: bool = True) -> _Context:
    ctx = _Context()
    ids = [m.id for m in rows]
    if not ids:
        return ctx
    for mid, cid, owner, scope, eligible, satisfied, override in db.execute(
        select(CollectionRequirement.missing_recording_id, Collection.id, Collection.owner_id, Collection.scope,
               Collection.eligible_count, Collection.satisfied_count, CollectionRequirement.priority_override)
        .join(Collection, Collection.id == CollectionRequirement.collection_id)
        .where(in_values(CollectionRequirement.missing_recording_id, ids), CollectionRequirement.state == "eligible")
    ):  # fmt: skip
        if mid is None:
            continue
        ctx.collections[mid].append((cid, owner, scope, int(eligible or 0), int(satisfied or 0)))
        if override is not None:
            ctx.requirement_overrides[mid] = max(int(override), ctx.requirement_overrides.get(mid, -1000))
    for mid, uid in db.execute(select(WishlistItem.missing_recording_id, WishlistItem.user_id).where(
            in_values(WishlistItem.missing_recording_id, ids), WishlistItem.status.not_in(_CLOSED_WISHLIST))):  # fmt: skip
        if mid is not None:
            ctx.wishers[mid].add(uid)
    artists = {m.artist_id for m in rows if m.artist_id is not None}
    if artists:
        for uid, aid in db.execute(select(Favorite.user_id, Favorite.entity_id).where(
                Favorite.entity_type == "artist", in_values(Favorite.entity_id, list(artists)))):  # fmt: skip
            ctx.favorites[aid].add(uid)
        for uid, aid, plays in db.execute(
            select(UserTrackStatistics.user_id, TrackArtist.artist_id, func.sum(UserTrackStatistics.play_count))
            .join(TrackArtist, TrackArtist.track_id == UserTrackStatistics.track_id)
            .where(TrackArtist.role == "primary", in_values(TrackArtist.artist_id, list(artists)))
            .group_by(UserTrackStatistics.user_id, TrackArtist.artist_id)
        ):  # fmt: skip
            if aid is None:
                continue
            ctx.artist_plays[(uid, aid)] = int(plays or 0)
            ctx.artist_plays_total[aid] = ctx.artist_plays_total.get(aid, 0) + int(plays or 0)
    editions = {m.edition_id for m in rows if m.edition_id is not None}
    if editions:
        for eid, album_id, released, year in db.execute(select(
                ReleaseEdition.id, ReleaseEdition.album_id, ReleaseEdition.release_date, ReleaseEdition.release_year)
                .where(in_values(ReleaseEdition.id, list(editions)))):  # fmt: skip
            ctx.editions[eid] = (album_id, released, year)
        for stat_edition, expected, owned in db.execute(
            select(ReleaseEditionStats.edition_id, ReleaseEditionStats.expected, ReleaseEditionStats.owned)
            .where(in_values(ReleaseEditionStats.edition_id, list(editions)))
        ):  # fmt: skip
            if stat_edition is not None and expected:
                ctx.edition_complete[stat_edition] = owned / expected
        albums = {a for a, _, _ in ctx.editions.values() if a is not None}
        if albums:
            for uid, album_id, plays in db.execute(
                select(UserTrackStatistics.user_id, Track.album_id, func.sum(UserTrackStatistics.play_count))
                .join(Track, Track.id == UserTrackStatistics.track_id)
                .where(in_values(Track.album_id, list(albums)))
                .group_by(UserTrackStatistics.user_id, Track.album_id)
            ):  # fmt: skip
                if album_id is None:
                    continue
                ctx.album_plays[(uid, album_id)] = int(plays or 0)
                ctx.album_plays_total[album_id] = ctx.album_plays_total.get(album_id, 0) + int(plays or 0)
    mbids = {m.musicbrainz_recording_id for m in rows if m.musicbrainz_recording_id is not None}
    comps = {m.composition_id for m in rows if m.composition_id is not None and m.required_version is None}
    recs = {m.external_recording_id for m in rows if m.external_recording_id is not None}
    if mbids or comps or recs:
        record = MissingOriginalRecord
        conditions = []
        if mbids:
            conditions.append(in_values(record.musicbrainz_recording_id, list(mbids)))
        if comps:
            conditions.append(in_values(record.composition_id, list(comps)))
        if recs:
            conditions.append(in_values(record.candidate_recording_id, list(recs)))
        from sqlalchemy import or_

        for mb, comp, rec in db.execute(select(record.musicbrainz_recording_id, record.composition_id,
                                               record.candidate_recording_id)
                                        .where(record.status.in_(_OPEN_ORIGINALS), or_(*conditions))):  # fmt: skip
            if mb is not None:
                ctx.originals.add(("mb", mb))
            if comp is not None:
                ctx.originals.add(("comp", comp))
            if rec is not None:
                ctx.originals.add(("rec", rec))
    if environment:
        ctx.low_storage, ctx.low_bandwidth = _environment(db)
    return ctx


def _environment(db: Session) -> tuple[bool, bool]:
    """(free space where acquisitions go is under twice the minimum, Sonara Storage's budget holds background
    transfers to that library back)."""
    from sonara.services.collections import limits

    cfg = settings(db)
    root = limits.destination(db)
    if root is None:
        return False, False
    from sonara.services.storage import media as storage_media

    remote = storage_media.is_remote_root(root)
    free = limits.free_space(db, root)
    floor = (cfg.min_cloud_free_gb if remote else cfg.min_free_space_gb) * limits.GB
    low_storage = free is not None and floor > 0 and free < 2 * floor
    low_bandwidth = False
    if remote:
        from sonara.services.storage import budgets

        try:
            location = storage_media.root_location(db, root)
            low_bandwidth = budgets.background_reason(db, provider_id=location.provider_id) is not None
        except Exception:
            low_bandwidth = False
    return low_storage, low_bandwidth


def _factors(db: Session, missing: MissingRecording, ctx: _Context, today: date) -> dict[str, int]:
    w = settings(db).priority_weights
    out: dict[str, int] = {}
    people, system = _people(ctx, missing.id)
    if missing.decision == "approved":
        out["explicit_request"] = w.explicit_request
    if missing.artist_id is not None:
        if people & ctx.favorites.get(missing.artist_id, set()) or (
            system and ctx.favorites.get(missing.artist_id)
        ):
            out["favorite_artist"] = w.favorite_artist
        mine = max((ctx.artist_plays.get((p, missing.artist_id), 0) for p in people), default=0)
        total = ctx.artist_plays_total.get(missing.artist_id, 0) if system else 0
        if mine >= ARTIST_PLAYS or total >= ARTIST_PLAYS * SERVER_FACTOR:
            out["frequently_played_artist"] = w.frequently_played_artist
    edition = ctx.editions.get(missing.edition_id) if missing.edition_id is not None else None
    album_id = edition[0] if edition is not None else None
    if album_id is not None:
        mine = max((ctx.album_plays.get((p, album_id), 0) for p in people), default=0)
        total = ctx.album_plays_total.get(album_id, 0) if system else 0
        if mine >= RELEASE_PLAYS or total >= RELEASE_PLAYS * SERVER_FACTOR:
            out["frequently_played_release"] = w.frequently_played_release
    wanting = ctx.collections.get(missing.id, [])
    complete = any(
        eligible > 0 and satisfied / eligible >= ALMOST_COMPLETE for _, _, _, eligible, satisfied in wanting
    )
    if complete or (
        missing.edition_id is not None and ctx.edition_complete.get(missing.edition_id, 0) >= ALMOST_COMPLETE
    ):
        out["almost_complete"] = w.almost_complete
    if ctx.wishers.get(missing.id):
        out["wishlist"] = w.wishlist
    original = missing.discovery_source == "original" or (
        (missing.musicbrainz_recording_id is not None and ("mb", missing.musicbrainz_recording_id) in ctx.originals)
        or (missing.composition_id is not None and missing.required_version is None
            and ("comp", missing.composition_id) in ctx.originals)
        or (missing.external_recording_id is not None and ("rec", missing.external_recording_id) in ctx.originals))  # fmt: skip
    if original:
        out["missing_original"] = w.missing_original
    if _recent(edition, today):
        out["recent_release"] = w.recent_release
    if len({cid for cid, *_ in wanting}) >= 2 or system:
        out["collection_importance"] = w.collection_importance
    if missing.candidate_confidence is not None and missing.candidate_confidence >= 0.9:
        out["high_confidence"] = w.high_confidence
    if any(c.get("authorized") and not c.get("rejected") for c in missing.source_candidates or []):
        out["source_available"] = w.source_available
    if (missing.length_ms or 0) > LARGE_MS:
        out["large_file"] = w.large_file
    if ctx.low_storage:
        out["low_storage"] = w.low_storage
    if ctx.low_bandwidth:
        out["low_bandwidth"] = w.low_bandwidth
    # the UTC day, like ``today`` (the database may hand timestamps back in another time zone)
    discovered = missing.discovered_at.astimezone(UTC).date() if missing.discovered_at is not None else today
    age = min(MAX_AGE_DAYS, max(0, (today - discovered).days))
    if age and w.age_per_day:
        out["age"] = age * w.age_per_day
    return {k: v for k, v in out.items() if v}


def factors(db: Session, missing: MissingRecording, *, viewer_id: uuid.UUID | None = None) -> dict[str, int]:
    """The score's parts for one recording. With ``viewer_id``, the factors read from listening data are kept only
    when they come from that person's own favorites and plays."""
    ctx = _load(db, [missing])
    out = _factors(db, missing, ctx, utcnow().date())
    if viewer_id is not None:
        for key in PERSONAL:
            if key not in out:
                continue
            own = _own_factor(db, missing, ctx, key, viewer_id)
            if not own:
                out.pop(key)
    return out


def _own_factor(
    db: Session, missing: MissingRecording, ctx: _Context, key: str, viewer_id: uuid.UUID
) -> bool:
    if key == "favorite_artist":
        return missing.artist_id is not None and viewer_id in ctx.favorites.get(missing.artist_id, set())
    if key == "frequently_played_artist":
        return (
            missing.artist_id is not None
            and ctx.artist_plays.get((viewer_id, missing.artist_id), 0) >= ARTIST_PLAYS
        )
    edition = ctx.editions.get(missing.edition_id) if missing.edition_id is not None else None
    album_id = edition[0] if edition is not None else None
    return album_id is not None and ctx.album_plays.get((viewer_id, album_id), 0) >= RELEASE_PLAYS


def score(db: Session, missing: MissingRecording) -> int:
    """The recording's priority score now."""
    return sum(factors(db, missing).values())


def recompute(db: Session, missing_ids: list[uuid.UUID]) -> int:
    """Store fresh ``priority_score`` values; returns how many changed."""
    changed = 0
    today = utcnow().date()
    environment: tuple[bool, bool] | None = None
    for start in range(0, len(missing_ids), 500):
        rows = list(db.scalars(select(MissingRecording).where(in_values(MissingRecording.id,
                                                                        missing_ids[start:start + 500]))))  # fmt: skip
        ctx = _load(db, rows, environment=False)
        if environment is None:
            environment = _environment(db)
        ctx.low_storage, ctx.low_bandwidth = environment
        for row in rows:
            value = sum(_factors(db, row, ctx, today).values())
            if value != row.priority_score:
                row.priority_score = value
                changed += 1
    db.flush()
    return changed


def requirement_overrides(db: Session, missing_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """The highest per-collection override of each recording's requirements."""
    out: dict[uuid.UUID, int] = {}
    if not missing_ids:
        return out
    for mid, value in db.execute(select(CollectionRequirement.missing_recording_id,
                                        func.max(CollectionRequirement.priority_override))
                                 .where(in_values(CollectionRequirement.missing_recording_id, missing_ids),
                                        CollectionRequirement.priority_override.is_not(None))
                                 .group_by(CollectionRequirement.missing_recording_id)):  # fmt: skip
        if mid is not None and value is not None:
            out[mid] = int(value)
    return out


def describe(values: dict[str, int]) -> list[dict[str, Any]]:
    """Factors for the API, largest first."""
    return [{"factor": k, "points": v} for k, v in sorted(values.items(), key=lambda kv: -abs(kv[1]))]
