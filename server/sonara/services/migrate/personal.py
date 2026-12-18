"""Favorites, ratings, follows and tags (builder ML; decisions §8, spec §54.21): bulk writers without per-row hooks,
one ``mark_dirty``/workspace refresh per user at the end, source timestamps kept, every created row journaled.

Contract: ratings convert per source scale to Sonara's 1-5 (half up; 0/unrated → no row; originals kept in mapping
details; album/artist ratings reported unsupported; a rating never becomes a favorite unless the plan's
``favorite_from_rating_at_least`` is set); follows are cap-aware (rows past the cap become ``over_limit`` review
items); tags need ``migration.manage`` (library-wide). ML registers ``favorites``, ``ratings``, ``follows`` and
``tags``.

How each finds what it points at (identity, never similarity):

* Track favorites and ratings resolve through ``identity.resolve`` (MI). Unmatched ones are kept in their mapping
  with the reference recording identity matching keeps for them (``external_recording_id``) and the original value
  and date, so they can be applied later; nothing is invented in the library.
* Album favorites: the album with the MusicBrainz release id, else the one album whose normalized title and album
  artist are exactly the source's. Artist favorites: the MusicBrainz artist id, else the one artist with exactly that
  normalized name; several candidates become an ``ambiguous_artist`` review item.
* Ratings: a rating the person set in Sonara wins over an imported one; an earlier import's rating is refreshed only
  while the person hasn't changed it.
* Follows: ``following.bulk_follow`` (one row per identity, learned ids, no ``artist.followed`` hooks); monitoring is
  never switched on here.
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    Favorite,
    FollowedArtist,
    MigrationJob,
    MigrationJournalEntry,
    MigrationSource,
    MigrationSourceMapping,
    Tag,
    TrackTag,
    User,
    UserRating,
)
from sonara.services import preference_changes
from sonara.services.library.text import fold
from sonara.services.migrate import journal, mappings, reviews
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.base import NotSupported, SourceUnreachable
from sonara.services.migrate.engine import (
    BatchResult,
    PreviewContext,
    RollbackOutcome,
    StageContext,
    register_category,
)
from sonara.services.migrate.plans import TAGS_PERSONAL_REASON
from sonara.services.migrate.playlists import Resolver

BATCH_SIZE = 500
CANDIDATES_MAX = 10
ESTIMATE_BUDGET_S = 10.0
ESTIMATE_SAMPLE = 3000
UNSUPPORTED_RATING = "Sonara rates tracks only: album and artist ratings aren't imported."


def _inner(options: dict[str, Any]) -> dict[str, Any]:
    raw = options.get("options")
    return raw if isinstance(raw, dict) else {}


def _owner(ctx: StageContext, permission: str, what: str) -> tuple[User | None, str | None]:
    if ctx.user_id is None:
        return None, "No Sonara account is mapped for this source account."
    owner = ctx.db.get(User, ctx.user_id)
    if owner is None:
        return None, "The Sonara account this source account is mapped to no longer exists."
    if not owner.has_permission(permission):
        return None, f"{owner.username} can't {what} on this server."
    return owner, None


def _fail_all(result: BatchResult, records: Sequence[Any], reason: str) -> BatchResult:
    for record in records:
        result.fail(rec.record_key(record), reason, type(record).__name__)
    return result


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _resolver(ctx: StageContext, tracks: Sequence[rec.TrackRecord]) -> Resolver:
    resolver = Resolver(ctx.db, ctx.source, source_user_id=ctx.scope.source_user_id, job=ctx.job)
    resolver.resolve(tracks)
    return resolver


# --- ratings --------------------------------------------------------------------------------------------------------


def convert_rating(value: float, scale_min: float, scale_max: float) -> int | None:
    """A source rating on its scale as Sonara's 1-5 stars (None: unrated).

    On a scale from 0 (iTunes 0-100, Plex 0-10, Subsonic and Navidrome 0-5) 0 means unrated and the value is a share
    of the maximum; on a scale starting above 0 (1-10) the minimum is one star. Rounded half up (iTunes' 50 = 2.5
    stars → 3), clamped to 1-5."""
    try:
        number, low, high = float(value), float(scale_min), float(scale_max)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in (number, low, high)) or high <= low:
        return None
    if low <= 0:
        if number <= 0:
            return None
        stars = min(number, high) / high * 5
    else:
        if number < low:
            return None
        stars = 1 + (min(number, high) - low) / (high - low) * 4
    return max(1, min(5, math.floor(stars + 0.5)))


def write_ratings(ctx: StageContext, records: list[Any]) -> BatchResult:
    result = BatchResult()
    owner, problem = _owner(ctx, "library.stream", "rate tracks")
    if owner is None:
        return _fail_all(result, records, problem or "No Sonara account.")
    db = ctx.db
    options = _inner(ctx.options)
    threshold = options.get("favorite_from_rating_at_least")
    threshold = (
        threshold
        if isinstance(threshold, int) and not isinstance(threshold, bool) and 1 <= threshold <= 5
        else None
    )
    track_records = [
        r for r in records if isinstance(r, rec.RatingRecord) and r.kind == "track" and r.track is not None
    ]
    resolver = _resolver(ctx, [r.track for r in track_records if r.track is not None])
    existing = mappings.get_many(db, ctx.source.id, "rating", [r.source_id for r in records if hasattr(r, "source_id")],
                                 source_user_id=ctx.scope.source_user_id)  # fmt: skip
    writes: list[mappings.MappingWrite] = []
    wanted: dict[uuid.UUID, tuple[int, rec.RatingRecord]] = {}
    for record in records:
        if not isinstance(record, rec.RatingRecord):
            result.fail(rec.record_key(record), "not a rating", type(record).__name__)
            continue
        details: dict[str, Any] = {"value": record.value, "scale_min": record.scale_min, "scale_max": record.scale_max,
                                   "kind": record.kind, "rated_at": _iso(record.created_at), "user_id": str(owner.id)}  # fmt: skip
        if record.kind != "track" or record.track is None:
            result.skipped += 1
            writes.append(mappings.MappingWrite(entity_type="rating", source_entity_id=record.source_id,
                                                source_user_id=ctx.scope.source_user_id, state="skipped",
                                                details={**details, "reason": UNSUPPORTED_RATING}))  # fmt: skip
            continue
        stars = convert_rating(record.value, record.scale_min, record.scale_max)
        details["converted"] = stars
        if stars is None:
            result.skipped += 1  # unrated: no row
            writes.append(mappings.MappingWrite(entity_type="rating", source_entity_id=record.source_id,
                                                source_user_id=ctx.scope.source_user_id, state="skipped",
                                                details={**details, "reason": "unrated"}))  # fmt: skip
            continue
        track_id = resolver.track_id(record.track)
        if track_id is None:
            writes.append(mappings.MappingWrite(entity_type="rating", source_entity_id=record.source_id,
                                                source_user_id=ctx.scope.source_user_id,
                                                external_recording_id=resolver.reference(record.track),
                                                state="unmatched", details={**details, "track": record.track.source_id}))  # fmt: skip
            continue
        if track_id in wanted:  # the same track rated twice in one batch: the last one counts
            result.duplicates_prevented += 1
        wanted[track_id] = (stars, record)
    current = dict(db.execute(select(UserRating.track_id, UserRating.rating).where(
        UserRating.user_id == owner.id, in_values(UserRating.track_id, list(wanted)))).all()) if wanted else {}  # fmt: skip
    ours: list[uuid.UUID] = []
    for track_id, (_stars, record) in wanted.items():
        mapping = existing.get(record.source_id)
        written = (mapping.details or {}).get("written") if mapping is not None else None
        if (
            track_id in current
            and mapping is not None
            and mapping.dest_id == track_id
            and written == current[track_id]
        ):
            ours.append(track_id)  # this source's own earlier rating, unchanged since: it may be refreshed
    values = {t: s for t, (s, _) in wanted.items()}
    created, updated = _bulk_ratings(db, owner.id, values, ours)
    result.matched += len(wanted)
    for track_id, (stars, record) in wanted.items():
        state_details: dict[str, Any] = {"value": record.value, "scale_min": record.scale_min,
                                         "scale_max": record.scale_max, "kind": record.kind, "converted": stars,
                                         "rated_at": _iso(record.created_at), "user_id": str(owner.id)}  # fmt: skip
        if track_id in created:
            result.imported += 1
            state_details["written"] = stars
        elif track_id in updated:
            result.merged += 1
            state_details["written"] = stars
            ctx.journal(
                "updated", "user_ratings", f"{owner.id}:{track_id}", before={"rating": current[track_id]}
            )
        elif track_id in ours:
            result.duplicates_prevented += 1
            state_details["written"] = stars
        else:
            result.skipped += 1  # the person's own rating in Sonara wins
            state_details["kept"] = current.get(track_id)
        found = resolver.resolution(record.track) if record.track is not None else None
        writes.append(mappings.MappingWrite(entity_type="rating", source_entity_id=record.source_id,
                                            source_user_id=ctx.scope.source_user_id, dest_type="rating", dest_id=track_id,
                                            state=found.state if found is not None else "exact",
                                            method=found.method if found is not None else None,
                                            details=state_details))  # fmt: skip
    ids = mappings.upsert_many(db, ctx.source.id, writes, job_id=ctx.job.id)
    by_track = {w.dest_id: ids.get(w.key()) for w in writes if w.dest_id is not None}
    journal.record_many(db, ctx.job, "created", "user_ratings", [f"{owner.id}:{t}" for t in created],
                        mapping_ids={f"{owner.id}:{t}": m for t, m in by_track.items() if m is not None and t},
                        category=ctx.category, stage=ctx.stage.stage)  # fmt: skip
    if threshold is not None:
        liked = [(t, r.created_at) for t, (s, r) in wanted.items() if s >= threshold]
        _add_favorites(ctx, owner, [("track", t, when) for t, when in liked])  # off unless the plan asks
    return result


def _bulk_ratings(db: Session, user_id: uuid.UUID, values: dict[uuid.UUID, int], ours: list[uuid.UUID]
                  ) -> tuple[set[uuid.UUID], set[uuid.UUID]]:  # fmt: skip
    from sonara.services import playback

    if not values:
        return set(), set()
    return playback.bulk_set_ratings(db, user_id, values, update=[t for t in ours if t in values])


# --- favorites ------------------------------------------------------------------------------------------------------


def _add_favorites(ctx: StageContext, owner: User, items: list[tuple[str, uuid.UUID, datetime | None]]
                   ) -> set[tuple[str, uuid.UUID]]:  # fmt: skip
    """Bulk favorites with the journal entries for those added (the ones the person had stay theirs)."""
    from sonara.services import playback

    if not items:
        return set()
    added = playback.bulk_set_favorites(ctx.db, owner.id, items)
    journal.record_many(ctx.db, ctx.job, "created", "favorites", [f"{owner.id}:{t}:{i}" for t, i in added],
                        category=ctx.category, stage=ctx.stage.stage)  # fmt: skip
    return added


def _album_for(db: Session, record: rec.FavoriteRecord) -> tuple[uuid.UUID | None, int]:
    """The album a favorite names: ``(id, candidates)`` (an id only when exactly one album matches)."""
    mbid = _uuid(record.musicbrainz_id)
    if mbid is not None:
        found = list(db.scalars(select(Album.id).where(Album.musicbrainz_release_id == mbid).limit(2)))
        if len(found) == 1:
            return found[0], 1
    if not record.name:
        return None, 0
    query = select(Album.id).where(Album.title_normalized == fold(record.name))
    if record.artist:
        query = query.join(Artist, Artist.id == Album.album_artist_id).where(
            Artist.name_normalized == fold(record.artist)
        )
    found = list(db.scalars(query.limit(2)))
    return (found[0], 1) if len(found) == 1 else (None, len(found))


def _artist_for(db: Session, record: rec.FavoriteRecord) -> tuple[uuid.UUID | None, int]:
    mbid = _uuid(record.musicbrainz_id)
    if mbid is not None:
        found = list(db.scalars(select(Artist.id).where(Artist.musicbrainz_id == mbid).limit(2)))
        if len(found) == 1:
            return found[0], 1
    name = record.name or record.artist
    if not name:
        return None, 0
    found = list(db.scalars(select(Artist.id).where(Artist.name_normalized == fold(name)).limit(2)))
    return (found[0], 1) if len(found) == 1 else (None, len(found))


def _artist_candidates(db: Session, record: rec.FavoriteRecord) -> list[uuid.UUID]:
    """The library artists an artist favorite could mean (for the review item a person decides)."""
    mbid = _uuid(record.musicbrainz_id)
    if mbid is not None:
        found = list(db.scalars(select(Artist.id).where(Artist.musicbrainz_id == mbid).limit(CANDIDATES_MAX)))
        if found:
            return found
    name = record.name or record.artist
    if not name:
        return []
    return list(db.scalars(select(Artist.id).where(Artist.name_normalized == fold(name))
                           .order_by(Artist.created_at, Artist.id).limit(CANDIDATES_MAX)))  # fmt: skip


def _decided_target(db: Session, mapping: MigrationSourceMapping | None, kind: str) -> uuid.UUID | None:
    """The album or artist a person chose for a favorite in the review queue, while it still exists."""
    if (
        mapping is None
        or mapping.decision != "confirmed"
        or mapping.dest_type != kind
        or mapping.dest_id is None
    ):
        return None
    model = Album if kind == "album" else Artist
    return mapping.dest_id if db.get(model, mapping.dest_id) is not None else None


def write_favorites(ctx: StageContext, records: list[Any]) -> BatchResult:
    from sonara.services.migrate.identity import artist_choices

    result = BatchResult()
    owner, problem = _owner(ctx, "library.stream", "like music")
    if owner is None:
        return _fail_all(result, records, problem or "No Sonara account.")
    db = ctx.db
    options = _inner(ctx.options)
    tracks = [r.track for r in records if isinstance(r, rec.FavoriteRecord) and r.kind == "track" and r.track]
    resolver = _resolver(ctx, tracks)
    decided = mappings.get_many(db, ctx.source.id, "favorite",
                                [r.source_id for r in records if isinstance(r, rec.FavoriteRecord)],
                                source_user_id=ctx.scope.source_user_id)  # fmt: skip
    writes: list[mappings.MappingWrite] = []
    wanted: list[tuple[str, uuid.UUID, datetime | None, rec.FavoriteRecord]] = []
    unmatched_tracks: list[tuple[rec.TrackRecord, rec.FavoriteRecord]] = []
    for record in records:
        if not isinstance(record, rec.FavoriteRecord):
            result.fail(rec.record_key(record), "not a favorite", type(record).__name__)
            continue
        details: dict[str, Any] = {
            "kind": record.kind,
            "liked_at": _iso(record.created_at),
            "user_id": str(owner.id),
        }
        base: dict[str, Any] = {"entity_type": "favorite", "source_entity_id": record.source_id,
                "source_user_id": ctx.scope.source_user_id}  # fmt: skip
        mapping = decided.get(record.source_id)
        if mappings.skipped(mapping):
            result.skipped += 1  # a person chose to leave it out: only the mapping is refreshed
            writes.append(mappings.MappingWrite(**base, state="skipped", details=details))
            continue
        if record.kind == "track":
            if record.track is None:
                result.fail(record.source_id, "the favorite names no track", "FavoriteRecord")
                continue
            track_id = resolver.track_id(record.track)
            if track_id is None:
                writes.append(mappings.MappingWrite(**base, external_recording_id=resolver.reference(record.track),
                                                    state="unmatched",
                                                    details={**details, "track": record.track.source_id}))  # fmt: skip
                unmatched_tracks.append((record.track, record))
                continue
            wanted.append(("track", track_id, record.created_at, record))
            continue
        found: uuid.UUID | None = _decided_target(db, mapping, record.kind)
        candidates = 1  # the album or artist a person chose in the review queue
        if found is None:
            found, candidates = (_album_for if record.kind == "album" else _artist_for)(db, record)
        if found is None:
            state = "conflicting" if candidates > 1 else "unmatched"
            writes.append(mappings.MappingWrite(**base, state=state,
                                                details={**details, "name": record.name, "artist": record.artist}))  # fmt: skip
            if candidates > 1 and record.kind == "artist":
                review_mapping = mappings.upsert(db, ctx.source.id, "favorite", record.source_id,
                                                 source_user_id=ctx.scope.source_user_id, state="conflicting",
                                                 job_id=ctx.job.id)  # fmt: skip
                ids = _artist_candidates(db, record)
                views = artist_choices(db, ids)
                made = reviews.add(db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="ambiguous_artist",
                                   source_key=record.source_id, category="favorites", mapping_id=review_mapping.id,
                                   payload={"name": record.name, "musicbrainz_artist_id": record.musicbrainz_id,
                                            "count": candidates, "candidates": [views[i] for i in ids if i in views],
                                            "entity_type": "favorite", "source_user_id": ctx.scope.source_user_id},
                                   actions=["choose", "skip", "defer"])  # fmt: skip
                result.review += int(made is not None)
            continue
        wanted.append((record.kind, found, record.created_at, record))
    added = _add_favorites(ctx, owner, [(t, i, c) for t, i, c, _ in wanted])
    seen: set[tuple[str, uuid.UUID]] = set()
    for entity_type, entity_id, created_at, record in wanted:
        key = (entity_type, entity_id)
        if key in added and key not in seen:
            result.imported += 1
        else:
            result.duplicates_prevented += 1
        seen.add(key)
        found_res = resolver.resolution(record.track) if record.track is not None else None
        writes.append(mappings.MappingWrite(entity_type="favorite", source_entity_id=record.source_id,
                                            source_user_id=ctx.scope.source_user_id, dest_type="favorite",
                                            dest_id=entity_id,
                                            state=found_res.state if found_res is not None else "exact",
                                            method=found_res.method if found_res is not None else
                                            ("mbid" if record.musicbrainz_id else "metadata"),
                                            details={"kind": entity_type, "liked_at": _iso(created_at),
                                                     "user_id": str(owner.id), "added": key in added}))  # fmt: skip
    result.matched += len(wanted)
    mappings.upsert_many(db, ctx.source.id, writes, job_id=ctx.job.id)
    if unmatched_tracks and options.get("wishlist_unmatched") is True:
        _wishlist(ctx, unmatched_tracks)
    return result


def _wishlist(ctx: StageContext, items: list[tuple[rec.TrackRecord, rec.FavoriteRecord]]) -> None:
    """Wishlist entries for liked tracks the library doesn't have (when the plan asks; references are MI's)."""
    from sonara.services.migrate import references

    try:
        references.wishlist_entries(ctx, [(track, record) for track, record in items])
    except NotSupported:
        return


# --- follows --------------------------------------------------------------------------------------------------------


def write_follows(ctx: StageContext, records: list[Any]) -> BatchResult:
    from sonara.services.external_discovery import following

    result = BatchResult()
    owner, problem = _owner(ctx, "library.stream", "follow artists")
    if owner is None:
        return _fail_all(result, records, problem or "No Sonara account.")
    db = ctx.db
    follows = [r for r in records if isinstance(r, rec.FollowRecord)]
    for other in records:
        if not isinstance(other, rec.FollowRecord):
            result.fail(rec.record_key(other), "not a followed artist", type(other).__name__)
    existing = mappings.get_many(db, ctx.source.id, "follow", [r.source_id for r in follows],
                                 source_user_id=ctx.scope.source_user_id)  # fmt: skip
    todo = [r for r in follows if not mappings.skipped(existing.get(r.source_id))]
    result.skipped += len(follows) - len(todo)
    writes: list[mappings.MappingWrite] = []
    # artists a person matched to one of their followed artists in the review queue (same-named ones)
    chosen: list[tuple[rec.FollowRecord, FollowedArtist]] = []
    rest: list[rec.FollowRecord] = []
    for record in todo:
        picked = _chosen_follow(db, existing.get(record.source_id), owner)
        if picked is not None:
            chosen.append((record, picked))
        else:
            rest.append(record)
    todo = rest
    if chosen:
        _follow_chosen(ctx, owner, chosen, result, writes)
    items = []
    for record in todo:
        provider, external = next(iter(sorted(record.provider_ids.items())), (None, None))
        items.append(following.BulkFollow(name=record.name, musicbrainz_artist_id=_uuid(record.musicbrainz_artist_id),
                                          provider=provider, external_id=external, followed_at=record.followed_at))  # fmt: skip
    outcome = following.bulk_follow(db, owner, items)
    created_rows: list[str] = []
    for index, record in enumerate(todo):
        details: dict[str, Any] = {"followed_at": _iso(record.followed_at), "user_id": str(owner.id),
                                   "musicbrainz_artist_id": record.musicbrainz_artist_id}  # fmt: skip
        base: dict[str, Any] = {"entity_type": "follow", "source_entity_id": record.source_id,
                "source_user_id": ctx.scope.source_user_id}  # fmt: skip
        row: FollowedArtist | None = None
        if index in outcome.created:
            row = outcome.created[index]
            created_rows.append(str(row.id))
            result.imported += 1
        elif index in outcome.followed:
            row = outcome.followed[index]
            ctx.journal(
                "updated", "followed_artists", row.id, before={"followed": False, "followed_at": None}
            )
            result.merged += 1
        elif index in outcome.already:
            row = outcome.already[index]
            result.duplicates_prevented += 1
        elif index in outcome.over_cap:
            mapping = mappings.upsert(db, ctx.source.id, "follow", record.source_id,
                                      source_user_id=ctx.scope.source_user_id, state="review", job_id=ctx.job.id,
                                      details=details)  # fmt: skip
            made = reviews.add(db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="over_limit",
                               source_key=record.source_id, category="follows", mapping_id=mapping.id,
                               payload={"name": record.name, "limit": "watch.max_followed_artists_per_user",
                                        "maximum": outcome.maximum,
                                        "text": f"Over your follow limit ({outcome.maximum} artists).",
                                        "source_user_id": ctx.scope.source_user_id},
                               actions=["retry", "skip", "defer"])  # fmt: skip
            result.review += int(made is not None)
            continue
        elif index in outcome.ambiguous:
            mapping = mappings.upsert(db, ctx.source.id, "follow", record.source_id,
                                      source_user_id=ctx.scope.source_user_id, state="conflicting",
                                      job_id=ctx.job.id, details=details)  # fmt: skip
            made = reviews.add(db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="ambiguous_artist",
                               source_key=record.source_id, category="follows", mapping_id=mapping.id,
                               payload={"name": record.name, "candidates": _followed_named(db, owner, record.name),
                                        "entity_type": "follow", "source_user_id": ctx.scope.source_user_id},
                               actions=["choose", "skip", "defer"])  # fmt: skip
            result.review += int(made is not None)
            continue
        else:
            result.fail(record.source_id, "the followed artist has no name", "FollowRecord")
            continue
        writes.append(mappings.MappingWrite(**base, dest_type="followed_artist", dest_id=row.id, state="exact",
                                            method="mbid" if row.musicbrainz_artist_id else "metadata",
                                            details={**details, "artist_id": str(row.artist_id) if row.artist_id
                                                     else None}))  # fmt: skip
    ids = mappings.upsert_many(db, ctx.source.id, writes, job_id=ctx.job.id)
    by_row = {str(w.dest_id): ids.get(w.key()) for w in writes if w.dest_id is not None}
    journal.record_many(db, ctx.job, "created", "followed_artists", created_rows,
                        mapping_ids={k: v for k, v in by_row.items() if v is not None and k in created_rows},
                        category=ctx.category, stage=ctx.stage.stage)  # fmt: skip
    return result


def _chosen_follow(db: Session, mapping: MigrationSourceMapping | None, owner: User) -> FollowedArtist | None:
    """The followed artist a person chose for a source artist in the review queue, while it's still theirs."""
    if mapping is None or mapping.decision != "confirmed" or mapping.dest_type != "followed_artist":
        return None
    row = db.get(FollowedArtist, mapping.dest_id) if mapping.dest_id is not None else None
    return row if row is not None and row.user_id == owner.id else None


