"""The parts take the recording's place in playlists (Phase 35).

When a long recording is split (from a download marked "it's a whole album or mix", or "Split into tracks…" on a
track that's in playlists), the person may replace it in the playlists they can change: the parts go in, in order,
where the recording was, and the recording's own entries go. Smart playlists (their rules choose the tracks),
playlists kept in sync with a source, and other people's playlists the person can't change are never touched.

Nothing is listed twice: a part the playlist already holds isn't added again, and every entry of the recording
goes, not only the first. Whether the recording stays in the library is the import's own "original" choice.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, SonaraError
from sonara.models import Playlist, PlaylistEntry, Track, User

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SourcePlaylist:
    """A playlist that holds the recording, as the person sees it."""

    id: uuid.UUID
    name: str
    kind: str
    owned: bool
    entries: int  # how many times the recording is in it
    reason: str | None  # why its entries can't be replaced; None: they can

    @property
    def replaceable(self) -> bool:
        return self.reason is None


def source_playlists(db: Session, user: User, track_id: uuid.UUID) -> list[SourcePlaylist]:
    """Playlists holding ``track_id`` that are ``user``'s own or that they can add to, with whether its entries can
    be replaced there. Other people's playlists they can only look at aren't listed (they aren't touched either)."""
    from sonara.services import playlists as playlist_service

    holding = exists().where(PlaylistEntry.playlist_id == Playlist.id, PlaylistEntry.track_id == track_id)
    found = list(
        db.scalars(
            select(Playlist)
            .where(playlist_service.visible_clause(user), holding)
            .order_by(func.lower(Playlist.name), Playlist.id)
        )
    )
    if not found:
        return []
    rights = playlist_service.access_map(db, found, user)
    counts: dict[uuid.UUID, int] = {}
    others: set[uuid.UUID] = set()  # playlists where someone else added the recording
    for playlist_id, added_by in db.execute(
        select(PlaylistEntry.playlist_id, PlaylistEntry.added_by_id).where(
            PlaylistEntry.track_id == track_id, PlaylistEntry.playlist_id.in_([p.id for p in found])
        )
    ):
        counts[playlist_id] = counts.get(playlist_id, 0) + 1
        if added_by != user.id:
            others.add(playlist_id)
    out: list[SourcePlaylist] = []
    for playlist in found:
        access = rights.get(playlist.id)
        owned = playlist.owner_id == user.id
        if access is None or (not owned and not access.add):
            continue
        reason = None
        if playlist.kind == "smart":
            reason = "A smart playlist: its rules choose its tracks."
        elif playlist.kind == "source_managed":
            reason = "Kept in sync with its source, so it isn't changed."
        elif playlist.kind == "blend":
            reason = "Kept by a Blend, which chooses its tracks."
        elif not access.add:
            reason = "You can't add tracks to it."
        elif not access.remove_any and (not access.remove_own or playlist.id in others):
            reason = "You can only remove tracks you added to it."
        out.append(SourcePlaylist(id=playlist.id, name=playlist.name, kind=playlist.kind, owned=owned,
                                  entries=counts.get(playlist.id, 0), reason=reason))  # fmt: skip
    return out


def check(db: Session, user: User, track_id: uuid.UUID, playlist_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    """The chosen playlists, without repeats; :class:`~sonara.core.errors.ValidationFailed` for one that doesn't
    hold the recording or whose entries ``user`` can't replace."""
    from sonara.core.errors import ValidationFailed

    chosen = list(dict.fromkeys(playlist_ids))
    if not chosen:
        return []
    allowed = {p.id for p in source_playlists(db, user, track_id) if p.replaceable}
    if any(p not in allowed for p in chosen):
        raise ValidationFailed(
            {"replace_in_playlists": ["only playlists you can change that hold the recording"]}
        )
    return chosen


def replace(
    db: Session,
    user: User,
    original_id: uuid.UUID,
    part_ids: Sequence[uuid.UUID],
    playlist_ids: Sequence[uuid.UUID],
) -> list[dict[str, Any]]:
    """Put ``part_ids`` (in order) where ``original_id`` is in each playlist and take the original's entries out.
    Each playlist is checked again (rights change) and done on its own: one that can't be changed is reported and
    left as it was. Returns ``[{playlist_id, name, replaced, added, reason}]``."""
    parts = list(dict.fromkeys(t for t in part_ids if t != original_id))
    if parts:  # a part that can't play (its file is gone) isn't added; the rest still are
        playable = set(db.scalars(select(Track.id).where(Track.id.in_(parts), Track.available.is_(True))))
        parts = [t for t in parts if t in playable]
    outcome: list[dict[str, Any]] = []
    for playlist_id in dict.fromkeys(playlist_ids):
        name = db.scalar(select(Playlist.name).where(Playlist.id == playlist_id))
        try:
            with db.begin_nested():
                added = _replace_one(db, user, playlist_id, original_id, parts)
        except SonaraError as exc:
            outcome.append({"playlist_id": str(playlist_id), "name": name, "replaced": False, "added": 0,
                            "reason": exc.message})  # fmt: skip
            continue
        except Exception:  # left as it was, and the others are still done
            logger.exception(
                "replacing a recording in a playlist failed", extra={"playlist_id": str(playlist_id)}
            )
            outcome.append({"playlist_id": str(playlist_id), "name": name, "replaced": False, "added": 0,
                            "reason": "It couldn't be changed, so it keeps the whole recording."})  # fmt: skip
            continue
        if added is None:
            outcome.append({"playlist_id": str(playlist_id), "name": name, "replaced": False, "added": 0,
                            "reason": "The recording isn't in it any more."})  # fmt: skip
        else:
            outcome.append({"playlist_id": str(playlist_id), "name": name, "replaced": True, "added": added,
                            "reason": None})  # fmt: skip
    return outcome


def _replace_one(
    db: Session, user: User, playlist_id: uuid.UUID, original_id: uuid.UUID, parts: list[uuid.UUID]
) -> int | None:
    """Replace the original in one playlist (locked while it changes). None: the original isn't in it."""
    from sonara.services import playlists as playlist_service

    # Locks the playlist; refuses smart and source-managed playlists and people who can't add to it.
    playlist, rights = playlist_service.get_for_entries(db, playlist_id, user, "add")
    entries = list(
        db.scalars(
            select(PlaylistEntry)
            .where(PlaylistEntry.playlist_id == playlist.id, PlaylistEntry.track_id == original_id)
            .order_by(PlaylistEntry.position)
        )
    )
    if not entries:
        return None
    if not rights.remove_any and (not rights.remove_own or any(e.added_by_id != user.id for e in entries)):
        raise Forbidden("You can only remove tracks you added to this playlist.")
    present = set(db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == playlist.id)))
    adding = [t for t in parts if t not in present]
    if adding:
        playlist_service.add_tracks(db, playlist, user, track_ids=adding, before_entry_id=entries[0].id)
    playlist_service.remove_entries(db, playlist, [e.id for e in entries], actor=user, rights=rights)
    return len(adding)
