"""Phase 40 (Sonara Vault), the recycle bin at every delete site: deleting a playlist (the website, a Subsonic app,
a merge, a subscription), a playlist folder, a collection, a collection or quality profile, a Flow workflow, a tag, a
genre, a followed artist or a subscription puts a snapshot in the bin first; restoring it brings the rows back with
the same ids (or, where something took its place, a copy, or a clear refusal)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    FlowTrigger,
    FlowWorkflow,
    FollowedArtist,
    GenreAlias,
    Playlist,
    PlaylistEntry,
    SourceSubscription,
    TrackTag,
    User,
    VaultRecycleBin,
)
from sonara.services.vault import recycle
from tests.integration import recycle_helpers
from tests.integration.fakes import PLAYLIST, V1, V2, FakeProvider
from tests.integration.flow_helpers import graph, node
from tests.integration.recycle_helpers import API, BIN, Lib, as_user, entry, person
from tests.integration.subsonic_helpers import Subsonic, make_account

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal")]
journal = recycle_helpers.journal
lib = recycle_helpers.lib


def _entries(db: Session, entity_type: str) -> list[VaultRecycleBin]:
    db.expire_all()
    return list(db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.entity_type == entity_type)
                           .order_by(VaultRecycleBin.created_at)))  # fmt: skip


def _restore(api: Any, entry_id: Any, **body: Any) -> dict[str, Any]:
    r = api.post(f"{BIN}/{entry_id}/restore", json=body or None)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


def _slots(api: Any, playlist_id: str) -> list[str]:
    return [e["track"]["title"] for e in api.get(f"{API}/playlists/{playlist_id}/entries").json()["items"]]


# --- playlists ----------------------------------------------------------------------------------------------------


def test_playlists_and_folders_from_every_delete_site(client: TestClient, lib: Lib, db: Session) -> None:
    admin = lib.admin
    folder = admin.post(f"{API}/playlist-folders", json={"name": "Trips"}).json()
    road = admin.post(f"{API}/playlists", json={"name": "Road", "folder_id": folder["id"],
                                                "track_ids": [lib.tracks["One"], lib.tracks["Two"]]}).json()  # fmt: skip
    # the website: the playlist goes to its owner's bin and comes back with the same id, slots and folder
    assert admin.delete(f"{API}/playlists/{road['id']}").status_code == 204
    assert admin.get(f"{API}/playlists/{road['id']}").status_code == 404
    [item] = _entries(db, "playlist")
    assert item.entity_id == road["id"] and item.label == "Road" and item.relationships["personal"]
    assert item.relationships["entries"] == 2 and item.relationships["rows"]["playlist_entries"] == 2
    detail = entry(admin, str(item.id))
    assert detail["has_snapshot"] and detail["copy_possible"] and detail["owner"] == "Admin"
    out = _restore(admin, item.id)
    assert out["restored_as"] == road["id"]
    back = admin.get(f"{API}/playlists/{road['id']}").json()
    assert back["folder_id"] == folder["id"] and _slots(admin, road["id"]) == ["One", "Two"]
    assert not entry(admin, str(item.id))["has_snapshot"]  # the snapshot is dropped once it's back

    # restored as a copy: new ids, a name telling it apart
    assert admin.delete(f"{API}/playlists/{road['id']}").status_code == 204
    second = _entries(db, "playlist")[-1]
    copy = _restore(admin, second.id, mode="copy")
    assert copy["restored_as"] != road["id"]
    made = admin.get(f"{API}/playlists/{copy['restored_as']}").json()
    assert made["name"] == "Road (restored)" and _slots(admin, copy["restored_as"]) == ["One", "Two"]

    # a merge that deletes its sources
    a = admin.post(f"{API}/playlists", json={"name": "A", "track_ids": [lib.tracks["Solo"]]}).json()
    b = admin.post(f"{API}/playlists", json={"name": "B", "track_ids": [lib.tracks["Old"]]}).json()
    r = admin.post(
        f"{API}/playlists/{a['id']}/merge", json={"playlist_ids": [b["id"]], "delete_sources": True}
    )
    assert r.status_code == 200, r.text
    assert [e.entity_id for e in _entries(db, "playlist")][-1] == b["id"]

    # a folder: its playlists move to the top level, and back into it on restore
    assert admin.delete(f"{API}/playlist-folders/{folder['id']}").status_code == 204
    assert admin.get(f"{API}/playlists/{copy['restored_as']}").json()["folder_id"] is None
    [folder_entry] = _entries(db, "playlist_folder")
    assert folder_entry.relationships["playlists"] == 1
    _restore(admin, folder_entry.id)
    db.expire_all()
    assert admin.get(f"{API}/playlists/{copy['restored_as']}").json()["folder_id"] == folder["id"]

    # the service contract: recycle.trash for a personal type goes through the owner's delete
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    entries = recycle.trash(db, entity_type="playlist", entity_ids=[a["id"]], actor=user, reason="tidy")
    db.commit()
    assert [(e.entity_id, e.reason) for e in entries] == [(a["id"], "tidy")]
    assert db.get(Playlist, uuid.UUID(a["id"])) is None


def test_subsonic_delete_playlist_goes_to_the_bin(client: TestClient, lib: Lib, db: Session) -> None:
    account = make_account(db)
    app = Subsonic(client, account)
    created = app.ok("createPlaylist", {"name": "From the app", "songId": [lib.tracks["One"]]})["playlist"]
    app.ok("deletePlaylist", {"id": created["id"]})
    [item] = _entries(db, "playlist")
    assert item.entity_id == created["id"] and item.owner_id == account.user_id
    assert item.deleted_by_id == account.user_id
    db.expire_all()
    assert db.get(Playlist, uuid.UUID(created["id"])) is None
    recycle.restore(db, item.id, actor=db.get(User, account.user_id))  # type: ignore[arg-type]
    db.commit()
    assert app.ok("getPlaylist", {"id": created["id"]})["playlist"]["entry"][0]["title"] == "One"


# --- tags and genres (library-wide) --------------------------------------------------------------------------------


def test_tags_and_genres_and_what_took_their_place(app: Any, lib: Lib, db: Session) -> None:
    admin = lib.admin
    person(admin, "keeper", "library_manager")
    keeper = as_user(app, "keeper")
    road = admin.post(f"{API}/tags", json={"name": "Road Trip"}).json()
    assert (
        admin.put(f"{API}/tracks/{lib.tracks['One']}/tags", json={"tag_ids": [road["id"]]}).status_code == 200
    )
    assert admin.delete(f"{API}/tags/{road['id']}").status_code == 204
    [tag_entry] = _entries(db, "tag")
    assert tag_entry.owner_id is None and not tag_entry.relationships["personal"]
    assert tag_entry.relationships["rows"]["track_tags"] == 1
    # library-wide things are restored by whoever restores library items
    assert {e["id"] for e in keeper.get(BIN).json()["items"]} == {str(tag_entry.id)}
    _restore(keeper, tag_entry.id)
    db.expire_all()
    assert (
        db.scalar(select(func.count()).select_from(TrackTag).where(TrackTag.tag_id == uuid.UUID(road["id"])))
        == 1
    )

    # a new tag with the same name took its place: the restore says so instead of overwriting it
    assert admin.delete(f"{API}/tags/{road['id']}").status_code == 204
    again = _entries(db, "tag")[-1]
    assert admin.post(f"{API}/tags", json={"name": "Road Trip"}).status_code in (200, 201)
    r = admin.post(f"{BIN}/{again.id}/restore")
    assert r.status_code == 409, r.text
    details = r.json()["error"]["details"]
    assert details["reason"] == "conflict" and details["copy_possible"] is False
    assert entry(admin, str(again.id))["state"] == "trashed"  # nothing changed

    # a genre comes back with its spellings (the ones its deletion set aside as ignored go first)
    genre = admin.post(f"{API}/genres", json={"name": "Vaporwave"}).json()
    assert admin.post(f"{API}/genres/{genre['id']}/aliases", json={"alias": "dream wave"}).status_code in (
        200,
        201,
    )
    r = admin.delete(f"{API}/genres/{genre['id']}")
    assert r.status_code == 200, r.text
    [genre_entry] = _entries(db, "genre")
    assert genre_entry.label == "Vaporwave" and genre_entry.relationships["rows"]["genre_aliases"] == 1
    # files tagged with its spellings put them on the ignored list when it went (genres.delete_genre)
    from sonara.services.metadata.genres import genre_key

    ignored = [genre_key("Vaporwave"), genre_key("dream wave")]
    for key in ignored:
        db.add(GenreAlias(alias=key, genre_id=None, source="user"))
    db.commit()
    _restore(admin, genre_entry.id)
    names = {g["name"] for g in admin.get(f"{API}/genres").json()["items"]}
    assert "Vaporwave" in names
    db.expire_all()
    aliases = list(db.scalars(select(GenreAlias).where(GenreAlias.genre_id == uuid.UUID(genre["id"]))))
    assert aliases, "the genre's aliases came back with it"
    assert db.scalar(select(func.count()).select_from(GenreAlias).where(GenreAlias.genre_id.is_(None),
                                                                        GenreAlias.alias.in_(ignored))) == 0  # fmt: skip


# --- collections, profiles, workflows -----------------------------------------------------------------------------


def test_collections_profiles_and_workflows(lib: Lib, db: Session) -> None:
    admin = lib.admin
    picks = admin.post(f"{API}/collections", json={"kind": "recording_set", "name": "Picks"})
    assert picks.status_code == 201, picks.text
    cid = picks.json()["id"]
    r = admin.post(f"{API}/collections/{cid}/requirements", json={"items": [{"track_id": lib.tracks["One"]}]})
    assert r.status_code == 201, r.text
    assert admin.delete(f"{API}/collections/{cid}").status_code == 200
    assert admin.get(f"{API}/collections/{cid}").status_code == 404
    [collection_entry] = _entries(db, "collection")
    assert collection_entry.relationships["requirements"] == 1
    _restore(admin, collection_entry.id)
    assert admin.get(f"{API}/collections/{cid}").status_code == 200
    assert len(admin.get(f"{API}/collections/{cid}/requirements").json()["items"]) == 1

    profile = admin.post(
        f"{API}/collection-profiles", json={"name": "Mine", "settings": {"mode": "completionist"}}
    )
    assert profile.status_code == 201, profile.text
    pid = profile.json()["id"]
    assert admin.delete(f"{API}/collection-profiles/{pid}").status_code == 204
    [profile_entry] = _entries(db, "collection_profile")
    _restore(admin, profile_entry.id)
    assert admin.get(f"{API}/collection-profiles/{pid}").status_code == 200

    ladder = [{"key": "lossless", "label": "Lossless", "kind": "preferred", "rules": [{"lossless": True}]},
              {"key": "low", "label": "Low lossy", "kind": "temporary", "rules": [{"codecs": ["mp3", "opus"]}]}]  # fmt: skip
    quality = admin.post(f"{API}/quality/profiles", json={"name": "Ladder", "settings": {"tiers": ladder}})
    assert quality.status_code == 201, quality.text
    qid = quality.json()["id"]
    assert admin.delete(f"{API}/quality/profiles/{qid}").status_code == 204
    [quality_entry] = _entries(db, "quality_profile")
    _restore(admin, quality_entry.id)
    assert admin.get(f"{API}/quality/profiles/{qid}").status_code == 200

    g = graph([node("start", "trigger.manual")], [])
    workflow = admin.post(f"{API}/flow/workflows", json={"name": "Night", "scope": "personal", "graph": g})
    assert workflow.status_code == 201, workflow.text
    wid = workflow.json()["id"]
    db.expire_all()
    row = db.get(FlowWorkflow, uuid.UUID(wid))
    assert row is not None
    row.enabled = True
    db.add(FlowTrigger(workflow_id=row.id, node_id="hook", kind="webhook", webhook_token_hash=b"t" * 32,
                       webhook_token_created_at=utcnow()))  # fmt: skip
    db.commit()
    assert admin.delete(f"{API}/flow/workflows/{wid}").status_code == 204
    [workflow_entry] = _entries(db, "flow_workflow")
    assert workflow_entry.relationships["enabled"] is True
    _restore(admin, workflow_entry.id)
    db.expire_all()
    back = db.get(FlowWorkflow, uuid.UUID(wid))
    assert back is not None and back.enabled is False  # waits for someone to turn it on again
    hook = db.scalar(
        select(FlowTrigger).where(FlowTrigger.workflow_id == back.id, FlowTrigger.node_id == "hook")
    )
    assert hook is not None and hook.webhook_token_hash is None  # the old webhook URL stays revoked


# --- followed artists and subscriptions ---------------------------------------------------------------------------


def test_followed_artists_come_back_followed(lib: Lib, db: Session) -> None:
    admin = lib.admin
    band = Artist(name="Watched Band", sort_name="Watched Band", name_normalized="watched band",
                  musicbrainz_id=uuid.uuid4())  # fmt: skip
    db.add(band)
    db.commit()
    r = admin.post(f"{API}/watch/artists", json={"artist_id": str(band.id)})
    assert r.status_code in (200, 201), r.text
    follow_id = r.json()["id"]
    assert admin.delete(f"{API}/watch/artists/{follow_id}").status_code == 204
    db.expire_all()
    assert db.get(FollowedArtist, uuid.UUID(follow_id)) is None
    [item] = _entries(db, "followed_artist")
    assert item.relationships["artist_id"] == str(band.id) and item.relationships["personal"]
    _restore(admin, item.id)
    db.expire_all()
    back = db.get(FollowedArtist, uuid.UUID(follow_id))
    assert back is not None and back.followed and back.monitoring == "disabled"


def test_subscriptions_come_back_with_their_playlist(
    setup: dict[str, Any], fake: FakeProvider, db: Session, dispatched: list[Any], journal: Path
) -> None:
    from sonara.providers.acquisition import youtube
    from sonara.providers.acquisition.base import CollectionInfo

    admin = setup["admin"]
    fake.add(V1, "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City", duration_s=200)
    fake.add(V2, "Nova Lines - Afterglow", uploader="Nova Lines")
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title="Fresh Finds", uploader="Me",
                                     entries=[fake.media[V1], fake.media[V2]])  # fmt: skip
    url = f"https://www.youtube.com/playlist?list={PLAYLIST}"
    r = admin.post(f"{API}/subscriptions", json={"url": url, "name": "Fresh Finds"})
    assert r.status_code == 201, r.text
    sub = r.json()
    assert (
        admin.delete(f"{API}/subscriptions/{sub['id']}", params={"keep_playlist": "false"}).status_code == 204
    )
    db.expire_all()
    assert db.get(SourceSubscription, uuid.UUID(sub["id"])) is None
    assert db.get(Playlist, uuid.UUID(sub["playlist_id"])) is None
    [item] = _entries(db, "source_subscription")
    [child] = _entries(db, "playlist")
    assert child.group_id == item.id and child.entity_id == sub["playlist_id"]
    listed = admin.get(BIN).json()["items"]
    assert [e["id"] for e in listed] == [str(item.id)]  # the playlist is inside the subscription's entry
    out = _restore(admin, item.id)
    assert out["notes"] == []
    db.expire_all()
    assert db.get(SourceSubscription, uuid.UUID(sub["id"])) is not None
    playlist = db.get(Playlist, uuid.UUID(sub["playlist_id"]))
    assert playlist is not None and playlist.kind == "source_managed"
    assert entry(admin, str(child.id))["state"] == "restored"

    # subscribed again meanwhile: the restore can't put the old one back over it
    assert (
        admin.delete(f"{API}/subscriptions/{sub['id']}", params={"keep_playlist": "false"}).status_code == 204
    )
    again = _entries(db, "source_subscription")[-1]
    assert admin.post(f"{API}/subscriptions", json={"url": url, "name": "Fresh Finds"}).status_code == 201
    r = admin.post(f"{BIN}/{again.id}/restore")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "conflict"
    assert db.scalar(select(func.count()).select_from(PlaylistEntry)) >= 0