def _follow_chosen(ctx: StageContext, owner: User, chosen: list[tuple[rec.FollowRecord, FollowedArtist]],
                   result: BatchResult, writes: list[mappings.MappingWrite]) -> None:  # fmt: skip
    """Source artists matched to one of the person's followed artists by a person: followed (within the follow
    limit, the source's date kept), never asked about again."""
    from sonara.core.timeutil import utcnow
    from sonara.services.watch import usage
    from sonara.services.watch.base import settings as watch_settings

    db = ctx.db
    maximum = int(watch_settings(db).max_followed_artists_per_user)
    room = max(0, maximum - usage.count(db, owner.id, "follow"))
    now = utcnow()
    for record, row in chosen:
        details: dict[str, Any] = {"followed_at": _iso(record.followed_at), "user_id": str(owner.id),
                                   "musicbrainz_artist_id": record.musicbrainz_artist_id, "chosen": True}  # fmt: skip
        if row.followed:
            result.duplicates_prevented += 1
        elif room <= 0:
            mapping = mappings.get(db, ctx.source.id, "follow", record.source_id,
                                   source_user_id=ctx.scope.source_user_id)  # fmt: skip
            made = reviews.add(db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="over_limit",
                               source_key=record.source_id, category="follows",
                               mapping_id=mapping.id if mapping is not None else None,
                               payload={"name": record.name, "limit": "watch.max_followed_artists_per_user",
                                        "maximum": maximum, "text": f"Over your follow limit ({maximum} artists).",
                                        "source_user_id": ctx.scope.source_user_id},
                               actions=["retry", "skip", "defer"])  # fmt: skip
            result.review += int(made is not None)
            continue
        else:
            room -= 1
            ctx.journal(
                "updated", "followed_artists", row.id, before={"followed": False, "followed_at": None}
            )
            row.followed = True
            row.followed_at = (
                record.followed_at if record.followed_at is not None and record.followed_at <= now else now
            )
            result.merged += 1
        writes.append(mappings.MappingWrite(entity_type="follow", source_entity_id=record.source_id,
                                            source_user_id=ctx.scope.source_user_id, dest_type="followed_artist",
                                            dest_id=row.id, state="verified", method="manual", details=details))  # fmt: skip
    db.flush()


