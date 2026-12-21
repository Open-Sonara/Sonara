"""Genre taxonomy: normalization, aliases, classification of tracks and administration.

Genre tags from every source are kept as normalized *keys* on ``track_sources.genre_keys``. A track's
genres are derived from those keys through the taxonomy (genre names and aliases), so renaming, merging
or aliasing a genre re-classifies tracks without rescanning files.

Unknown genres found in a file's own tags become new genres flagged for review (nothing is lost and the
library is browsable immediately). Unknown genres from providers are not created automatically.
A user's genre choice (the ``genres`` field lock) replaces automatic genres for that track.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.sql import in_values
from sonara.models import Genre, GenreAlias, MetadataLock, Track, TrackGenre, TrackSource, User

_SPLIT = re.compile(r"\s*(?:;|\||/|\\|,|\x00)\s*")
_TOKENS = re.compile(r"[^\W_]+")
MAX_GENRES_PER_TRACK = 10
USER_SOURCE = "user"

# How much each source's genre tags are trusted (0-1). Embedded tags are what the owner chose.
SOURCE_CONFIDENCE: dict[str, float] = {"user": 1.0, "embedded": 0.9, "musicbrainz": 0.8, "lastfm": 0.6}
# Sources whose unknown genres may create new (review-flagged) genres.
CREATING_SOURCES = frozenset({"embedded"})
# Community tags only fill in genres for tracks that have none from their tags or MusicBrainz.
FALLBACK_SOURCES = frozenset({"lastfm"})


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def genre_key(value: str) -> str:
    """Spelling-insensitive key: 'Hip-Hop', 'hip hop' and 'HipHop' -> 'hiphop'; 'Drum & Bass' -> 'drumandbass'."""
    text = _fold(value).replace("&", " and ").replace("+", " and ")
    tokens = _TOKENS.findall(text)
    # "drum n bass", "rock'n'roll": a lone "n" between words means "and" (but not in "n/a").
    tokens = ["and" if tok == "n" and 0 < i < len(tokens) - 1 else tok for i, tok in enumerate(tokens)]
    return "".join(tokens)[:120]


def slugify(name: str) -> str:
    return "-".join(_TOKENS.findall(_fold(name).replace("&", " and ")))[:120]


def split_values(values: Iterable[str]) -> list[str]:
    """Split multi-genre strings ('Rock; Pop', 'Hip-Hop/Rap') and drop duplicates and junk."""
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        for part in _SPLIT.split(value or ""):
            part = part.strip().strip("()[]").strip()
            key = genre_key(part)
            if not key or key.isdigit() or len(part) > 60 or key in seen:
                continue
            seen.add(key)
            out.append(part)
    return out[:MAX_GENRES_PER_TRACK]


def display_name(value: str) -> str:
    value = " ".join(value.split())[:100]
    return value.title() if value.islower() or value.isupper() else value


# --- the taxonomy index ----------------------------------------------------------------------------------------


@dataclass(slots=True)
class GenreIndex:
    """Key -> genre id (None = ignored spelling), plus the parent of every genre."""

    keys: dict[str, uuid.UUID | None] = field(default_factory=dict)
    parents: dict[uuid.UUID, uuid.UUID | None] = field(default_factory=dict)

    @classmethod
    def load(cls, db: Session) -> GenreIndex:
        index = cls()
        for genre_id, name, parent_id in db.execute(select(Genre.id, Genre.name, Genre.parent_id)):
            index.keys.setdefault(genre_key(name), genre_id)
            index.parents[genre_id] = parent_id
        for alias, alias_genre_id in db.execute(select(GenreAlias.alias, GenreAlias.genre_id)):
            index.keys[alias] = alias_genre_id
        return index

    def descendants(self, genre_id: uuid.UUID) -> set[uuid.UUID]:
        children: dict[uuid.UUID | None, list[uuid.UUID]] = defaultdict(list)
        for gid, parent in self.parents.items():
            children[parent].append(gid)
        out: set[uuid.UUID] = {genre_id}
        stack: list[uuid.UUID] = [genre_id]
        while stack:
            for child in children.get(stack.pop(), []):
                if child not in out:
                    out.add(child)
                    stack.append(child)
        return out


def _create_auto_genre(db: Session, name: str, key: str, index: GenreIndex) -> uuid.UUID:
    slug = slugify(name) or key
    db.execute(
        insert(Genre)
        .values(id=uuid7(), name=name, slug=slug, is_system=False, auto_created=True, needs_review=True)
        .on_conflict_do_nothing(index_elements=[Genre.slug])
    )
    genre_id = db.scalar(select(Genre.id).where(Genre.slug == slug))
    assert genre_id is not None
    index.keys[key] = genre_id
    index.parents.setdefault(genre_id, None)
    return genre_id


# --- classification --------------------------------------------------------------------------------------------


def source_keys(values: Iterable[str]) -> list[str]:
    return [genre_key(v) for v in split_values(values)]


def _effective_ids(db: Session, track_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, set[uuid.UUID]]:
    return {t: {g.id for g, _, _ in items} for t, items in track_genres(db, track_ids).items()}


def _announce_genres(
    db: Session, before: dict[uuid.UUID, set[uuid.UUID]], track_ids: Sequence[uuid.UUID], source: str
) -> None:
    """``track.genre_assigned`` for each track whose effective genres gained one (only when someone listens)."""
    from sonara.services import hooks

    after = _effective_ids(db, track_ids)
    gained = {t: ids - before.get(t, set()) for t, ids in after.items()}
    gained = {t: ids for t, ids in gained.items() if ids}
    if not gained:
        return
    names = dict(
        db.execute(select(Genre.id, Genre.name).where(Genre.id.in_(set().union(*gained.values())))).all()
    )
    for track_id, ids in gained.items():
        ordered = sorted(ids, key=lambda g: names.get(g, ""))
        hooks.emit(db, "track.genre_assigned", {"track_id": str(track_id), "genres": [names.get(g) for g in ordered],
                                                "genre_ids": [str(g) for g in ordered], "source": source})  # fmt: skip


def classify_tracks(db: Session, track_ids: Sequence[uuid.UUID], index: GenreIndex | None = None) -> None:
    """Recompute automatic ``track_genres`` rows for tracks from their sources' genre keys."""
    if not track_ids:
        return
    from sonara.services import hooks

    before = _effective_ids(db, track_ids) if hooks.wanted(db, "track.genre_assigned") else None
    _classify(db, track_ids, index)
    if before is not None:
        _announce_genres(db, before, track_ids, "automatic")


