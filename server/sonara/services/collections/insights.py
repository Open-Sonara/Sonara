"""B5 (experience): collection insights for Sonara Rewind (§51.38), kept apart from listening statistics.

They are about collecting (what joined someone's own collections and what they completed), never about listening,
and live under the report's own key ``collection_insights`` (never ``collections``: that word is Rewind's
playlists). Each card is made only from real data in the period: verified history rows (``completed``,
``recording_acquired``), requirements satisfied in the period (``satisfied_at``), duplicate acquisitions the
acquisition engine avoided, monitoring started and likes given afterwards. Cards can be turned off one by one
(``preferences.rewind.hidden_cards``) and are left off public share cards unless the person adds them.

People who never used Collections pay one indexed lookup.
"""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Artist,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    Favorite,
    FollowedArtist,
    RecordingVersionAssignment,
    TrackArtist,
    User,
)

CARDS = ("collection_albums_completed", "collection_artists_monitored", "collection_recordings_acquired",
         "collection_largest_completed", "collection_top_artist", "collection_top_genre",
         "collection_alternative_type", "collection_duplicates_avoided", "collection_growth",
         "collection_new_favorites")  # fmt: skip
ALBUM_KINDS = ("release", "release_group")
OWNED = ("owned", "owned_quality_fail")
MAX_TRACKS = 20_000


def _window(column: Any, p: Any) -> list[Any]:
    clauses = [column < p.end]
    if p.start is not None:
        clauses.append(column >= p.start)
    return clauses


def _completed(db: Session, user: User, p: Any) -> list[tuple[uuid.UUID | None, str, str | None, int]]:
    """(collection, name, kind, size) of collections the user completed collecting in the period (verified)."""
    rows = db.execute(select(CollectionHistory.collection_id, CollectionHistory.details, Collection.kind,
                             Collection.eligible_count)
                      .outerjoin(Collection, Collection.id == CollectionHistory.collection_id)
                      .where(CollectionHistory.user_id == user.id, CollectionHistory.action == "completed",
                             CollectionHistory.verified.is_(True), *_window(CollectionHistory.updated_at, p))
                      .order_by(CollectionHistory.updated_at)).all()  # fmt: skip
    seen: dict[Any, tuple[uuid.UUID | None, str, str | None, int]] = {}
    for cid, details, kind, size in rows:
        data = details or {}
        key = cid or data.get("name")
        seen[key] = (cid, str(data.get("name") or "A collection"), kind or data.get("kind"),
                     int(size if size is not None else data.get("eligible") or 0))  # fmt: skip
    return list(seen.values())


def _satisfied(db: Session, user: User, p: Any) -> list[tuple[uuid.UUID, Any]]:
    """(track, when) for recordings that joined the user's own collections in the period."""
    rows = db.execute(select(CollectionRequirement.satisfied_track_id, func.min(CollectionRequirement.satisfied_at))
                      .join(Collection, Collection.id == CollectionRequirement.collection_id)
                      .where(Collection.owner_id == user.id, CollectionRequirement.satisfaction.in_(OWNED),
                             CollectionRequirement.satisfied_track_id.isnot(None),
                             *_window(CollectionRequirement.satisfied_at, p))
                      .group_by(CollectionRequirement.satisfied_track_id).limit(MAX_TRACKS)).all()  # fmt: skip
    return [(tid, at) for tid, at in rows if tid is not None]