def _followed_named(db: Session, owner: User, name: str) -> list[dict[str, Any]]:
    """The person's followed artists with this name, as review candidates (what tells them apart)."""
    rows = db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == owner.id,
                                                   FollowedArtist.name_key == fold(name)[:300])
                      .order_by(FollowedArtist.created_at).limit(CANDIDATES_MAX))  # fmt: skip
    out: list[dict[str, Any]] = []
    for row in rows:
        hints = ["followed" if row.followed else "monitored, not followed"]
        if row.musicbrainz_artist_id:
            hints.append(f"MusicBrainz {str(row.musicbrainz_artist_id)[:8]}")
        out.append({"dest_type": "followed_artist", "dest_id": str(row.id), "title": row.name, "artists": [],
                    "album": None, "duration_ms": None, "detail": " · ".join(hints)})  # fmt: skip
    return out


# --- tags -----------------------------------------------------------------------------------------------------------


def tags_allowed(db: Session, job: MigrationJob, source: MigrationSource) -> bool:
    """Tags are library-wide: only a ``migration.manage`` job from a server source imports them."""
    owner = db.get(User, job.owner_id) if job.owner_id else None
    return source.scope != "personal" and owner is not None and owner.has_permission("migration.manage")


def write_tags(ctx: StageContext, records: list[Any]) -> BatchResult:
    from sonara.services.discovery import tags as tag_service

    result = BatchResult()
    if not tags_allowed(ctx.db, ctx.job, ctx.source):
        return _fail_all(result, records, TAGS_PERSONAL_REASON)
    db = ctx.db
    owner = db.get(User, ctx.job.owner_id) if ctx.job.owner_id else None
    tag_records = [r for r in records if isinstance(r, rec.TagRecord)]
    for other in records:
        if not isinstance(other, rec.TagRecord):
            result.fail(rec.record_key(other), "not a tag", type(other).__name__)
    resolver = _resolver(ctx, [t for r in tag_records for t in r.tracks])
    created_tags: list[str] = []
    created_links: list[str] = []
    writes: list[mappings.MappingWrite] = []
    for record in tag_records:
        name = " ".join((record.name or "").split())[:60]
        slug = tag_service.slugify(name)
        if not name or not slug:
            result.fail(record.source_id, "the tag has no letters or digits", "TagRecord")
            continue
        tag = db.scalar(select(Tag).where(Tag.slug == slug))
        if tag is None:
            tag = Tag(name=name, slug=slug, created_by_id=owner.id if owner else None)
            db.add(tag)
            db.flush()
            created_tags.append(str(tag.id))
            result.imported += 1
        else:
            result.merged += 1
        track_ids = list(
            dict.fromkeys(t for t in (resolver.track_id(x) for x in record.tracks) if t is not None)
        )
        result.matched += len(track_ids)
        room = _tag_room(db, track_ids)
        allowed = [t for t in track_ids if room.get(t, 0) > 0]
        if len(allowed) < len(track_ids):
            result.fail(record.source_id, f"{len(track_ids) - len(allowed)} track(s) already have "
                                          f"{tag_service.MAX_TAGS_PER_TRACK} tags.", "TagRecord")  # fmt: skip
        for start in range(0, len(allowed), 1000):
            rows = [{"track_id": t, "tag_id": tag.id, "created_by_id": owner.id if owner else None}
                    for t in allowed[start : start + 1000]]  # fmt: skip
            stmt = insert(TrackTag).values(rows).on_conflict_do_nothing().returning(TrackTag.track_id)
            created_links.extend(f"{tag.id}:{t}" for t in db.scalars(stmt))
        writes.append(mappings.MappingWrite(entity_type="tag", source_entity_id=record.source_id, dest_type="tag",
                                            dest_id=tag.id, state="exact",
                                            details={"name": name, "tracks": len(record.tracks),
                                                     "matched": len(track_ids)}))  # fmt: skip
    ids = mappings.upsert_many(db, ctx.source.id, writes, job_id=ctx.job.id)
    by_tag = {str(w.dest_id): ids.get(w.key()) for w in writes}
    journal.record_many(db, ctx.job, "created", "tags", created_tags,
                        mapping_ids={k: v for k, v in by_tag.items() if v is not None and k in created_tags},
                        category=ctx.category, stage=ctx.stage.stage)  # fmt: skip
    journal.record_many(db, ctx.job, "created", "track_tags", created_links, category=ctx.category,
                        stage=ctx.stage.stage)  # fmt: skip
    return result