def _classify(db: Session, track_ids: Sequence[uuid.UUID], index: GenreIndex | None) -> None:
    index = index or GenreIndex.load(db)
    locked = set(
        db.scalars(
            select(MetadataLock.entity_id).where(
                MetadataLock.entity_type == "track",
                MetadataLock.field == "genres",
                in_values(MetadataLock.entity_id, track_ids),
            )
        )
    )
    rows = db.execute(
        select(TrackSource.track_id, TrackSource.source, TrackSource.values, TrackSource.genre_keys).where(
            in_values(TrackSource.track_id, track_ids)
        )
    ).all()
    desired: list[dict[str, object]] = []
    covered: set[uuid.UUID] = set()  # tracks whose own tags or MusicBrainz already give genres
    for track_id, source, values, keys in sorted(rows, key=lambda r: r[1] in FALLBACK_SOURCES):
        if track_id in locked or not keys:
            continue
        if source in FALLBACK_SOURCES and track_id in covered:
            continue
        names = {genre_key(v): v for v in split_values((values or {}).get("genres") or [])}
        confidence = SOURCE_CONFIDENCE.get(source, 0.5)
        chosen: set[uuid.UUID] = set()
        for key in keys:
            if key in index.keys:
                genre_id = index.keys[key]
            elif source in CREATING_SOURCES:
                genre_id = _create_auto_genre(db, display_name(names.get(key, key)), key, index)
            else:
                continue
            if genre_id is not None and genre_id not in chosen:
                chosen.add(genre_id)
                desired.append({"track_id": track_id, "genre_id": genre_id, "source": source,
                                "confidence": confidence})  # fmt: skip
        if chosen and source not in FALLBACK_SOURCES:
            covered.add(track_id)
    # Locked tracks keep only the user's genres; others get exactly the desired automatic rows.
    db.execute(
        delete(TrackGenre).where(in_values(TrackGenre.track_id, track_ids), TrackGenre.source != USER_SOURCE)
    )
    for start in range(0, len(desired), 1000):
        db.execute(insert(TrackGenre).values(desired[start : start + 1000]).on_conflict_do_nothing())


