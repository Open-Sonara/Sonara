"""Serialize playlists with the viewer's access rights, member counts and generated covers."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import Session

from sonara.models import Playlist, User
from sonara.schemas.playlists import PlaylistOut
from sonara.services import playlists as svc


def playlist_outs(db: Session, user: User, playlists: Sequence[Playlist]) -> list[PlaylistOut]:
    ids = [p.id for p in playlists]
    covers = svc.cover_artwork_ids(db, ids)
    rights = svc.access_map(db, playlists, user)
    counts = svc.member_counts(db, ids)
    return [
        PlaylistOut.from_playlist(
            p, user.id, covers.get(p.id), access=rights[p.id], member_count=counts.get(p.id, 0)
        )
        for p in playlists
        if p.id in rights
    ]


def playlist_out(db: Session, user: User, playlist: Playlist) -> PlaylistOut:
    (out,) = playlist_outs(db, user, [playlist])
    return out
