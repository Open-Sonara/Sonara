"""The ways out of a Blend and the playlists it kept for people (Phase 42, decisions §7.8): leaving, being removed, an
account that is deleted or turned off. Only real code: playlists come from the generation job, copies from ``kept``,
the ways out from the routes and ``accounts``."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import BlendMember, BlendSnapshot, BlendTasteProfile, Playlist, PlaylistEntry, User
from sonara.services import accounts
from sonara.services.blend import kept
from tests import blend_helpers as h
from tests.blend_generation_helpers import Scene, fan
from tests.blend_generation_helpers import generate as run
from tests.helpers import complete_setup, login

pytestmark = pytest.mark.integration

Dispatched = list[tuple[str, dict[str, Any]]]
BLENDS = "/api/v1/blends"


def library(db: Session, name: str, *, artists: int = 4, each: int = 5) -> Scene:
    """A genre with artists and tracks that have a file, so a kept copy can hold them."""
    genre = h.genre(db, f"{name} music")
    people = [h.make_artist(db, f"{name} {n}") for n in range(artists)]
    tracks = {
        a.id: [h.song(db, f"{a.name} song {i}", artist=a, genres=[genre], file=True) for i in range(each)]
        for a in people
    }
    return Scene(genre, people, tracks)


@pytest.fixture
def trio(client: TestClient, app: Any, db: Session, dispatched: Dispatched) -> dict[str, Any]:
    """Ana's Blend with Ben and Cleo, a first playlist, and copies Ben and Cleo keep."""
    complete_setup(client)
    root = h.make_user(db, "root", role="admin")
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    rock, folk = library(db, "rock"), library(db, "folk")
    h.store_profile(db, ana, fan(rock))
    h.store_profile(db, ben, fan(folk))
    h.store_profile(db, cleo, fan(rock, knows=2))
    blend = h.make_blend(db, ana, ben, cleo, settings={"rules": {"length": {"unit": "tracks", "value": 12}}})
    assert run(db, blend, dispatched).status == "completed"
    for user in (ben, cleo):
        assert kept.keep(db, blend, h.member(db, blend, user), user) is not None
    db.commit()
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in ("ana", "ben", "cleo")}
    return {"root": root, "ana": ana, "ben": ben, "cleo": cleo, "rock": rock, "folk": folk, "blend": blend,
            "api": apis}  # fmt: skip


def copy_of(db: Session, blend: Any, user: User) -> Playlist:
    playlist_id = h.member(db, blend, user).playlist_id
    assert playlist_id is not None
    return db.get_one(Playlist, playlist_id)


def tracks_of(db: Session, playlist_id: Any) -> list[Any]:
    db.expire_all()
    return list(
        db.scalars(
            select(PlaylistEntry.track_id)
            .where(PlaylistEntry.playlist_id == playlist_id)
            .order_by(PlaylistEntry.position)
        )
    )


def ended(db: Session, member_id: Any) -> BlendMember:
    db.expire_all()
    row = db.get_one(BlendMember, member_id)
    assert row.status in ("left", "removed") and row.user_id is None
    assert (row.playlist_id, row.keep_playlist, row.taste_mark) == (None, False, None)
    return row


def generated_for(db: Session, blend: Any) -> set[str]:
    """The members whose taste the current playlist was made of."""
    db.expire_all()
    shot = db.get_one(BlendSnapshot, db.get_one(type(blend), blend.id).current_snapshot_id)
    return {str(p["member_id"]) for p in shot.participants or [] if p.get("share")}