def tracks_with_keys(db: Session, keys: Sequence[str]) -> list[uuid.UUID]:
    if not keys:
        return []
    return list(
        db.scalars(select(TrackSource.track_id).where(TrackSource.genre_keys.overlap(list(keys))).distinct())
    )


def track_genres(
    db: Session, track_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[Genre, str, float]]]:
    """Effective genres per track: the user's choice if any, else every automatic source (best confidence)."""
    if not track_ids:
        return {}
    rows = db.execute(
        select(TrackGenre.track_id, Genre, TrackGenre.source, TrackGenre.confidence)
        .join(Genre, Genre.id == TrackGenre.genre_id)
        .where(in_values(TrackGenre.track_id, track_ids))
        .order_by(TrackGenre.confidence.desc(), Genre.name)
    ).all()
    by_track: dict[uuid.UUID, list[tuple[Genre, str, float]]] = defaultdict(list)
    for track_id, genre, source, confidence in rows:
        by_track[track_id].append((genre, source, float(confidence)))
    out: dict[uuid.UUID, list[tuple[Genre, str, float]]] = {}
    for track_id, items in by_track.items():
        user = [i for i in items if i[1] == USER_SOURCE]
        chosen = user or items
        unique: dict[uuid.UUID, tuple[Genre, str, float]] = {}
        for item in chosen:
            unique.setdefault(item[0].id, item)
        out[track_id] = list(unique.values())
    return out


def set_user_genres(db: Session, track_id: uuid.UUID, genre_ids: Sequence[uuid.UUID]) -> None:
    from sonara.services import hooks

    before = _effective_ids(db, [track_id]) if hooks.wanted(db, "track.genre_assigned") else None
    _set_user_genres(db, track_id, genre_ids)
    if before is not None:
        _announce_genres(db, before, [track_id], USER_SOURCE)


def _set_user_genres(db: Session, track_id: uuid.UUID, genre_ids: Sequence[uuid.UUID]) -> None:
    db.execute(delete(TrackGenre).where(TrackGenre.track_id == track_id, TrackGenre.source == USER_SOURCE))
    if genre_ids:
        db.execute(
            insert(TrackGenre)
            .values(
                [
                    {"track_id": track_id, "genre_id": g, "source": USER_SOURCE, "confidence": 1.0}
                    for g in dict.fromkeys(genre_ids)
                ]
            )
            .on_conflict_do_nothing()
        )


def user_genre_ids(db: Session, track_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(TrackGenre.genre_id)
            .join(Genre, Genre.id == TrackGenre.genre_id)
            .where(TrackGenre.track_id == track_id, TrackGenre.source == USER_SOURCE)
            .order_by(Genre.name)
        )
    )