def _tag_room(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    from sonara.services.discovery.tags import MAX_TAGS_PER_TRACK

    if not track_ids:
        return {}
    counts = dict(db.execute(select(TrackTag.track_id, func.count()).where(in_values(TrackTag.track_id, track_ids))
                             .group_by(TrackTag.track_id)).all())  # fmt: skip
    return {t: MAX_TAGS_PER_TRACK - int(counts.get(t, 0)) for t in track_ids}


# --- finishing, previews, rollback ------------------------------------------------------------------------------------


def _finish_listening(ctx: StageContext) -> None:
    """Once per person: smart playlists refresh and Your Library updates on their devices."""
    if ctx.user_id is None:
        return
    from sonara.services import events, playback

    playback.listening_changed_for(ctx.db, ctx.user_id)
    events.after_commit(ctx.db, [ctx.user_id], "workspace.updated", {"what": "library"})


def _finish_follows(ctx: StageContext) -> None:
    if ctx.user_id is None:
        return
    from sonara.services.external_discovery import following

    owner = ctx.db.get(User, ctx.user_id)
    if owner is not None:
        following.refresh_after_bulk(ctx.db, owner)


def _finish_tags(ctx: StageContext) -> None:
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(ctx.db)  # smart playlists may filter on tags (everyone's)


def _sample(pctx: PreviewContext, kinds: tuple[type, ...]) -> tuple[list[Any], bool]:
    """Records of the category within the preview's time budget (``complete`` when all were read)."""
    import time

    deadline = time.monotonic() + ESTIMATE_BUDGET_S
    found: list[Any] = []
    total_complete = True
    for scope in pctx.users:
        complete = True
        try:
            for page in pctx.adapter.iter_records(pctx.adapter_ctx, pctx.category, None,
                                                  source_user_id=scope.source_user_id):  # fmt: skip
                found.extend(r for r in page.records if isinstance(r, kinds))
                if time.monotonic() > deadline or len(found) >= 200_000:
                    complete = page.cursor is None
                    break
        except SourceUnreachable:
            complete = False
        total_complete = total_complete and complete
        if not complete:
            break
    return found, total_complete


def _estimate_tracks(pctx: PreviewContext, estimate: CategoryEstimate, tracks: list[rec.TrackRecord]) -> None:
    from sonara.services.migrate import identity

    unique = list({t.source_id: t for t in tracks}.values())[:ESTIMATE_SAMPLE]
    if not unique:
        return
    try:
        counts = identity.estimate(pctx.db, pctx.source, unique, budget_s=10.0)
    except NotSupported:
        estimate.warnings.append("Recording matching isn't available on this server yet: items for tracks are kept "
                                 "as unmatched until it is.")  # fmt: skip
        return
    estimate.matched = int(counts.get("exact", 0)) + int(counts.get("verified", 0))
    estimate.unmatched = int(counts.get("unmatched", 0)) + int(counts.get("conflicting", 0))
    estimate.details["matching"] = counts


def _estimate(pctx: PreviewContext, kind: type, track_of: Any) -> tuple[CategoryEstimate, list[Any], bool]:
    base = pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)
    if base.unavailable:
        return base, [], True
    records, complete = _sample(pctx, (kind,))
    if complete:
        base.records = len(records)
    elif not base.warnings:
        base.warnings.append("The preview counted part of the source; the migration reads all of it.")
    _estimate_tracks(pctx, base, [t for t in (track_of(r) for r in records) if t is not None])
    return base, records, complete