def collection_cards(db: Session, user: User, p: Any) -> list[dict[str, Any]]:
    """The collection insights of a period (see the module docstring)."""
    used = db.scalar(select(exists().where(CollectionHistory.user_id == user.id)))
    if not used:
        return []
    cards: list[dict[str, Any]] = []
    completed = _completed(db, user, p)
    albums = [c for c in completed if c[2] in ALBUM_KINDS]
    if albums:
        cards.append({"type": "collection_albums_completed", "count": len(albums),
                      "examples": [{"collection_id": str(c[0]) if c[0] else None, "name": c[1]} for c in albums[-5:]]})  # fmt: skip
    monitored = db.scalar(select(func.count()).select_from(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring_started_at.isnot(None),
        *_window(FollowedArtist.monitoring_started_at, p))) or 0  # fmt: skip
    if monitored:
        cards.append({"type": "collection_artists_monitored", "count": int(monitored)})
    acquired = db.scalar(select(func.coalesce(func.sum(CollectionHistory.count), 0)).where(
        CollectionHistory.user_id == user.id, CollectionHistory.action == "recording_acquired",
        CollectionHistory.verified.is_(True), *_window(CollectionHistory.updated_at, p))) or 0  # fmt: skip
    if acquired:
        cards.append({"type": "collection_recordings_acquired", "count": int(acquired)})
    sized = [c for c in completed if c[3] > 0]
    if sized:
        best = max(sized, key=lambda c: c[3])
        cards.append({"type": "collection_largest_completed", "collection_id": str(best[0]) if best[0] else None,
                      "name": best[1], "recordings": best[3]})  # fmt: skip
    satisfied = _satisfied(db, user, p)
    ids = [t for t, _ in satisfied]
    if ids:
        artists = Counter(db.scalars(select(TrackArtist.artist_id).where(in_values(TrackArtist.track_id, ids),
                                                                         TrackArtist.role == "primary")))  # fmt: skip
        if artists:
            artist_id, count = artists.most_common(1)[0]
            artist = db.get(Artist, artist_id)
            if artist is not None and count >= 3:
                cards.append({"type": "collection_top_artist", "artist": {"id": str(artist.id), "name": artist.name},
                              "recordings": count})  # fmt: skip
        from sonara.services.metadata.genres import track_genres

        genres: Counter[str] = Counter()
        for entries in track_genres(db, ids[:5000]).values():
            for genre, _, _ in entries[:1]:
                genres[genre.name] += 1
        if genres:
            name, count = genres.most_common(1)[0]
            if count >= 3:
                cards.append({"type": "collection_top_genre", "genre": name, "recordings": count})
        kinds = Counter(db.scalars(select(RecordingVersionAssignment.version_slug).where(
            in_values(RecordingVersionAssignment.track_id, ids), RecordingVersionAssignment.status != "rejected",
            RecordingVersionAssignment.version_slug != "original")))  # fmt: skip
        if kinds:
            slug, count = kinds.most_common(1)[0]
            if count >= 2:
                from sonara.services.versions import detect

                cards.append({"type": "collection_alternative_type", "slug": slug,
                              "name": detect.NAMES.get(slug, slug.replace("_", " ").capitalize()), "recordings": count})  # fmt: skip
        months = Counter(at.strftime("%Y-%m") for _, at in satisfied if at is not None)
        if len(months) >= 2:
            cards.append({"type": "collection_growth", "months": [{"month": m, "recordings": n} for m, n in sorted(months.items())],
                          "total": sum(months.values())})  # fmt: skip
        joined = dict(satisfied)
        liked = [(tid, when) for tid, when in db.execute(select(Favorite.entity_id, Favorite.created_at).where(
            Favorite.user_id == user.id, Favorite.entity_type == "track", in_values(Favorite.entity_id, ids))).all()
                 if joined.get(tid) is not None and when >= joined[tid]]  # fmt: skip
        if liked:
            from sonara.services.rewind.report import track_cards

            examples = [t for t, _ in sorted(liked, key=lambda x: x[1], reverse=True)[:3]]
            snaps = track_cards(db, examples)
            cards.append({"type": "collection_new_favorites", "count": len(liked),
                          "tracks": [snaps[t] for t in examples if t in snaps]})  # fmt: skip
    avoided = db.scalar(select(func.coalesce(func.sum(CollectionHistory.count), 0)).where(
        CollectionHistory.user_id == user.id, CollectionHistory.action == "duplicate_avoided",
        *_window(CollectionHistory.updated_at, p))) or 0  # fmt: skip
    if avoided:
        cards.append({"type": "collection_duplicates_avoided", "count": int(avoided)})
    order = {c: i for i, c in enumerate(CARDS)}
    cards.sort(key=lambda c: order.get(c["type"], 99))
    return cards