def require_genres(db: Session, genre_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    ids = list(dict.fromkeys(genre_ids))
    if len(ids) > MAX_GENRES_PER_TRACK:
        raise ValidationFailed({"genre_ids": [f"at most {MAX_GENRES_PER_TRACK} genres per track"]})
    found = set(db.scalars(select(Genre.id).where(in_values(Genre.id, ids)))) if ids else set()
    missing = [str(g) for g in ids if g not in found]
    if missing:
        raise ValidationFailed({"genre_ids": [f"unknown genre {missing[0]}"]})
    return ids


# --- browsing --------------------------------------------------------------------------------------------------


def effective_genre_filter(db: Session, genre_id: uuid.UUID) -> ColumnElement[bool]:
    """SQL condition: the track has this genre or one of its sub-genres (respecting user overrides)."""
    index = GenreIndex.load(db)
    if genre_id not in index.parents:
        raise NotFound("Genre not found.")
    ids = list(index.descendants(genre_id))
    has_user = select(TrackGenre.track_id).where(
        TrackGenre.track_id == Track.id, TrackGenre.source == USER_SOURCE
    )
    user_match = select(TrackGenre.track_id).where(
        TrackGenre.track_id == Track.id, TrackGenre.source == USER_SOURCE, in_values(TrackGenre.genre_id, ids)
    )
    auto_match = select(TrackGenre.track_id).where(
        TrackGenre.track_id == Track.id, in_values(TrackGenre.genre_id, ids)
    )
    return user_match.exists() | (~has_user.exists() & auto_match.exists())


def uncategorized_filter() -> ColumnElement[bool]:
    return ~select(TrackGenre.track_id).where(TrackGenre.track_id == Track.id).exists()


@dataclass(slots=True)
class GenreSummary:
    genre: Genre
    track_count: int
    aliases: list[str]


def list_genres(db: Session) -> tuple[list[GenreSummary], int]:
    counts = dict(
        db.execute(
            select(TrackGenre.genre_id, func.count(func.distinct(TrackGenre.track_id)))
            .join(Track, Track.id == TrackGenre.track_id)
            .where(Track.available.is_(True))
            .group_by(TrackGenre.genre_id)
        ).all()
    )
    aliases: dict[uuid.UUID, list[str]] = defaultdict(list)
    for alias, genre_id in db.execute(
        select(GenreAlias.alias, GenreAlias.genre_id)
        .where(GenreAlias.genre_id.isnot(None))
        .order_by(GenreAlias.alias)
    ):
        if genre_id is not None:
            aliases[genre_id].append(alias)
    genres = list(db.scalars(select(Genre).order_by(Genre.name)))
    uncategorized = int(
        db.scalar(
            select(func.count()).select_from(Track).where(Track.available.is_(True), uncategorized_filter())
        )
        or 0
    )
    return [GenreSummary(g, int(counts.get(g.id, 0)), aliases.get(g.id, [])) for g in genres], uncategorized


def get_genre(db: Session, genre_id: uuid.UUID) -> Genre:
    genre = db.get(Genre, genre_id)
    if genre is None:
        raise NotFound("Genre not found.")
    return genre


def summary(db: Session, genre: Genre) -> GenreSummary:
    count = db.scalar(
        select(func.count(func.distinct(TrackGenre.track_id)))
        .join(Track, Track.id == TrackGenre.track_id)
        .where(TrackGenre.genre_id == genre.id, Track.available.is_(True))
    )
    aliases = list(
        db.scalars(select(GenreAlias.alias).where(GenreAlias.genre_id == genre.id).order_by(GenreAlias.alias))
    )
    return GenreSummary(genre, int(count or 0), aliases)


# --- administration --------------------------------------------------------------------------------------------


def _check_name(db: Session, name: str, *, exclude: uuid.UUID | None = None) -> tuple[str, str, str]:
    name = " ".join(name.split())
    if not name or len(name) > 100:
        raise ValidationFailed({"name": ["1-100 characters"]})
    key, slug = genre_key(name), slugify(name)
    if not key or not slug:
        raise ValidationFailed({"name": ["must contain letters or digits"]})
    index = GenreIndex.load(db)
    if key in index.keys and index.keys[key] != exclude:
        if index.keys[key] is None:
            raise Conflict(f"'{name}' is on the ignored list; remove that alias first.")
        raise Conflict(f"'{name}' is already a genre or an alias of one.")
    clash = select(Genre.id).where(Genre.slug == slug)
    if exclude is not None:
        clash = clash.where(Genre.id != exclude)
    if db.scalar(clash) is not None:
        raise Conflict(f"'{name}' is already a genre.")
    return name, key, slug


def _check_parent(db: Session, genre_id: uuid.UUID | None, parent_id: uuid.UUID | None) -> None:
    if parent_id is None:
        return
    index = GenreIndex.load(db)
    if parent_id not in index.parents:
        raise ValidationFailed({"parent_id": ["unknown genre"]})
    if genre_id is not None and parent_id in index.descendants(genre_id):
        raise ValidationFailed({"parent_id": ["a genre cannot be placed under itself or its sub-genres"]})
    depth, cursor = 1, index.parents.get(parent_id)
    while cursor is not None:
        depth, cursor = depth + 1, index.parents.get(cursor)
    if depth >= 4:
        raise ValidationFailed({"parent_id": ["genres can be nested at most 4 levels deep"]})


def _reclassify_keys(db: Session, keys: Sequence[str]) -> None:
    classify_tracks(db, tracks_with_keys(db, keys))


def create_genre(db: Session, *, name: str, parent_id: uuid.UUID | None, description: str | None) -> Genre:
    name, key, slug = _check_name(db, name)
    _check_parent(db, None, parent_id)
    genre = Genre(name=name, slug=slug, parent_id=parent_id, description=description)
    db.add(genre)
    db.flush()
    _reclassify_keys(db, [key])  # tracks tagged with this spelling but not yet linked
    return genre


def update_genre(db: Session, genre: Genre, fields: dict[str, object]) -> Genre:
    if "name" in fields and fields["name"] != genre.name:
        old_key = genre_key(genre.name)
        name, key, slug = _check_name(db, str(fields["name"]), exclude=genre.id)
        genre.name, genre.slug = name, slug
        if old_key != key:
            # The old spelling keeps pointing here so tracks tagged with it stay in this genre.
            db.execute(
                insert(GenreAlias)
                .values(alias=old_key, genre_id=genre.id, source="rename")
                .on_conflict_do_nothing()
            )
    if "parent_id" in fields:
        parent_id = fields["parent_id"]
        assert parent_id is None or isinstance(parent_id, uuid.UUID)
        _check_parent(db, genre.id, parent_id)
        genre.parent_id = parent_id
    if "description" in fields:
        genre.description = fields["description"]  # type: ignore[assignment]
    if "needs_review" in fields:
        genre.needs_review = bool(fields["needs_review"])
    elif fields:
        genre.needs_review = False  # editing a genre counts as reviewing it
    db.flush()
    return genre


def tagged_keys(db: Session, keys: Sequence[str]) -> set[str]:
    """Which of ``keys`` appear in some track's genre tags."""
    if not keys:
        return set()
    present = (
        select(func.unnest(TrackSource.genre_keys).label("key"))
        .where(TrackSource.genre_keys.overlap(list(keys)))
        .subquery()
    )
    return set(db.scalars(select(present.c.key).distinct())) & set(keys)


def delete_genre(db: Session, genre: Genre, *, actor: User | None = None) -> list[str]:
    """Delete a custom genre. Spellings of it that files are tagged with are added to the ignored list
    (otherwise the next classification would create the genre again); they are returned. Phase 40: the genre goes to
    the recycle bin first, with people's locked genre choices (VG17)."""
    from sonara.services.vault import recycle

    if db.scalar(select(func.count()).select_from(Genre).where(Genre.parent_id == genre.id)):
        raise Conflict("Move or delete this genre's sub-genres first.")
    if genre.is_system:
        raise Conflict("Built-in genres can be renamed or merged, not deleted.")
    recycle.bin_delete(db, "genre", genre, actor_id=actor.id if actor else None)
    keys = [
        genre_key(genre.name),
        *db.scalars(select(GenreAlias.alias).where(GenreAlias.genre_id == genre.id)),
    ]
    ignore = sorted(tagged_keys(db, keys))
    affected = tracks_with_keys(db, keys)
    db.delete(genre)
    db.flush()
    for key in ignore:
        db.execute(
            insert(GenreAlias)
            .values(alias=key, genre_id=None, source="user")
            .on_conflict_do_update(
                index_elements=[GenreAlias.alias], set_={"genre_id": None, "source": "user"}
            )
        )
    classify_tracks(db, affected)
    return ignore


def merge_genres(db: Session, target: Genre, source_ids: Sequence[uuid.UUID]) -> Genre:
    sources = [db.get(Genre, s) for s in dict.fromkeys(source_ids) if s != target.id]
    if not sources or any(s is None for s in sources):
        raise ValidationFailed({"source_ids": ["choose existing genres other than the target"]})
    index = GenreIndex.load(db)
    for source in sources:
        assert source is not None
        if target.id in index.descendants(source.id):
            raise ValidationFailed({"source_ids": [f"'{source.name}' contains the target genre"]})
    for source in sources:
        assert source is not None
        db.execute(update(Genre).where(Genre.parent_id == source.id).values(parent_id=target.id))
        db.execute(update(GenreAlias).where(GenreAlias.genre_id == source.id).values(genre_id=target.id))
        db.execute(
            insert(GenreAlias)
            .values(alias=genre_key(source.name), genre_id=target.id, source="merge")
            .on_conflict_do_update(
                index_elements=[GenreAlias.alias], set_={"genre_id": target.id, "source": "merge"}
            )
        )
        moved = db.execute(
            select(TrackGenre.track_id, TrackGenre.source, TrackGenre.confidence).where(
                TrackGenre.genre_id == source.id
            )
        ).all()
        if moved:
            db.execute(
                insert(TrackGenre)
                .values(
                    [
                        {"track_id": t, "genre_id": target.id, "source": s, "confidence": c}
                        for t, s, c in moved
                    ]
                )
                .on_conflict_do_nothing()
            )
        from sonara.services.quality import merges as quality_merges

        quality_merges.on_genre_merge(db, source.id, target.id)  # Phase 36: profile assignments
        from sonara.services.blend import merges as blend_merges

        blend_merges.on_genre_merge(db, source.id, target.id)  # Phase 42: rules and vetoes of Blends
        from sonara.services.insights import merges as insights_merges

        insights_merges.merged(
            db, "genre", source.id, target.id
        )  # Phase 43: saved filters, dashboards, reports
        from sonara.services.visualizer import merges as visualizer_merges

        visualizer_merges.merged(db, "genre", source.id, target.id)  # Phase 44: rules and timelines
        db.delete(source)
    db.flush()
    target.needs_review = False
    return target


def add_alias(db: Session, genre: Genre, spelling: str) -> str:
    key = genre_key(spelling)
    if not key:
        raise ValidationFailed({"alias": ["must contain letters or digits"]})
    index = GenreIndex.load(db)
    owner = index.keys.get(key)
    if owner == genre.id:
        return key
    if owner is not None:
        other = db.get(Genre, owner)
        if other is not None and genre_key(other.name) == key:
            raise Conflict(f"'{spelling}' is the genre '{other.name}'; merge the genres instead.")
    db.execute(
        insert(GenreAlias)
        .values(alias=key, genre_id=genre.id, source="user")
        .on_conflict_do_update(
            index_elements=[GenreAlias.alias], set_={"genre_id": genre.id, "source": "user"}
        )
    )
    _reclassify_keys(db, [key])
    return key


def ignore_spelling(db: Session, spelling: str) -> str:
    key = genre_key(spelling)
    if not key:
        raise ValidationFailed({"alias": ["must contain letters or digits"]})
    db.execute(
        insert(GenreAlias)
        .values(alias=key, genre_id=None, source="user")
        .on_conflict_do_update(index_elements=[GenreAlias.alias], set_={"genre_id": None, "source": "user"})
    )
    _reclassify_keys(db, [key])
    return key


def remove_alias(db: Session, alias: str) -> None:
    key = genre_key(alias)
    row = db.get(GenreAlias, key)
    if row is None:
        raise NotFound("Alias not found.")
    db.delete(row)
    db.flush()
    _reclassify_keys(db, [key])


def ignored_spellings(db: Session) -> list[str]:
    return list(
        db.scalars(select(GenreAlias.alias).where(GenreAlias.genre_id.is_(None)).order_by(GenreAlias.alias))
    )