def estimate_favorites(pctx: PreviewContext) -> CategoryEstimate:
    estimate, records, _ = _estimate(
        pctx, rec.FavoriteRecord, lambda r: r.track if r.kind == "track" else None
    )
    kinds: dict[str, int] = {}
    for record in records:
        kinds[record.kind] = kinds.get(record.kind, 0) + 1
    estimate.details["kinds"] = kinds
    return estimate


def estimate_ratings(pctx: PreviewContext) -> CategoryEstimate:
    estimate, records, _ = _estimate(pctx, rec.RatingRecord, lambda r: r.track if r.kind == "track" else None)
    unsupported = sum(1 for r in records if r.kind != "track")
    unrated = sum(
        1 for r in records if r.kind == "track" and convert_rating(r.value, r.scale_min, r.scale_max) is None
    )
    scales = sorted({f"{r.scale_min:g}-{r.scale_max:g}" for r in records})[:5]
    estimate.unsupported = unsupported or None
    estimate.details.update(unrated=unrated, scales=scales,
                            favorite_from_rating_at_least=_inner(pctx.options).get("favorite_from_rating_at_least"))  # fmt: skip
    if unsupported:
        estimate.warnings.append(f"{unsupported} album or artist rating(s): {UNSUPPORTED_RATING}")
    if scales:
        estimate.warnings.append(f"Ratings are converted to 1-5 stars from the source's scale ({', '.join(scales)}), "
                                 "rounded half up; the original values are kept with the migration.")  # fmt: skip
    return estimate