@pytest.mark.parametrize("keep", [True, False])
def test_leaving_keeps_an_ordinary_playlist_or_none(
    trio: dict[str, Any], db: Session, dispatched: Dispatched, keep: bool
) -> None:
    blend, ben = trio["blend"], trio["ben"]
    member_id, playlist = h.member(db, blend, ben).id, copy_of(db, blend, ben)
    playlist_id, held = playlist.id, tracks_of(db, playlist.id)
    assert held and h.member(db, blend, ben).taste_mark is not None
    response = trio["api"]["ben"].post(f"{BLENDS}/{blend.id}/leave", json={"keep_playlist": keep})
    assert response.status_code == 204, response.text
    ended(db, member_id)
    left = db.get(Playlist, playlist_id)
    if keep:
        assert left is not None and (left.kind, left.owner_id, left.visibility) == (
            "custom",
            ben.id,
            "private",
        )
        assert tracks_of(db, playlist_id) == held
    else:
        assert left is None  # (in the recycle bin, as any playlist he deletes)
    assert run(db, blend, dispatched).status == "completed"
    assert str(member_id) not in generated_for(db, blend)
    if keep:
        assert tracks_of(db, playlist_id) == held  # it doesn't follow the Blend anymore
    assert db.scalar(select(BlendTasteProfile.id).where(BlendTasteProfile.user_id == ben.id)) is None


def test_someone_removed_keeps_their_copy(trio: dict[str, Any], db: Session, dispatched: Dispatched) -> None:
    blend, ben = trio["blend"], trio["ben"]
    member_id, playlist_id = h.member(db, blend, ben).id, copy_of(db, blend, ben).id
    held = tracks_of(db, playlist_id)
    response = trio["api"]["ana"].delete(f"{BLENDS}/{blend.id}/members/{member_id}")
    assert response.status_code == 204, response.text
    assert ended(db, member_id).status == "removed"
    left = db.get_one(Playlist, playlist_id)
    assert (left.kind, left.owner_id) == ("custom", ben.id) and tracks_of(db, playlist_id) == held
    assert trio["api"]["ben"].get(f"{BLENDS}/{blend.id}").status_code == 404
    assert trio["api"]["ben"].get(f"/api/v1/playlists/{playlist_id}").status_code == 200  # still his


def test_a_deleted_account(trio: dict[str, Any], db: Session, dispatched: Dispatched) -> None:
    blend, cleo = trio["blend"], trio["cleo"]
    member_id, playlist_id = h.member(db, blend, cleo).id, copy_of(db, blend, cleo).id
    accounts.delete_user(db, db.get_one(User, cleo.id), actor=trio["root"])
    db.commit()
    ended(db, member_id)
    assert db.get(Playlist, playlist_id) is None  # (it went with the account)
    assert run(db, blend, dispatched).status == "completed"
    assert str(member_id) not in generated_for(db, blend)


def test_a_turned_off_account_waits(trio: dict[str, Any], db: Session, dispatched: Dispatched) -> None:
    """While an account is off the person isn't part of the playlist and their copy stands still; back on, both follow
    again. Nothing of theirs is deleted meanwhile."""
    blend, ben, root = trio["blend"], trio["ben"], trio["root"]
    member = h.member(db, blend, ben)
    member_id, playlist_id = member.id, member.playlist_id
    before = tracks_of(db, playlist_id)
    assert str(member_id) in generated_for(db, blend)
    accounts.update_user(db, db.get_one(User, ben.id), actor=root, is_active=False)
    db.commit()
    db.expire_all()
    assert "leave" in (db.get_one(type(blend), blend.id).dirty_reasons or [])
    assert run(db, blend, dispatched).status == "completed"
    assert str(member_id) not in generated_for(db, blend)
    assert tracks_of(db, playlist_id) == before  # not written while he can't play it
    row = db.get_one(BlendMember, member_id)
    assert (row.status, row.user_id, row.keep_playlist, row.playlist_id) == (
        "active",
        ben.id,
        True,
        playlist_id,
    )
    accounts.update_user(db, db.get_one(User, ben.id), actor=root, is_active=True)
    db.commit()
    assert run(db, blend, dispatched).status == "completed"
    assert str(member_id) in generated_for(db, blend)
    folk = {t.id for t in trio["folk"].all}
    assert set(tracks_of(db, playlist_id)) & folk  # his part is back, in his copy too
