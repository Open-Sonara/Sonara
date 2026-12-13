"""Sonara Time Machine (Phase 41, BV) delete paths: tracks removed for good outside the recycle bin (orphans pruned
after their files went, a compilation's virtual tracks, an undone inbox import) leave their plays and playlist slots
with the recording's names (existing snapshots kept), and the months holding those plays are marked for a rebuild
before the change (TI13)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import ListeningEvent, Playlist, PlaylistEntry, TimeMachineDirty, Track
from sonara.services.library import catalog
from sonara.services.timemachine import history
from tests.timemachine_helpers import WEST, Play, make_track, make_user, rebuild_now, seed_events

pytestmark = pytest.mark.integration


def test_pruned_orphans_keep_their_names_in_history_and_playlists(db: Session) -> None:
    user = make_user(db, "ana", tz=WEST)
    lost = make_track(db, "Lost Song", artist="Lost Band", album="Lost Album", featured=["Guest"])
    other = make_track(db, "Other Song", artist="Other Band")
    trashed = make_track(db, "In The Bin", artist="Bin Band")
    trashed.deleted_at = datetime(2025, 6, 1, tzinfo=UTC)  # in the recycle bin: never pruned here
    db.commit()
    plays = seed_events(db, user, [
        Play(datetime(2024, 3, 5, 20, tzinfo=UTC), lost),
        Play(datetime(2024, 4, 5, 20, tzinfo=UTC), lost, title="Named at import", artist="Import Artist"),
        Play(datetime(2024, 3, 6, 20, tzinfo=UTC), other),
        Play(datetime(2024, 3, 7, 20, tzinfo=UTC), trashed),
    ])  # fmt: skip
    playlist = Playlist(owner_id=user.id, name="Mix", position="a0")
    db.add(playlist)
    db.flush()
    db.add(PlaylistEntry(playlist_id=playlist.id, track_id=lost.id, position="a0", added_by_id=user.id))
    db.add(PlaylistEntry(playlist_id=playlist.id, track_id=trashed.id, position="a1", added_by_id=user.id))
    db.commit()
    rebuild_now(db, user)
    assert history.scope(db, user, ensure=False).dirty == frozenset()
    lost_id, other_id, trashed_id = lost.id, other.id, trashed.id
    catalog.prune_orphans(db)
    db.commit()
    db.expire_all()
    assert db.get(Track, lost_id) is None and db.get(Track, other_id) is None
    assert db.get(Track, trashed_id) is not None
    first, second, third, fourth = (db.get(ListeningEvent, p) for p in plays)
    assert first is not None and second is not None and third is not None and fourth is not None
    assert first.track_id is None
    assert (first.title_snapshot, first.artist_snapshot, first.album_snapshot) == ("Lost Song", "Lost Band",
                                                                                   "Lost Album")  # fmt: skip
    # a snapshot already there stays as it was; the empty one is filled
    assert (second.title_snapshot, second.artist_snapshot, second.album_snapshot) == ("Named at import",
                                                                                      "Import Artist", "Lost Album")  # fmt: skip
    assert (third.title_snapshot, third.artist_snapshot, third.album_snapshot) == (
        "Other Song",
        "Other Band",
        None,
    )
    assert fourth.track_id == trashed_id and fourth.title_snapshot is None  # untouched
    slots = list(db.execute(select(PlaylistEntry.track_id, PlaylistEntry.title_snapshot, PlaylistEntry.artist_snapshot)
                            .where(PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)))  # fmt: skip
    assert [tuple(s) for s in slots] == [(None, "Lost Song", "Lost Band"), (trashed_id, None, None)]
    # the months holding the pruned tracks' plays were marked for a rebuild (March and April 2024, local days)
    dirty = set(db.scalars(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user.id)))
    assert {(m.year, m.month) for m in dirty} == {(2024, 3), (2024, 4)}