def estimate_follows(pctx: PreviewContext) -> CategoryEstimate:
    from sonara.services.watch import usage
    from sonara.services.watch.base import settings as watch_settings

    estimate, records, complete = _estimate(pctx, rec.FollowRecord, lambda r: None)
    maximum = int(watch_settings(pctx.db).max_followed_artists_per_user)
    over = 0
    for scope in pctx.users:
        if scope.user_id is None:
            continue
        mine = sum(1 for r in records if r.source_user_id == scope.source_user_id)
        room = max(0, maximum - usage.count(pctx.db, scope.user_id, "follow"))
        over += max(0, mine - room)
    estimate.details.update(maximum=maximum, over_limit=over)
    if over:
        estimate.review = over
        estimate.warnings.append(f"About {over} artist(s) would pass the follow limit ({maximum}): they wait for "
                                 "review instead of being followed.")  # fmt: skip
    estimate.warnings.append(
        "Followed artists aren't monitored for new releases unless you turn monitoring on."
    )
    del complete
    return estimate


def estimate_tags(pctx: PreviewContext) -> CategoryEstimate:
    if not tags_allowed(pctx.db, pctx.job, pctx.source):
        return CategoryEstimate(category="tags", unavailable=TAGS_PERSONAL_REASON)
    estimate, records, _ = _estimate(pctx, rec.TagRecord, lambda r: None)
    _estimate_tracks(pctx, estimate, [t for r in records for t in r.tracks])
    estimate.warnings.append(
        "Tags are shared by everyone on this server: everyone will see the imported tags."
    )
    return estimate


