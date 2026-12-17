"""Sonara Blend (Phase 42): playlists a Blend keeps for someone (kind ``blend``, decisions §7.8) and playing from a Blend
(context ``blend``): what their owner can and can't do with them, in the API and in Subsonic apps."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden
from sonara.models import ListeningEvent, Playlist, PlaylistEntry, VaultRecycleBin
from sonara.services import playlists, workspace
from sonara.services.blend import service
from sonara.services.compilations import placement
from sonara.services.vault import recycle
from tests import blend_helpers as h
from tests.helpers import complete_setup, login


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def kept(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    track, other = h.song(db, "One", file=True), h.song(db, "Two", file=True)
    playlist = h.keep(db, blend, ana, [track])
    return {"ana": ana, "ben": ben, "blend": blend, "track": track, "other": other, "playlist": playlist,
            "a": login(TestClient(app), "ana", h.PASSWORD)}  # fmt: skip


def test_its_owner_names_and_files_it_but_the_blend_fills_it(kept: dict[str, Any], db: Session) -> None:
    api, url = kept["a"], f"/api/v1/playlists/{kept['playlist'].id}"
    shown = api.get(url).json()
    assert shown["kind"] == "blend" and shown["access"]["can_edit"] and shown["is_owner"]
    assert not any(shown["access"][right] for right in ("can_share", "can_add", "can_remove", "can_reorder"))
    (shelf,) = [
        i for i in api.get("/api/v1/me/library").json()["items"] if i["id"] == str(kept["playlist"].id)
    ]
    assert "share" not in shelf["actions"] and {"play", "rename", "delete"} <= set(shelf["actions"])
    folder = api.post("/api/v1/playlist-folders", json={"name": "F"}).json()["id"]
    assert api.patch(url, json={"name": "Ours", "folder_id": folder}).status_code == 200
    entry = db.scalar(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == kept["playlist"].id))
    for response in (
        api.post(f"{url}/tracks", json={"track_ids": [str(kept["other"].id)]}),
        api.delete(f"{url}/entries/{entry}"),
    ):
        assert response.status_code == 403 and response.json()["error"]["message"] == playlists.KEPT_BY_BLEND
    # nobody else gets to see what the people of a Blend like
    for response in (
        api.patch(url, json={"visibility": "authenticated"}),
        api.put(f"{url}/members/{kept['ben'].id}", json={"role": "viewer"}),
    ):
        assert response.status_code == 403, response.text
        assert "kept by a Blend" in response.json()["error"]["message"]
    db.expire_all()
    assert kept["playlist"].visibility == "private" and kept["playlist"].entry_count == 1
    copy = api.post(f"{url}/duplicate", json={}).json()
    assert copy["kind"] == "custom"  # a copy is theirs
    # merging it somewhere and deleting it on the way would turn the Blend's switch off without saying so
    merge = f"/api/v1/playlists/{copy['id']}/merge"
    body = {"playlist_ids": [str(kept["playlist"].id)], "delete_sources": True}
    assert api.post(merge, json=body).status_code == 422
    assert api.post(merge, json={**body, "delete_sources": False}).status_code == 200


def test_other_ways_to_change_it(kept: dict[str, Any], db: Session) -> None:
    ana, playlist = kept["ana"], kept["playlist"]
    with pytest.raises(Forbidden, match="kept by a Blend"):
        playlists.ensure_manual(playlist)
    with pytest.raises(Forbidden, match="kept by a Blend"):
        playlists.merge(db, playlist, ana, [])
    (found,) = placement.source_playlists(db, ana, kept["track"].id)
    assert found.reason == "Kept by a Blend, which chooses its tracks." and not found.replaceable
    (item,) = [i for i in workspace.library(db, ana) if i.kind == "playlist"]
    assert item.id == playlist.id


def test_deleting_it_turns_the_switch_off_and_restoring_gives_an_ordinary_one(
    kept: dict[str, Any], db: Session
) -> None:
    playlist_id = kept["playlist"].id
    assert kept["a"].delete(f"/api/v1/playlists/{playlist_id}").status_code == 204
    me = h.member(db, kept["blend"], kept["ana"])
    assert (me.keep_playlist, me.playlist_id) == (False, None)
    bin_id = db.scalar(select(VaultRecycleBin.id).where(VaultRecycleBin.entity_type == "playlist"))
    assert bin_id is not None
    recycle.restore(db, bin_id, actor=kept["ana"])
    db.commit()
    db.expire_all()
    back = db.get(Playlist, playlist_id)
    assert back is not None and (back.kind, back.entry_count) == ("custom", 1)
    assert h.member(db, kept["blend"], kept["ana"]).playlist_id is None


@pytest.mark.parametrize("ending", ["leaves", "deleted"])
def test_it_stays_when_the_blend_goes(kept: dict[str, Any], db: Session, ending: str) -> None:
    """Whatever ends the membership: their copy stays as an ordinary playlist (``kept.release`` can remove it first)."""
    playlist = kept["playlist"]
    if ending == "leaves":
        h.leave(db, kept["blend"], kept["ana"])
    else:
        service.delete(db, kept["blend"])
        db.commit()
    db.expire_all()
    assert (playlist.kind, playlist.entry_count, playlist.visibility) == ("custom", 1, "private")


def test_subsonic_apps_hear_why(kept: dict[str, Any], db: Session) -> None:
    from sonara.core.errors import SonaraError
    from sonara.services.subsonic.errors import from_sonara

    with pytest.raises(SonaraError) as refused:
        playlists.get_for_entries(db, kept["playlist"].id, kept["ana"], "add")
    assert from_sonara(refused.value).message == playlists.KEPT_BY_BLEND


def test_playing_from_a_blend(kept: dict[str, Any], db: Session) -> None:
    api, track, blend = kept["a"], kept["track"], kept["blend"]
    context = {"type": "blend", "id": str(blend.id)}
    queue = api.put("/api/v1/playback/queue", json={"track_ids": [str(track.id)], "context": context})
    assert queue.status_code == 200, queue.text
    assert api.get("/api/v1/playback/queue").json()["context"] == context
    bad = api.put(
        "/api/v1/playback/queue", json={"track_ids": [str(track.id)], "context": {"type": "blender"}}
    )
    assert bad.status_code == 422
    h.plays(db, kept["ana"], track, blend=blend)
    event = db.scalar(select(ListeningEvent))
    assert event is not None and (event.context_type, event.context_id) == ("blend", blend.id)
