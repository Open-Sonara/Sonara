"""Metadata editor: single and bulk edits with field locks, history and undo; artist/album merges; artwork.

Editing a field locks it, so scans and enrichment never overwrite it. Unlocking a field re-resolves it
from the track's sources. Every edit is a change set whose entries can be undone (entries whose value
changed again since are reported as conflicts and left alone). Merges are recorded but cannot be undone.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    AlbumAlias,
    Artist,
    ArtistAlias,
    Artwork,
    AudioFile,
    Genre,
    MetadataChangeSet,
    Mood,
    Track,
    TrackArtist,
    User,
)
from sonara.services.library import artwork as artwork_service
from sonara.services.library.catalog import (
    CatalogCache,
    get_or_create_album,
    get_or_create_artist,
    prune_entities,
    refresh_search_text,
    resolve_and_apply,
    role_ids,
    set_role_links,
)
from sonara.services.library.text import fold, sort_name
from sonara.services.metadata import categories, history
from sonara.services.metadata import genres as genre_service

TRACK_FIELDS = ("title", "artists", "featured_artists", "album", "track_number", "disc_number", "year",
                "explicit", "isrc", "composer", "genres", "moods", "activities", "languages")  # fmt: skip
_MOOD_KIND = {"moods": "mood", "activities": "activity"}
BULK_FIELDS = frozenset(TRACK_FIELDS) - {"title", "track_number", "isrc"}
ALBUM_FIELDS = ("title", "album_artist", "release_year", "release_date", "original_year", "label", "album_type",
                "compilation", "artwork")  # fmt: skip
ARTIST_FIELDS = ("name", "sort_name", "artwork")
ALBUM_TYPES = ("album", "single", "ep", "compilation", "live", "soundtrack", "remix", "other")
MAX_BULK = 1000


# --- snapshots (JSON values stored in history) ---------------------------------------------------------------


def _artists_value(db: Session, ids: Sequence[uuid.UUID]) -> dict[str, list[str]]:
    names = (
        dict(db.execute(select(Artist.id, Artist.name).where(in_values(Artist.id, ids))).all()) if ids else {}
    )
    return {"ids": [str(i) for i in ids], "names": [names.get(i, "") for i in ids]}


def track_snapshot(db: Session, track: Track) -> dict[str, Any]:
    album = db.get(Album, track.album_id) if track.album_id else None
    return {
        "title": track.title,
        "artists": _artists_value(db, role_ids(track, "primary")),
        "featured_artists": _artists_value(db, role_ids(track, "featured")),
        "album": {"id": str(album.id), "title": album.title, "album_artist": album.album_artist.name}
        if album
        else None,
        "track_number": track.track_number,
        "disc_number": track.disc_number,
        "year": track.release_year,
        "explicit": track.explicit,
        "isrc": track.isrc,
        "composer": track.composer,
        "genres": [str(g) for g in genre_service.user_genre_ids(db, track.id)],
        "moods": [str(m) for m in categories.user_moods(db, track.id, "mood")],
        "activities": [str(m) for m in categories.user_moods(db, track.id, "activity")],
        "languages": categories.user_languages(db, track.id),
    }


def album_snapshot(album: Album) -> dict[str, Any]:
    return {
        "title": album.title,
        "album_artist": {"id": str(album.album_artist_id), "name": album.album_artist.name},
        "release_year": album.release_year,
        "release_date": album.release_date.isoformat() if album.release_date else None,
        "original_year": album.original_year,
        "label": album.label,
        "album_type": album.album_type,
        "compilation": album.compilation,
        "artwork": str(album.artwork_id) if album.artwork_id else None,
    }


def artist_snapshot(artist: Artist) -> dict[str, Any]:
    return {
        "name": artist.name,
        "sort_name": artist.sort_name,
        "artwork": str(artist.artwork_id) if artist.artwork_id else None,
    }


def _same(name: str, current: Any, expected: Any) -> bool:
    """Whether a field still holds the value a change left (artists/albums compare by id)."""
    if name in ("artists", "featured_artists"):
        return (current or {}).get("ids") == (expected or {}).get("ids")
    if name == "album":
        return (current or {}).get("id") == (expected or {}).get("id")
    if name == "album_artist":
        return (current or {}).get("id") == (expected or {}).get("id")
    return bool(current == expected)


# --- track field application ---------------------------------------------------------------------------------


def _names(value: object, field: str, *, minimum: int) -> list[str]:
    if not isinstance(value, list):
        raise ValidationFailed({field: ["must be a list of names"]})
    names = [" ".join(str(n).split()) for n in value if str(n).strip()]
    names = list(dict.fromkeys(names))
    if len(names) < minimum or len(names) > 20 or any(len(n) > 500 for n in names):
        raise ValidationFailed({field: [f"{minimum}-20 names of at most 500 characters"]})
    return names


def _set_album(
    db: Session, track: Track, title: str | None, album_artist: str | None, cache: CatalogCache
) -> None:
    if title is None or not title.strip():
        track.album_id = None
        return
    title = " ".join(title.split())[:500]
    current = db.get(Album, track.album_id) if track.album_id else None
    primary = role_ids(track, "primary")
    if album_artist and album_artist.strip():
        artist_id = get_or_create_artist(db, album_artist, None, cache)
    elif current is not None:
        artist_id = current.album_artist_id
    elif primary:
        artist_id = primary[0]
    else:
        artist_id = get_or_create_artist(db, "Unknown Artist", None, cache)
    track.album_id = get_or_create_album(db, title, artist_id, None, cache)


def _apply_track_change(db: Session, track: Track, name: str, value: Any, cache: CatalogCache) -> None:
    if name == "title":
        title = " ".join(str(value or "").split())
        if not title or len(title) > 500:
            raise ValidationFailed({"title": ["1-500 characters"]})
        from sonara.services.library.text import version_tags

        track.title, track.title_normalized, track.version_tags = (
            title,
            fold(title)[:500],
            version_tags(title),
        )
    elif name in ("artists", "featured_artists"):
        names = _names(value, name, minimum=1 if name == "artists" else 0)
        ids = [get_or_create_artist(db, n, None, cache) for n in names]
        if name == "featured_artists":
            primary = set(role_ids(track, "primary"))
            ids = [i for i in ids if i not in primary]
        set_role_links(track, "primary" if name == "artists" else "featured", ids)
    elif name == "album":
        title, album_artist = value
        _set_album(db, track, title, album_artist, cache)
    elif name in ("track_number", "disc_number"):
        limit = 999 if name == "track_number" else 99
        if value is not None and (not isinstance(value, int) or not 1 <= value <= limit):
            raise ValidationFailed({name: [f"1-{limit} or null"]})
        setattr(track, name, value)
    elif name == "year":
        if value is not None and (not isinstance(value, int) or not 1000 <= value <= 2100):
            raise ValidationFailed({"year": ["1000-2100 or null"]})
        track.release_year = value
    elif name == "explicit":
        track.explicit = value
    elif name == "isrc":
        from sonara.services.library.catalog import _isrc

        if value and _isrc(str(value)) is None:
            raise ValidationFailed({"isrc": ["not a valid ISRC (e.g. USRC17607839)"]})
        track.isrc = _isrc(str(value)) if value else None
    elif name == "composer":
        composer = " ".join(str(value).split()) if value else None
        track.composer = composer[:500] if composer else None
    elif name == "genres":
        genre_service.set_user_genres(db, track.id, genre_service.require_genres(db, value or []))
    elif name in _MOOD_KIND:
        ids = categories.require_moods(db, value or [], _MOOD_KIND[name], name)
        categories.set_user_moods(db, track.id, _MOOD_KIND[name], ids)
    elif name == "languages":
        categories.set_user_languages(db, track.id, categories.require_languages(value or []))
    else:  # pragma: no cover - guarded by callers
        raise ValidationFailed({name: ["not editable"]})


def _restore_track_field(db: Session, track: Track, name: str, value: Any, cache: CatalogCache) -> None:
    """Put back a snapshot value (from history) on a track."""
    if name in ("artists", "featured_artists"):
        value = value or {"ids": [], "names": []}
        ids = [uuid.UUID(i) for i in value.get("ids", [])]
        existing = set(db.scalars(select(Artist.id).where(in_values(Artist.id, ids)))) if ids else set()
        if ids and len(existing) == len(ids):
            set_role_links(track, "primary" if name == "artists" else "featured", ids)
        else:
            _apply_track_change(db, track, name, value.get("names", []), cache)
    elif name == "album":
        if value is None:
            track.album_id = None
        elif db.get(Album, uuid.UUID(value["id"])) is not None:
            track.album_id = uuid.UUID(value["id"])
        else:
            _set_album(db, track, value.get("title"), value.get("album_artist"), cache)
    elif name in _MOOD_KIND:
        wanted = [uuid.UUID(m) for m in value or []]
        known = set(db.scalars(select(Mood.id).where(Mood.id.in_(wanted)))) if wanted else set()
        categories.set_user_moods(db, track.id, _MOOD_KIND[name], [m for m in wanted if m in known])
    elif name == "languages":
        categories.set_user_languages(db, track.id, list(value or []))
    elif name == "genres":
        ids = [uuid.UUID(g) for g in value or []]
        known = set(db.scalars(select(Genre.id).where(in_values(Genre.id, ids)))) if ids else set()
        genre_service.set_user_genres(db, track.id, [g for g in ids if g in known])
    else:
        _apply_track_change(db, track, name, value, cache)


def _finish_track(
    db: Session,
    user: User | None,
    track: Track,
    change_set: MetadataChangeSet,
    before: dict[str, Any],
    locks_before: set[str],
    cache: CatalogCache,
    *,
    reresolve: bool,
    old_album_id: uuid.UUID | None,
    old_artist_ids: set[uuid.UUID],
) -> None:
    db.flush()
    db.expire(track, ["album"])
    locks_now = history.locked_fields(db, "track", track.id)
    if reresolve:
        resolve_and_apply(db, track, cache=cache)
    else:
        genre_service.classify_tracks(db, [track.id], cache.genres(db))
        categories.classify_tracks(db, [track.id], infer=cache.infer(db))
        sources = dict(track.field_sources or {})
        for name in locks_now:
            sources[name] = "user"
        track.field_sources = sources
        refresh_search_text(db, track)
    db.flush()
    after = track_snapshot(db, track)
    for name in TRACK_FIELDS:
        history.record(db, change_set, "track", track.id, name, before[name], after[name],
                       old_locked=name in locks_before, new_locked=name in locks_now)  # fmt: skip
    current_artists = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    prune_entities(
        db,
        album_ids=[old_album_id] if old_album_id and old_album_id != track.album_id else [],
        artist_ids=list(old_artist_ids - current_artists),
    )


def edit_track(
    db: Session,
    user: User | None,
    track: Track,
    changes: dict[str, Any],
    *,
    lock: Iterable[str] = (),
    unlock: Iterable[str] = (),
    change_set: MetadataChangeSet,
    cache: CatalogCache,
) -> None:
    """Apply edits (each edited field becomes locked), explicit locks and unlocks to one track."""
    lock, unlock = set(lock), set(unlock)
    edited = {"album" if k == "album_artist" else k for k in changes}
    unknown = (edited | lock | unlock) - set(TRACK_FIELDS)
    if unknown:
        raise ValidationFailed({sorted(unknown)[0]: ["not an editable field"]})
    if (edited | lock) & unlock:
        raise ValidationFailed(
            {sorted((edited | lock) & unlock)[0]: ["cannot be edited or locked and unlocked at once"]}
        )
    before = track_snapshot(db, track)
    locks_before = history.locked_fields(db, "track", track.id)
    old_album_id = track.album_id
    old_artists = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))

    if "album" in changes or "album_artist" in changes:
        current = db.get(Album, track.album_id) if track.album_id else None
        title = changes.get("album", current.title if current else None)
        if not title and changes.get("album_artist"):
            raise ValidationFailed({"album_artist": ["set an album title too"]})
        _apply_track_change(db, track, "album", (title, changes.get("album_artist")), cache)
    for name, value in changes.items():
        if name not in ("album", "album_artist"):
            _apply_track_change(db, track, name, value, cache)
            db.flush()
    if "genres" in lock and "genres" not in changes:
        # Locking genres without choosing keeps the current genres as the user's choice.
        current_genres = genre_service.track_genres(db, [track.id]).get(track.id, [])
        genre_service.set_user_genres(db, track.id, [g.id for g, _, _ in current_genres])
    for name, kind in _MOOD_KIND.items():
        if name in lock and name not in changes:
            effective = categories.effective_moods(db, [track.id]).get(track.id, [])
            kinds = (
                dict(db.execute(select(Mood.id, Mood.kind).where(Mood.id.in_(effective))).all())
                if effective
                else {}
            )
            categories.set_user_moods(db, track.id, kind, [m for m in effective if kinds.get(m) == kind])
    if "languages" in lock and "languages" not in changes:
        current_languages = categories.effective_languages(db, [track.id]).get(track.id, [])
        categories.set_user_languages(db, track.id, [code for code, _, _ in current_languages])
    for name in edited | lock:
        history.set_lock(db, "track", track.id, name, True, user.id if user else None)
    for name in unlock:
        history.set_lock(db, "track", track.id, name, False, None)
        if name == "genres":
            genre_service.set_user_genres(db, track.id, [])
        elif name in _MOOD_KIND:
            categories.set_user_moods(db, track.id, _MOOD_KIND[name], [])
        elif name == "languages":
            categories.set_user_languages(db, track.id, [])
    _finish_track(db, user, track, change_set, before, locks_before, cache, reresolve=bool(unlock),
                  old_album_id=old_album_id, old_artist_ids=old_artists)  # fmt: skip
    from sonara.services import hooks

    hooks.emit(
        db, "track.metadata_updated", {"track_id": str(track.id), "fields": sorted(edited), "source": "user"}
    )


def apply_source_values(
    db: Session,
    track: Track,
    changes: dict[str, Any],
    *,
    lock: Iterable[str] = (),
    change_set: MetadataChangeSet,
    cache: CatalogCache,
    field_source: str,
) -> list[str]:
    """Apply values an import source gave (Sonara Migration, Phase 38) to one track: unlike :func:`edit_track` they
    are not a person's edit, so only the fields in ``lock`` are locked (with no person as the locker: the fields a
    policy says the source wins), and ``field_sources`` names ``field_source`` for every applied field. ``album``
    takes ``(title, album_artist)``. Entries go to ``change_set`` (undoable like any edit, which reports fields that
    changed again since). Never writes the files. Returns the fields whose value changed."""
    unknown = set(changes) - set(TRACK_FIELDS)
    if unknown:
        raise ValidationFailed({sorted(unknown)[0]: ["not an editable field"]})
    before = track_snapshot(db, track)
    locks_before = history.locked_fields(db, "track", track.id)
    old_album_id = track.album_id
    old_artists = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    if "album" in changes:
        _apply_track_change(db, track, "album", changes["album"], cache)
    for name, value in changes.items():
        if name != "album":
            _apply_track_change(db, track, name, value, cache)
            db.flush()
    if "artists" in changes:
        # a name credited as a main artist now isn't also a featured one
        primary = set(role_ids(track, "primary"))
        featured = role_ids(track, "featured")
        if primary & set(featured):
            set_role_links(track, "featured", [a for a in featured if a not in primary])
    for name in lock:
        history.set_lock(db, "track", track.id, name, True, None)
    db.flush()
    db.expire(track, ["album"])
    sources = dict(track.field_sources or {})
    for name in changes:
        sources[name] = field_source
    track.field_sources = sources
    refresh_search_text(db, track)
    db.flush()
    after = track_snapshot(db, track)
    locks_now = history.locked_fields(db, "track", track.id)
    for name in TRACK_FIELDS:
        history.record(db, change_set, "track", track.id, name, before[name], after[name],
                       old_locked=name in locks_before, new_locked=name in locks_now)  # fmt: skip
    current_artists = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    prune_entities(db, album_ids=[old_album_id] if old_album_id and old_album_id != track.album_id else [],
                   artist_ids=list(old_artists - current_artists))  # fmt: skip
    changed = [name for name in TRACK_FIELDS if not _same(name, before[name], after[name])]
    if changed:
        from sonara.services import hooks

        hooks.emit(
            db,
            "track.metadata_updated",
            {"track_id": str(track.id), "fields": changed, "source": "migration"},
        )
    return changed


def get_track(db: Session, track_id: uuid.UUID) -> Track:
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    return track


def edit_one(
    db: Session,
    user: User | None,
    track: Track,
    changes: dict[str, Any],
    lock: Iterable[str],
    unlock: Iterable[str],
) -> MetadataChangeSet:
    change_set = history.new_change_set(db, user, action="edit", entity_type="track",
                                        summary=f"Edited “{track.title}”")  # fmt: skip
    edit_track(
        db, user, track, changes, lock=lock, unlock=unlock, change_set=change_set, cache=CatalogCache()
    )
    return history.finish(db, change_set)


def bulk_edit(
    db: Session,
    user: User,
    track_ids: Sequence[uuid.UUID],
    changes: dict[str, Any],
    *,
    add_genres: Sequence[uuid.UUID] = (),
    remove_genres: Sequence[uuid.UUID] = (),
    lock: Iterable[str] = (),
    unlock: Iterable[str] = (),
) -> MetadataChangeSet:
    ids = list(dict.fromkeys(track_ids))
    if not ids or len(ids) > MAX_BULK:
        raise ValidationFailed({"track_ids": [f"choose 1-{MAX_BULK} tracks"]})
    not_bulk = {"album" if k == "album_artist" else k for k in changes} - BULK_FIELDS
    if not_bulk:
        raise ValidationFailed({sorted(not_bulk)[0]: ["cannot be set on several tracks at once"]})
    if (add_genres or remove_genres) and "genres" in changes:
        raise ValidationFailed({"genres": ["set genres or add/remove them, not both"]})
    add = genre_service.require_genres(db, add_genres) if add_genres else []
    remove = set(remove_genres)
    tracks = list(db.scalars(select(Track).where(in_values(Track.id, ids))))
    if len(tracks) != len(ids):
        raise ValidationFailed({"track_ids": ["some tracks do not exist"]})
    change_set = history.new_change_set(db, user, action="bulk_edit", entity_type="track",
                                        summary=f"Edited {len(tracks)} tracks")  # fmt: skip
    cache = CatalogCache()
    for track in tracks:
        per_track = dict(changes)
        if add or remove:
            current = [g.id for g, _, _ in genre_service.track_genres(db, [track.id]).get(track.id, [])]
            per_track["genres"] = [g for g in dict.fromkeys([*current, *add]) if g not in remove]
        edit_track(db, user, track, per_track, lock=lock, unlock=unlock, change_set=change_set, cache=cache)
    return history.finish(db, change_set)


# --- albums -------------------------------------------------------------------------------------------------


def get_album(db: Session, album_id: uuid.UUID) -> Album:
    album = db.get(Album, album_id)
    if album is None:
        raise NotFound("Album not found.")
    return album


def _album_identity_free(db: Session, album: Album, artist_id: uuid.UUID, title_key: str) -> None:
    if album.musicbrainz_release_id is not None:
        return
    clash = db.scalar(
        select(Album.id).where(
            Album.album_artist_id == artist_id,
            Album.title_normalized == title_key,
            Album.musicbrainz_release_id.is_(None),
            Album.id != album.id,
        )
    )
    if clash is not None:
        raise Conflict("Another album by this artist already has that title; merge the albums instead.",
                       details={"album_id": str(clash)})  # fmt: skip


def _add_album_alias(db: Session, album: Album) -> None:
    db.execute(
        insert(AlbumAlias)
        .values(
            album_artist_id=album.album_artist_id, title_normalized=album.title_normalized, album_id=album.id
        )
        .on_conflict_do_update(
            index_elements=[AlbumAlias.album_artist_id, AlbumAlias.title_normalized],
            set_={"album_id": album.id},
        )
    )


def _apply_album_change(db: Session, album: Album, name: str, value: Any, cache: CatalogCache) -> None:
    if name == "title":
        title = " ".join(str(value or "").split())
        if not title or len(title) > 500:
            raise ValidationFailed({"title": ["1-500 characters"]})
        key = fold(title)[:500]
        if key != album.title_normalized:
            _album_identity_free(db, album, album.album_artist_id, key)
            _add_album_alias(db, album)  # the old title keeps mapping files to this album
        album.title, album.title_normalized = title, key
    elif name == "album_artist":
        artist_name = " ".join(str(value or "").split())
        if not artist_name or len(artist_name) > 500:
            raise ValidationFailed({"album_artist": ["1-500 characters"]})
        artist_id = get_or_create_artist(db, artist_name, None, cache)
        if artist_id != album.album_artist_id:
            _album_identity_free(db, album, artist_id, album.title_normalized)
            _add_album_alias(db, album)
            album.album_artist_id = artist_id
            db.flush()
            db.refresh(album, ["album_artist"])
    elif name in ("release_year", "original_year"):
        if value is not None and (not isinstance(value, int) or not 1000 <= value <= 2100):
            raise ValidationFailed({name: ["1000-2100 or null"]})
        setattr(album, name, value)
    elif name == "release_date":
        try:
            album.release_date = date.fromisoformat(value) if value else None
        except (TypeError, ValueError) as exc:
            raise ValidationFailed({"release_date": ["use YYYY-MM-DD"]}) from exc
    elif name == "label":
        label = " ".join(str(value).split()) if value else None
        album.label = label[:300] if label else None
    elif name == "album_type":
        if value not in ALBUM_TYPES:
            raise ValidationFailed({"album_type": [f"one of {', '.join(ALBUM_TYPES)}"]})
        album.album_type = value
    elif name == "compilation":
        album.compilation = bool(value)
    elif name == "artwork":
        artwork_id = uuid.UUID(value) if value else None
        if artwork_id is not None and db.get(Artwork, artwork_id) is None:
            raise ValidationFailed({"artwork": ["that image no longer exists"]})
        album.artwork_id = artwork_id
    else:  # pragma: no cover
        raise ValidationFailed({name: ["not editable"]})


def _restore_album_field(db: Session, album: Album, name: str, value: Any, cache: CatalogCache) -> None:
    if name == "album_artist":
        artist_id = uuid.UUID(value["id"])
        if db.get(Artist, artist_id) is not None:
            if artist_id != album.album_artist_id:
                _album_identity_free(db, album, artist_id, album.title_normalized)
                album.album_artist_id = artist_id
                db.flush()
                db.refresh(album, ["album_artist"])
        else:
            _apply_album_change(db, album, name, value["name"], cache)
    else:
        _apply_album_change(db, album, name, value, cache)


def _refresh_album_tracks(db: Session, album_id: uuid.UUID) -> None:
    from sonara.services import hooks

    for track in db.scalars(select(Track).where(Track.album_id == album_id)):
        refresh_search_text(db, track)
        hooks.emit(
            db, "track.metadata_updated", {"track_id": str(track.id), "fields": ["album"], "source": "user"}
        )


def edit_album(
    db: Session,
    user: User,
    album: Album,
    changes: dict[str, Any],
    *,
    lock: Iterable[str] = (),
    unlock: Iterable[str] = (),
    lock_edited: bool = True,
) -> MetadataChangeSet:
    lock, unlock = set(lock), set(unlock)
    unknown = (set(changes) | lock | unlock) - set(ALBUM_FIELDS)
    if unknown:
        raise ValidationFailed({sorted(unknown)[0]: ["not an editable field"]})
    locking = (set(changes) if lock_edited else set()) | lock
    if locking & unlock:
        raise ValidationFailed({sorted(locking & unlock)[0]: ["cannot be edited and unlocked at once"]})
    change_set = history.new_change_set(db, user, action="edit", entity_type="album",
                                        summary=f"Edited album “{album.title}”")  # fmt: skip
    before, locks_before = album_snapshot(album), history.locked_fields(db, "album", album.id)
    old_artist = album.album_artist_id
    cache = CatalogCache()
    for name, value in changes.items():
        _apply_album_change(db, album, name, value, cache)
    for name in locking:
        history.set_lock(db, "album", album.id, name, True, user.id)
    for name in unlock:
        history.set_lock(db, "album", album.id, name, False, None)
    db.flush()
    if "title" in changes:
        _refresh_album_tracks(db, album.id)
    _record_entity(db, change_set, "album", album.id, before, album_snapshot(album), locks_before)
    prune_entities(db, album_ids=[], artist_ids=[old_artist] if old_artist != album.album_artist_id else [])
    return history.finish(db, change_set)


def _record_entity(
    db: Session,
    change_set: MetadataChangeSet,
    entity_type: str,
    entity_id: uuid.UUID,
    before: dict[str, Any],
    after: dict[str, Any],
    locks_before: set[str],
) -> None:
    locks_now = history.locked_fields(db, entity_type, entity_id)
    for name in before:
        history.record(db, change_set, entity_type, entity_id, name, before[name], after[name],
                       old_locked=name in locks_before, new_locked=name in locks_now)  # fmt: skip


# --- artists ------------------------------------------------------------------------------------------------


def get_artist(db: Session, artist_id: uuid.UUID) -> Artist:
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise NotFound("Artist not found.")
    return artist


def _add_artist_alias(db: Session, key: str, artist_id: uuid.UUID, source: str = "user") -> None:
    db.execute(
        insert(ArtistAlias)
        .values(name_normalized=key[:500], artist_id=artist_id, source=source)
        .on_conflict_do_update(index_elements=[ArtistAlias.name_normalized], set_={"artist_id": artist_id})
    )


def _apply_artist_change(db: Session, artist: Artist, name: str, value: Any, locks: set[str]) -> None:
    if name == "name":
        new_name = " ".join(str(value or "").split())
        if not new_name or len(new_name) > 500:
            raise ValidationFailed({"name": ["1-500 characters"]})
        key = fold(new_name)[:500]
        if key != artist.name_normalized:
            if artist.musicbrainz_id is None:
                clash = db.scalar(
                    select(Artist.id).where(
                        Artist.name_normalized == key, Artist.musicbrainz_id.is_(None), Artist.id != artist.id
                    )
                )
                if clash is not None:
                    raise Conflict("Another artist already has that name; merge the artists instead.",
                                   details={"artist_id": str(clash)})  # fmt: skip
            _add_artist_alias(db, artist.name_normalized, artist.id)
            db.execute(
                update(ArtistAlias).where(ArtistAlias.name_normalized == key).values(artist_id=artist.id)
            )
        artist.name, artist.name_normalized = new_name, key
        if "sort_name" not in locks:
            artist.sort_name = sort_name(new_name)[:500]
    elif name == "sort_name":
        value = " ".join(str(value or "").split())
        if not value or len(value) > 500:
            raise ValidationFailed({"sort_name": ["1-500 characters"]})
        artist.sort_name = value
    elif name == "artwork":
        artwork_id = uuid.UUID(value) if value else None
        if artwork_id is not None and db.get(Artwork, artwork_id) is None:
            raise ValidationFailed({"artwork": ["that image no longer exists"]})
        artist.artwork_id = artwork_id
    else:  # pragma: no cover
        raise ValidationFailed({name: ["not editable"]})


def _refresh_artist_tracks(db: Session, artist_id: uuid.UUID) -> None:
    from sonara.services import hooks

    for track in db.scalars(
        select(Track).where(
            Track.id.in_(select(TrackArtist.track_id).where(TrackArtist.artist_id == artist_id))
        )
    ):
        refresh_search_text(db, track)
        hooks.emit(db, "track.metadata_updated", {"track_id": str(track.id), "fields": ["artists"],
                                                  "source": "user"})  # fmt: skip


def edit_artist(
    db: Session,
    user: User,
    artist: Artist,
    changes: dict[str, Any],
    *,
    lock: Iterable[str] = (),
    unlock: Iterable[str] = (),
    lock_edited: bool = True,
) -> MetadataChangeSet:
    lock, unlock = set(lock), set(unlock)
    unknown = (set(changes) | lock | unlock) - set(ARTIST_FIELDS)
    if unknown:
        raise ValidationFailed({sorted(unknown)[0]: ["not an editable field"]})
    locking = (set(changes) if lock_edited else set()) | lock
    if locking & unlock:
        raise ValidationFailed({sorted(locking & unlock)[0]: ["cannot be edited and unlocked at once"]})
    change_set = history.new_change_set(db, user, action="edit", entity_type="artist",
                                        summary=f"Edited artist “{artist.name}”")  # fmt: skip
    before, locks_before = artist_snapshot(artist), history.locked_fields(db, "artist", artist.id)
    for name, value in changes.items():
        _apply_artist_change(db, artist, name, value, locks_before | locking)
    for name in locking:
        history.set_lock(db, "artist", artist.id, name, True, user.id)
    for name in unlock:
        history.set_lock(db, "artist", artist.id, name, False, None)
    db.flush()
    if "name" in changes:
        _refresh_artist_tracks(db, artist.id)
    _record_entity(db, change_set, "artist", artist.id, before, artist_snapshot(artist), locks_before)
    return history.finish(db, change_set)


# --- artwork ------------------------------------------------------------------------------------------------


def set_artwork(db: Session, user: User, entity: Album | Artist, data: bytes) -> MetadataChangeSet:
    try:
        art = artwork_service.store_image(db, data, source="user")
    except artwork_service.InvalidImage as exc:
        raise ValidationFailed({"file": [str(exc)]}) from exc
    if isinstance(entity, Album):
        return edit_album(db, user, entity, {"artwork": str(art.id)})
    return edit_artist(db, user, entity, {"artwork": str(art.id)})


def reset_artwork(db: Session, user: User, entity: Album | Artist) -> MetadataChangeSet:
    """Drop a chosen image and go back to the artwork found in the files (the field is unlocked)."""
    if isinstance(entity, Album):
        found = db.scalar(
            select(AudioFile.artwork_id)
            .join(Track, Track.id == AudioFile.track_id)
            .where(
                Track.album_id == entity.id, AudioFile.artwork_id.isnot(None), AudioFile.status == "present"
            )
            .order_by(Track.disc_number.nulls_last(), Track.track_number.nulls_last())
            .limit(1)
        )
        return edit_album(db, user, entity, {"artwork": str(found) if found else None}, unlock={"artwork"},
                          lock_edited=False)  # fmt: skip
    return edit_artist(db, user, entity, {"artwork": None}, unlock={"artwork"}, lock_edited=False)


# --- undo ---------------------------------------------------------------------------------------------------


def undo(
    db: Session, user: User, change_set: MetadataChangeSet
) -> tuple[MetadataChangeSet, list[dict[str, str]]]:
    if not change_set.undoable:
        raise Conflict("This change can't be undone.")
    if change_set.undone_at is not None:
        raise Conflict("This change was already undone.")
    revert = history.new_change_set(db, user, action="undo", entity_type=change_set.entity_type,
                                    summary=f"Undo: {change_set.summary}"[:300], reverts_id=change_set.id)  # fmt: skip
    grouped: dict[tuple[str, uuid.UUID], list[Any]] = defaultdict(list)
    for entry in history.entries(db, change_set.id):
        grouped[(entry.entity_type, entry.entity_id)].append(entry)
    conflicts: list[dict[str, str]] = []
    cache = CatalogCache()
    for (entity_type, entity_id), items in grouped.items():
        if entity_type == "track":
            _undo_track(db, user, entity_id, items, revert, conflicts, cache)
        else:
            _undo_entity(db, user, entity_type, entity_id, items, revert, conflicts, cache)
    change_set.undone_at = utcnow()
    return history.finish(db, revert), conflicts


def _undo_track(
    db: Session,
    user: User,
    track_id: uuid.UUID,
    items: list[Any],
    revert: MetadataChangeSet,
    conflicts: list[dict[str, str]],
    cache: CatalogCache,
) -> None:
    track = db.get(Track, track_id)
    if track is None:
        conflicts.extend({"entity_type": "track", "entity_id": str(track_id), "field": e.field,
                          "reason": "the track no longer exists"} for e in items)  # fmt: skip
        return
    from sonara.services.vault import revisions_metadata

    # lyrics, tags, credits, version types and recording links (Phase 40) are undone where they're recorded
    items = revisions_metadata.undo_fields(db, user, track, items, revert, conflicts)
    if not items:
        return
    before = track_snapshot(db, track)
    locks_before = history.locked_fields(db, "track", track.id)
    old_album_id = track.album_id
    old_artists = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    unlocked = False
    for entry in reversed(items):
        if not _same(entry.field, before.get(entry.field), entry.new_value):
            conflicts.append({"entity_type": "track", "entity_id": str(track_id), "field": entry.field,
                              "reason": "changed again since"})  # fmt: skip
            continue
        if entry.old_value != entry.new_value:
            _restore_track_field(db, track, entry.field, entry.old_value, cache)
            db.flush()
        if entry.old_locked is not None:
            history.set_lock(db, "track", track.id, entry.field, entry.old_locked, user.id)
            unlocked = unlocked or not entry.old_locked
    _finish_track(db, user, track, revert, before, locks_before, cache, reresolve=unlocked,
                  old_album_id=old_album_id, old_artist_ids=old_artists)  # fmt: skip
    after = track_snapshot(db, track)
    changed = [name for name in TRACK_FIELDS if before[name] != after[name]]
    if changed:
        from sonara.services import hooks

        hooks.emit(
            db, "track.metadata_updated", {"track_id": str(track.id), "fields": changed, "source": "undo"}
        )


def _undo_entity(
    db: Session,
    user: User,
    entity_type: str,
    entity_id: uuid.UUID,
    items: list[Any],
    revert: MetadataChangeSet,
    conflicts: list[dict[str, str]],
    cache: CatalogCache,
) -> None:
    entity: Album | Artist | None = (
        db.get(Album, entity_id) if entity_type == "album" else db.get(Artist, entity_id)
    )
    if entity is None:
        conflicts.extend({"entity_type": entity_type, "entity_id": str(entity_id), "field": e.field,
                          "reason": "it no longer exists"} for e in items)  # fmt: skip
        return
    snapshot = album_snapshot(entity) if isinstance(entity, Album) else artist_snapshot(entity)
    locks_before = history.locked_fields(db, entity_type, entity_id)
    for entry in reversed(items):
        if not _same(entry.field, snapshot.get(entry.field), entry.new_value):
            conflicts.append({"entity_type": entity_type, "entity_id": str(entity_id), "field": entry.field,
                              "reason": "changed again since"})  # fmt: skip
            continue
        if entry.old_value != entry.new_value:
            try:
                with db.begin_nested():
                    if isinstance(entity, Album):
                        _restore_album_field(db, entity, entry.field, entry.old_value, cache)
                    else:
                        _apply_artist_change(db, entity, entry.field, entry.old_value, locks_before)
            except Conflict as exc:
                conflicts.append({"entity_type": entity_type, "entity_id": str(entity_id), "field": entry.field,
                                  "reason": exc.message})  # fmt: skip
                continue
        if entry.old_locked is not None:
            history.set_lock(db, entity_type, entity_id, entry.field, entry.old_locked, user.id)
    db.flush()
    if isinstance(entity, Album):
        _refresh_album_tracks(db, entity.id)
        after = album_snapshot(entity)
    else:
        _refresh_artist_tracks(db, entity.id)
        after = artist_snapshot(entity)
    _record_entity(db, revert, entity_type, entity_id, snapshot, after, locks_before)


# --- merges -------------------------------------------------------------------------------------------------


def _move_favorites(db: Session, entity_type: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    params = {"t": entity_type, "s": source_id, "d": target_id}
    db.execute(
        text(
            "DELETE FROM favorites s USING favorites d WHERE s.entity_type = :t AND s.entity_id = :s"
            " AND d.entity_type = :t AND d.entity_id = :d AND s.user_id = d.user_id"
        ),
        params,
    )
    db.execute(text("UPDATE favorites SET entity_id = :d WHERE entity_type = :t AND entity_id = :s"), params)
    from sonara.services import preference_changes

    preference_changes.merged(db, entity_type, source_id, target_id)  # Phase 43


def _merge_album_into(db: Session, source: Album, target: Album) -> list[uuid.UUID]:
    track_ids = list(db.scalars(select(Track.id).where(Track.album_id == source.id)))
    db.execute(update(Track).where(Track.album_id == source.id).values(album_id=target.id))
    # Recordings that appear on the source album (Phase 33) appear on the target, unless it's their own album now.
    db.execute(text(
        "INSERT INTO track_releases (track_id, album_id, disc_number, track_number, source, created_at)"
        " SELECT r.track_id, CAST(:t AS uuid), r.disc_number, r.track_number, r.source, r.created_at"
        " FROM track_releases r JOIN tracks tr ON tr.id = r.track_id"
        " WHERE r.album_id = :s AND tr.album_id IS DISTINCT FROM CAST(:t AS uuid) ON CONFLICT DO NOTHING"),
        {"s": source.id, "t": target.id})  # fmt: skip
    db.execute(update(AlbumAlias).where(AlbumAlias.album_id == source.id).values(album_id=target.id))
    db.execute(
        insert(AlbumAlias)
        .values(
            album_artist_id=source.album_artist_id,
            title_normalized=source.title_normalized,
            album_id=target.id,
        )
        .on_conflict_do_update(
            index_elements=[AlbumAlias.album_artist_id, AlbumAlias.title_normalized],
            set_={"album_id": target.id},
        )
    )
    _move_favorites(db, "album", source.id, target.id)
    for attr in ("release_year", "release_date", "original_year", "label", "artwork_id", "total_tracks",
                 "total_discs", "musicbrainz_release_group_id"):  # fmt: skip
        if getattr(target, attr) is None and getattr(source, attr) is not None:
            setattr(target, attr, getattr(source, attr))
    if target.musicbrainz_release_id is None and source.musicbrainz_release_id is not None:
        mbid = source.musicbrainz_release_id
        source.musicbrainz_release_id = None
        db.flush()
        target.musicbrainz_release_id = mbid
    from sonara.services.collections import merges as collection_merges

    collection_merges.on_album_merge(db, source.id, target.id)  # Phase 35: editions, statistics, collections
    from sonara.services.quality import merges as quality_merges

    quality_merges.on_album_merge(db, source.id, target.id)  # Phase 36: profile assignments
    from sonara.services.migrate import merges as migrate_merges

    migrate_merges.on_album_merge(db, source.id, target.id)  # Phase 38: source mappings
    from sonara.services.insights import merges as insights_merges

    insights_merges.merged(db, "album", source.id, target.id)  # Phase 43: saved filters, dashboards, reports
    from sonara.services.visualizer import merges as visualizer_merges

    visualizer_merges.merged(db, "album", source.id, target.id)  # Phase 44: rules and timelines
    history.drop_locks(db, "album", source.id)
    db.delete(source)
    db.flush()
    return track_ids


def merge_albums(
    db: Session, user: User, target: Album, source_ids: Sequence[uuid.UUID]
) -> MetadataChangeSet:
    sources = [db.get(Album, s) for s in dict.fromkeys(source_ids) if s != target.id]
    if not sources or any(s is None for s in sources):
        raise ValidationFailed({"source_ids": ["choose existing albums other than the target"]})
    from sonara.services.vault import protection

    operation = protection.guard(db, "metadata.merge", actor_id=user.id, origin=protection.current_origin(),
                                 entities=[("album", str(s.id)) for s in sources if s is not None],
                                 summary=f"Merging {len(sources)} album(s) into “{target.title}”")  # fmt: skip
    change_set = history.new_change_set(db, user, action="merge", entity_type="album", undoable=False,
                                        summary=f"Merged {len(sources)} album(s) into “{target.title}”")  # fmt: skip
    moved: list[uuid.UUID] = []
    old_artists: set[uuid.UUID] = set()
    for source in sources:
        assert source is not None
        history.record(db, change_set, "album", source.id, "merged_into", {"title": source.title},
                       {"id": str(target.id), "title": target.title})  # fmt: skip
        old_artists.add(source.album_artist_id)
        moved += _merge_album_into(db, source, target)
    for track in db.scalars(select(Track).where(Track.id.in_(moved))):
        refresh_search_text(db, track)
    prune_entities(db, album_ids=[], artist_ids=list(old_artists - {target.album_artist_id}))
    protection.finish(db, operation.id, status="completed")
    return history.finish(db, change_set)


def merge_artists(
    db: Session, user: User, target: Artist, source_ids: Sequence[uuid.UUID]
) -> MetadataChangeSet:
    sources = [db.get(Artist, s) for s in dict.fromkeys(source_ids) if s != target.id]
    if not sources or any(s is None for s in sources):
        raise ValidationFailed({"source_ids": ["choose existing artists other than the target"]})
    from sonara.services.vault import protection

    operation = protection.guard(db, "metadata.merge", actor_id=user.id, origin=protection.current_origin(),
                                 entities=[("artist", str(s.id)) for s in sources if s is not None],
                                 summary=f"Merging {len(sources)} artist(s) into “{target.name}”")  # fmt: skip
    change_set = history.new_change_set(db, user, action="merge", entity_type="artist", undoable=False,
                                        summary=f"Merged {len(sources)} artist(s) into “{target.name}”")  # fmt: skip
    affected: set[uuid.UUID] = set()
    for source in sources:
        assert source is not None
        history.record(db, change_set, "artist", source.id, "merged_into", {"name": source.name},
                       {"id": str(target.id), "name": target.name})  # fmt: skip
        params = {"s": source.id, "d": target.id}
        affected |= set(db.scalars(select(TrackArtist.track_id).where(TrackArtist.artist_id == source.id)))
        db.execute(
            text(
                "DELETE FROM track_artists s USING track_artists d WHERE s.artist_id = :s AND d.artist_id = :d"
                " AND s.track_id = d.track_id AND s.role = d.role"
            ),
            params,
        )
        db.execute(text("UPDATE track_artists SET artist_id = :d WHERE artist_id = :s"), params)
        for album in list(db.scalars(select(Album).where(Album.album_artist_id == source.id))):
            clash = db.scalar(
                select(Album).where(
                    Album.album_artist_id == target.id,
                    Album.title_normalized == album.title_normalized,
                    Album.id != album.id,
                )
            )
            if clash is not None and (album.musicbrainz_release_id is None or clash.musicbrainz_release_id is None
                                      or album.musicbrainz_release_id == clash.musicbrainz_release_id):  # fmt: skip
                affected |= set(_merge_album_into(db, album, clash))
            else:
                db.execute(
                    insert(AlbumAlias)
                    .values(
                        album_artist_id=source.id, title_normalized=album.title_normalized, album_id=album.id
                    )
                    .on_conflict_do_nothing()
                )
                album.album_artist_id = target.id
                db.flush()
        db.execute(
            text(
                "INSERT INTO album_aliases (album_artist_id, title_normalized, album_id, created_at)"
                " SELECT :d, title_normalized, album_id, now() FROM album_aliases WHERE album_artist_id = :s"
                " ON CONFLICT DO NOTHING"
            ),
            params,
        )
        db.execute(update(ArtistAlias).where(ArtistAlias.artist_id == source.id).values(artist_id=target.id))
        _add_artist_alias(db, source.name_normalized, target.id, source="merge")
        _move_favorites(db, "artist", source.id, target.id)
        if target.artwork_id is None:
            target.artwork_id = source.artwork_id
        if target.biography is None:
            target.biography, target.biography_source = source.biography, source.biography_source
        if target.musicbrainz_id is None and source.musicbrainz_id is not None:
            mbid = source.musicbrainz_id
            source.musicbrainz_id = None
            db.flush()
            target.musicbrainz_id = mbid
        from sonara.services.collections import merges as collection_merges

        collection_merges.on_artist_merge(db, source.id, target.id)  # Phase 35: collections, catalog, follows
        from sonara.services.quality import merges as quality_merges

        quality_merges.on_artist_merge(db, source.id, target.id)  # Phase 36: profile assignments
        from sonara.services.migrate import merges as migrate_merges

        migrate_merges.on_artist_merge(db, source.id, target.id)  # Phase 38: source mappings
        from sonara.services.blend import merges as blend_merges

        blend_merges.on_artist_merge(db, source.id, target.id)  # Phase 42: vetoes and tastes of Blends
        from sonara.services.insights import merges as insights_merges

        insights_merges.merged(
            db, "artist", source.id, target.id
        )  # Phase 43: saved filters, dashboards, reports
        from sonara.services.visualizer import merges as visualizer_merges

        visualizer_merges.merged(db, "artist", source.id, target.id)  # Phase 44: rules and timelines
        history.drop_locks(db, "artist", source.id)
        db.flush()
        db.delete(source)
        db.flush()
    for track in db.scalars(select(Track).where(Track.id.in_(affected))):
        db.refresh(track, ["artist_links"])
        refresh_search_text(db, track)
    protection.finish(db, operation.id, status="completed")
    return history.finish(db, change_set)
