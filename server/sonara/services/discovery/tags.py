"""Custom tags: labels people put on tracks, shared across the library and usable in smart playlists."""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Tag, Track, TrackTag, User
from sonara.services.vault import revisions_metadata

_TOKENS = re.compile(r"[^\W_]+")
MAX_TAGS_PER_TRACK = 30


def slugify(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    return "-".join(_TOKENS.findall(text))[:80]


def _clean(name: str) -> tuple[str, str]:
    name = " ".join(name.split())
    slug = slugify(name)
    if not name or len(name) > 60 or not slug:
        raise ValidationFailed({"name": ["1-60 characters including letters or digits"]})
    return name, slug


def get_tag(db: Session, tag_id: uuid.UUID) -> Tag:
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise NotFound("Tag not found.")
    return tag


def list_tags(db: Session) -> list[tuple[Tag, int]]:
    counts = dict(
        db.execute(
            select(TrackTag.tag_id, func.count())
            .join(Track, Track.id == TrackTag.track_id)
            .where(Track.available.is_(True))
            .group_by(TrackTag.tag_id)
        ).all()
    )
    return [(t, int(counts.get(t.id, 0))) for t in db.scalars(select(Tag).order_by(Tag.name))]


def create_tag(db: Session, user: User | None, name: str) -> Tag:
    name, slug = _clean(name)
    if db.scalar(select(Tag.id).where(Tag.slug == slug)) is not None:
        raise Conflict(f"A tag called '{name}' already exists.")
    tag = Tag(name=name, slug=slug, created_by_id=user.id if user else None)
    db.add(tag)
    db.flush()
    return tag


def rename_tag(db: Session, tag: Tag, name: str) -> Tag:
    name, slug = _clean(name)
    if db.scalar(select(Tag.id).where(Tag.slug == slug, Tag.id != tag.id)) is not None:
        raise Conflict(f"A tag called '{name}' already exists.")
    tag.name, tag.slug = name, slug
    db.flush()
    return tag


def delete_tag(db: Session, tag: Tag, *, actor: User | None = None) -> None:
    """Delete a tag. Phase 40: it goes to the recycle bin first (with the recordings it was on)."""
    from sonara.services.vault import recycle

    recycle.bin_delete(db, "tag", tag, actor_id=actor.id if actor else None)
    db.delete(tag)
    db.flush()


def require_tags(db: Session, ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    unique = list(dict.fromkeys(ids))
    found = set(db.scalars(select(Tag.id).where(Tag.id.in_(unique)))) if unique else set()
    missing = [str(i) for i in unique if i not in found]
    if missing:
        raise ValidationFailed({"tag_ids": [f"unknown tag {missing[0]}"]})
    return unique


def tags_for(db: Session, track_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[Tag]]:
    out: dict[uuid.UUID, list[Tag]] = defaultdict(list)
    if track_ids:
        for track_id, tag in db.execute(
            select(TrackTag.track_id, Tag)
            .join(Tag, Tag.id == TrackTag.tag_id)
            .where(in_values(TrackTag.track_id, track_ids))
            .order_by(Tag.name)
        ).all():
            out[track_id].append(tag)
    return out


@revisions_metadata.recorded(
    ("tags",), action="tags", summary="Tags changed", tracks=lambda a: [a["track_id"]]
)
def set_track_tags(db: Session, user: User, track_id: uuid.UUID, tag_ids: Sequence[uuid.UUID]) -> list[Tag]:
    ids = require_tags(db, tag_ids)
    if len(ids) > MAX_TAGS_PER_TRACK:
        raise ValidationFailed({"tag_ids": [f"at most {MAX_TAGS_PER_TRACK} tags per track"]})
    db.execute(delete(TrackTag).where(TrackTag.track_id == track_id, TrackTag.tag_id.notin_(ids)))
    if ids:
        db.execute(insert(TrackTag).values([{"track_id": track_id, "tag_id": t, "created_by_id": user.id}
                                            for t in ids]).on_conflict_do_nothing())  # fmt: skip
    db.flush()
    return tags_for(db, [track_id]).get(track_id, [])


@revisions_metadata.recorded(("tags",), action="tags", summary="Tags changed on several tracks",
                             tracks=lambda a: list(a["track_ids"])[:1000])  # fmt: skip
def bulk(db: Session, user: User | None, track_ids: Sequence[uuid.UUID], *, add: Sequence[uuid.UUID],
         remove: Sequence[uuid.UUID]) -> int:  # fmt: skip
    ids = list(dict.fromkeys(track_ids))
    if not ids or len(ids) > 1000:
        raise ValidationFailed({"track_ids": ["choose 1-1000 tracks"]})
    if len(set(db.scalars(select(Track.id).where(in_values(Track.id, ids))))) != len(ids):
        raise ValidationFailed({"track_ids": ["some tracks do not exist"]})
    add_ids, remove_ids = require_tags(db, add), require_tags(db, remove)
    if remove_ids:
        db.execute(delete(TrackTag).where(in_values(TrackTag.track_id, ids), TrackTag.tag_id.in_(remove_ids)))
    if add_ids:
        creator = user.id if user else None  # None: an automation (Sonara Flow system workflow)
        rows = [{"track_id": t, "tag_id": g, "created_by_id": creator} for t in ids for g in add_ids]
        for start in range(0, len(rows), 1000):
            db.execute(insert(TrackTag).values(rows[start : start + 1000]).on_conflict_do_nothing())
    db.flush()
    return len(ids)
