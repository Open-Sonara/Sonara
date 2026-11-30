"""The listener's equalizer (Phase 32): saved presets and songs' own EQs.

Everything here belongs to one person and is only ever read or changed by them. A song's EQ either replaces the
default EQ while that song plays (``replace``) or is added after it (``layer``); the player applies it per deck,
so a crossfade keeps each song's own sound. Bands are validated by ``schemas.sound`` and stored as JSON.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.models import EqPreset, Track, TrackEq, User
from sonara.schemas.sound import NAME_MAX, EqBand
from sonara.services.library import browse

MAX_PRESETS = 100
MAX_LOOKUP = 50


def _bands(bands: Sequence[EqBand]) -> list[dict[str, Any]]:
    return [band.model_dump() for band in bands]


# --- presets ---------------------------------------------------------------------------------------------------


def presets(db: Session, user: User) -> list[EqPreset]:
    return list(db.scalars(select(EqPreset).where(EqPreset.user_id == user.id)
                           .order_by(func.lower(EqPreset.name), EqPreset.id)))  # fmt: skip


def _own_preset(db: Session, user: User, preset_id: uuid.UUID) -> EqPreset:
    preset = db.get(EqPreset, preset_id)
    if preset is None or preset.user_id != user.id:
        raise NotFound("Preset not found.")
    return preset


def _name_free(db: Session, user: User, name: str, exclude: uuid.UUID | None = None) -> str:
    value = " ".join(name.split())
    if not value or len(value) > NAME_MAX:
        raise ValidationFailed({"name": [f"must be 1-{NAME_MAX} characters"]})
    query = select(EqPreset.id).where(EqPreset.user_id == user.id, func.lower(EqPreset.name) == value.lower())
    if exclude is not None:
        query = query.where(EqPreset.id != exclude)
    if db.scalar(query) is not None:
        raise ValidationFailed({"name": ["you already have a preset with this name"]})
    return value


def create_preset(
    db: Session, user: User, *, name: str, bands: Sequence[EqBand], preamp_db: float
) -> EqPreset:
    count = db.scalar(select(func.count()).select_from(EqPreset).where(EqPreset.user_id == user.id)) or 0
    if count >= MAX_PRESETS:
        raise Conflict(f"You can keep at most {MAX_PRESETS} equalizer presets.")
    preset = EqPreset(
        user_id=user.id, name=_name_free(db, user, name), bands=_bands(bands), preamp_db=preamp_db
    )
    db.add(preset)
    db.flush()
    db.refresh(preset)
    return preset


def update_preset(db: Session, user: User, preset_id: uuid.UUID, *, name: str | None,
                  bands: Sequence[EqBand] | None, preamp_db: float | None) -> EqPreset:  # fmt: skip
    """Rename a preset, or save new bands and preamp into it."""
    preset = _own_preset(db, user, preset_id)
    if name is not None:
        preset.name = _name_free(db, user, name, exclude=preset.id)
    if bands is not None:
        preset.bands = _bands(bands)
    if preamp_db is not None:
        preset.preamp_db = preamp_db
    db.flush()
    db.refresh(preset)
    return preset


def delete_preset(db: Session, user: User, preset_id: uuid.UUID) -> None:
    db.delete(_own_preset(db, user, preset_id))
    db.flush()


# --- songs' own EQ ---------------------------------------------------------------------------------------------


def lookup(db: Session, user: User, track_ids: Sequence[uuid.UUID]) -> list[TrackEq]:
    """The listener's EQs for these songs (songs without one are left out)."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return []
    if len(ids) > MAX_LOOKUP:
        raise ValidationFailed({"ids": [f"at most {MAX_LOOKUP} tracks at a time"]})
    # Joined with tracks so a song the listener can no longer see (content restrictions) doesn't come back.
    return list(db.scalars(select(TrackEq).join(Track, Track.id == TrackEq.track_id)
                           .where(TrackEq.user_id == user.id, in_values(TrackEq.track_id, ids))))  # fmt: skip


def listing(
    db: Session, user: User, *, limit: int, cursor: str | None
) -> tuple[list[tuple[TrackEq, Track]], str | None]:
    """Songs with their own EQ, most recently changed first."""
    stmt = (
        select(TrackEq, Track)
        .join(Track, Track.id == TrackEq.track_id)
        .where(TrackEq.user_id == user.id)
        .options(selectinload(Track.artist_links))
        .order_by(TrackEq.updated_at.desc(), TrackEq.track_id.desc())
    )
    if cursor:
        stamp, last_id = decode_cursor(cursor, 2)
        try:
            when, after = datetime.fromisoformat(str(stamp)), uuid.UUID(str(last_id))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid cursor"]}) from exc
        stmt = stmt.where(or_(TrackEq.updated_at < when,
                              and_(TrackEq.updated_at == when, TrackEq.track_id < after)))  # fmt: skip
    rows = [(r[0], r[1]) for r in db.execute(stmt.limit(limit + 1)).unique().all()]
    next_cursor = None
    if len(rows) > limit:
        eq, _ = rows[limit - 1]
        next_cursor = encode_cursor([eq.updated_at.isoformat(), str(eq.track_id)])
    return rows[:limit], next_cursor


def count(db: Session, user: User) -> int:
    return int(db.scalar(select(func.count()).select_from(TrackEq).where(TrackEq.user_id == user.id)) or 0)


def put_track_eq(db: Session, user: User, track_id: uuid.UUID, *, mode: str, bands: Sequence[EqBand],
                 preamp_db: float) -> TrackEq:  # fmt: skip
    """Give a song its own EQ, or change it."""
    browse.get_track(db, track_id)  # 404 for a song that doesn't exist or that the listener can't see
    values = {"mode": mode, "bands": _bands(bands), "preamp_db": preamp_db}
    upsert = insert(TrackEq).values(user_id=user.id, track_id=track_id, **values)
    db.execute(upsert.on_conflict_do_update(index_elements=[TrackEq.user_id, TrackEq.track_id],
                                            set_={**values, "updated_at": func.now()}))  # fmt: skip
    row = db.get(TrackEq, (user.id, track_id), populate_existing=True)
    assert row is not None
    return row


def delete_track_eq(db: Session, user: User, track_id: uuid.UUID) -> None:
    """Back to the default EQ for this song (nothing to do when it has none)."""
    db.execute(delete(TrackEq).where(TrackEq.user_id == user.id, TrackEq.track_id == track_id))


# --- the default EQ in the preferences -------------------------------------------------------------------------


def keep_default_eq(stored: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    """Keep ``playback.eq`` when a player that doesn't know it (it sends only the 10 graphic gains) saves.

    Players from before Phase 32 drop keys they don't know, so their save would lose a parametric EQ. When their
    graphic gains are the ones stored, the EQ didn't change there and the stored one stays; when they differ, the
    person changed the graphic EQ on that player and the new gains win (newer players read them as bands).
    """
    old = (stored or {}).get("playback")
    new = incoming.get("playback")
    if not isinstance(old, dict) or not isinstance(new, dict) or "eq" in new or "eq" not in old:
        return incoming
    if new.get("eq_gains") != old.get("eq_gains"):
        return incoming
    return {
        **incoming,
        "playback": {**new, "eq": old["eq"], "eq_preset": old.get("eq_preset", new.get("eq_preset"))},
    }