def _target(entry: MigrationJournalEntry) -> list[str]:
    return entry.target_id.split(":")


def rollback_personal(db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
                      ) -> RollbackOutcome:  # fmt: skip
    """Favorites, ratings, follows and tags the job created go away; ratings it refreshed go back to their previous
    value while nobody changed them since; follows of rows that existed before are switched off again. Rows someone
    changed since are kept and reported."""
    out = RollbackOutcome()
    # Phase 43: the changes of taste the migration wrote go with them
    undone: dict[tuple[uuid.UUID, str, str], list[uuid.UUID]] = defaultdict(list)
    for entry in entries:
        parts = _target(entry)
        table = entry.target_table
        if table == "favorites" and entry.op == "created" and len(parts) == 3:
            user_id, entity_type, entity_id = _uuid(parts[0]), parts[1], _uuid(parts[2])
            if user_id and entity_id and not dry_run:
                undone[(user_id, "liked", entity_type)].append(entity_id)
                db.execute(delete(Favorite).where(Favorite.user_id == user_id, Favorite.entity_type == entity_type,
                                                  Favorite.entity_id == entity_id))  # fmt: skip
            out.reverted.append(entry.id)
        elif table == "user_ratings" and len(parts) == 2:
            user_id, track_id = _uuid(parts[0]), _uuid(parts[1])
            mapping = db.get(MigrationSourceMapping, entry.mapping_id) if entry.mapping_id else None
            written = (mapping.details or {}).get("written") if mapping is not None else None
            row = db.get(UserRating, (user_id, track_id)) if user_id and track_id else None
            if user_id and track_id and row is not None and (written is None or row.rating == written):
                undone[(user_id, "rated", "track")].append(track_id)
            if row is None:
                out.reverted.append(entry.id)
            elif written is not None and row.rating != written:
                out.kept_modified.append(entry.id)
            elif entry.op == "created":
                if not dry_run:
                    db.delete(row)
                out.reverted.append(entry.id)
            else:
                if not dry_run and isinstance((entry.before or {}).get("rating"), int):
                    row.rating = int((entry.before or {})["rating"])
                out.reverted.append(entry.id)
        elif table == "followed_artists":
            follow = db.get(FollowedArtist, _uuid(entry.target_id)) if _uuid(entry.target_id) else None
            if follow is None:
                out.reverted.append(entry.id)
            elif entry.op == "created" and follow.monitoring not in (None, "disabled"):
                out.kept_modified.append(entry.id)  # monitored since: the person uses it
                out.notes.append(f"{follow.name}: kept, it's monitored now.")
            elif entry.op == "created":
                if not dry_run:
                    db.delete(follow)
                out.reverted.append(entry.id)
            else:
                if not dry_run:
                    follow.followed, follow.followed_at = False, None
                out.reverted.append(entry.id)
        elif table == "track_tags" and len(parts) == 2:
            tag_id, track_id = _uuid(parts[0]), _uuid(parts[1])
            if tag_id and track_id and not dry_run:
                db.execute(delete(TrackTag).where(TrackTag.tag_id == tag_id, TrackTag.track_id == track_id))
            out.reverted.append(entry.id)
        elif table == "tags":
            tag = db.get(Tag, _uuid(entry.target_id)) if _uuid(entry.target_id) else None
            if tag is None:
                out.reverted.append(entry.id)
                continue
            mine = {_uuid(_target(e)[1]) for e in entries if e.target_table == "track_tags"
                    and _target(e)[0] == str(tag.id)}  # fmt: skip
            others = [
                t
                for t in db.scalars(select(TrackTag.track_id).where(TrackTag.tag_id == tag.id))
                if t not in mine
            ]
            if others:
                out.kept_referenced.append(entry.id)
                out.notes.append(f"Tag {tag.name}: kept, it's on tracks the migration didn't tag.")
                continue
            if not dry_run:
                db.delete(tag)
            out.reverted.append(entry.id)
        else:
            out.review.append(entry.id)
    if not dry_run:
        for (person, kind, entity_type), ids in undone.items():
            preference_changes.migration_undone(
                db, kind, user_id=person, entity_type=entity_type, entity_ids=ids
            )
        db.flush()
    return out


register_category("favorites", estimate=estimate_favorites, apply=write_favorites, finish=_finish_listening,
                  rollback=rollback_personal, batch_size=BATCH_SIZE)  # fmt: skip
register_category("ratings", estimate=estimate_ratings, apply=write_ratings, finish=_finish_listening,
                  rollback=rollback_personal, batch_size=BATCH_SIZE)  # fmt: skip
register_category("follows", estimate=estimate_follows, apply=write_follows, finish=_finish_follows,
                  rollback=rollback_personal, batch_size=BATCH_SIZE)  # fmt: skip
register_category("tags", estimate=estimate_tags, apply=write_tags, finish=_finish_tags, rollback=rollback_personal,
                  batch_size=100)  # fmt: skip

__all__ = ["UNSUPPORTED_RATING", "convert_rating", "rollback_personal", "tags_allowed", "write_favorites",
           "write_follows", "write_ratings", "write_tags"]  # fmt: skip
