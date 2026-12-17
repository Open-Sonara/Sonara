"""Sonara Blend (Phase 42), collections linked to a Blend: making, linking and unlinking them, who they're shared with as
people come and go, what they fill themselves with, saving to one's own collections, a change of owner, and what each
person sees of them."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    Blend,
    BlendCollection,
    Collection,
    CollectionHistory,
    CollectionJob,
    CollectionShare,
    User,
)
from sonara.services.blend import access, consent, library, members, service, signals, tick
from sonara.services.collections import access as collection_access
from sonara.services.collections import service as collections
from tests import blend_helpers as h
from tests import blend_library_helpers as lh
from tests.helpers import ApiClient, login

pytestmark = pytest.mark.integration

BLENDS = "/api/v1/blends"


@pytest.fixture
def people(db: Session) -> dict[str, User]:
    return {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")}


@pytest.fixture
def blend(db: Session, people: dict[str, User]) -> Blend:
    """Ana's Blend with Ben and Cleo."""
    return h.make_blend(db, people["ana"], people["ben"], people["cleo"], name="Road trip")


def _make(db: Session, blend: Blend, role: str, actor: User, **about: Any) -> library.Linked:
    found = library.create(db, blend, role, actor=actor, **about)
    db.commit()
    return found


# --- making and linking -----------------------------------------------------------------------------------------------


def test_a_collection_belongs_to_the_owner_whoever_makes_it(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    found = _make(db, blend, "curated", people["ben"])
    made = found.collection
    assert made.owner_id == people["ana"].id and made.origin == "blend" and made.kind == "recording_set"
    assert made.name == "Road trip: curated"
    assert (made.monitoring, made.acquisition_mode) == ("disabled", "disabled")
    # nothing in it says who asked for it
    history = db.scalars(select(CollectionHistory).where(CollectionHistory.collection_id == made.id)).all()
    assert {row.actor_id for row in history} <= {people["ana"].id, None}
    # the owner's is theirs, the others read it; the curated one is edited by whoever may curate
    assert lh.shares(db, made) == {people["ben"].id: "view", people["cleo"].id: "view"}


def test_collections_about_something(db: Session, blend: Blend, people: dict[str, User]) -> None:
    ana = people["ana"]
    album = h.make_album(db, "Night Drive", "Desert Lights")
    artist = h.make_artist(db, "Solo")
    rock = h.genre(db, "Rock")
    of_album = _make(db, blend, "albums", ana, album_id=album.id).collection
    of_artist = _make(db, blend, "artists", ana, artist_id=artist.id).collection
    of_genre = _make(db, blend, "genre", ana, genre_id=rock.id).collection
    assert (of_album.kind, of_album.album_id, of_album.name) == (
        "release",
        album.id,
        "Road trip: Night Drive",
    )
    assert (of_artist.kind, of_artist.artist_id) == ("artist", artist.id)
    assert of_genre.kind == "dynamic" and of_genre.name == "Road trip: Rock"
    with pytest.raises(ValidationFailed):
        library.create(db, blend, "albums", actor=ana)
    with pytest.raises(NotFound):
        library.create(db, blend, "artists", actor=ana, artist_id=uuid.uuid4())
    # these follow their rules: nobody adds to them by hand
    with pytest.raises(Conflict):
        library.add(db, blend, lh.linked(db, blend, "genre"), [lh.key_of(h.song(db, "One"))], actor=ana)


def test_one_of_each_and_not_without_end(
    db: Session, blend: Blend, people: dict[str, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    ana = people["ana"]
    _make(db, blend, "archive", ana)
    with pytest.raises(Conflict):
        library.create(db, blend, "archive", actor=ana)
    with pytest.raises(ValidationFailed):
        library.create(db, blend, "friends", actor=ana)
    _make(db, blend, "curated", ana, name="Kitchen")
    _make(db, blend, "curated", ana, name="Car")  # as many of these as you like
    monkeypatch.setattr(library, "MAX_LINKS", 3)
    with pytest.raises(Conflict) as failed:
        library.create(db, blend, "curated", actor=ana)
    assert failed.value.details == {"limit": 3}


def test_an_owner_without_collections_has_none(
    db: Session, blend: Blend, people: dict[str, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    ana = people["ana"]
    real = User.has_permission
    monkeypatch.setattr(User, "has_permission",
                        lambda self, code: code != "collections.use" and real(self, code))  # fmt: skip
    with pytest.raises(Conflict) as failed:
        library.create(db, blend, "curated", actor=ana)
    assert failed.value.details == {"reason": "owner_permission"}


def test_only_the_owner_links_and_only_their_own(db: Session, blend: Blend, people: dict[str, User]) -> None:
    ana, ben = people["ana"], people["ben"]
    anas = collections.create(db, ana, kind="recording_set", name="Ana's")
    bens = collections.create(db, ben, kind="recording_set", name="Ben's")
    rules = {"match": "all", "rules": [{"field": "year", "op": "gt", "value": 2000}]}
    dynamic = collections.create(db, ana, kind="dynamic", name="New", definition={"rules": rules})
    db.commit()
    with pytest.raises(Forbidden):
        library.link(db, blend, "curated", bens.id, actor=ben)
    with pytest.raises((Forbidden, NotFound)):
        library.link(db, blend, "curated", bens.id, actor=ana)
    with pytest.raises(ValidationFailed):  # the watchlist is filled one by one
        library.link(db, blend, "watchlist", dynamic.id, actor=ana)
    library.link(db, blend, "curated", anas.id, actor=ana)
    db.commit()
    assert set(lh.shares(db, anas)) == {ben.id, people["cleo"].id}
    with pytest.raises(Conflict):
        library.link(db, blend, "archive", anas.id, actor=ana)
    db.rollback()


def test_unlinking_keeps_the_collection_and_the_owners_own_shares(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    ana, ben, dan = people["ana"], people["ben"], people["dan"]
    mine = collections.create(db, ana, kind="recording_set", name="Ana's")
    db.add_all([CollectionShare(collection_id=mine.id, user_id=u.id, access="edit") for u in (ben, dan)])
    db.commit()
    library.link(db, blend, "curated", mine.id, actor=ana)
    db.commit()
    # Ben had it from Ana before: that stays as Ana set it
    assert lh.shares(db, mine) == {ben.id: "edit", dan.id: "edit", people["cleo"].id: "view"}
    library.unlink(db, blend, mine.id, actor=ana)
    db.commit()
    assert lh.shares(db, mine) == {ben.id: "edit", dan.id: "edit"}
    assert db.get(Collection, mine.id) is not None and library.links(db, blend.id) == []
    with pytest.raises(NotFound):
        library.unlink(db, blend, mine.id, actor=ana)


# --- who it is shared with --------------------------------------------------------------------------------------------


def test_shares_follow_who_is_in_the_blend(db: Session, blend: Blend, people: dict[str, User]) -> None:
    made = _make(db, blend, "curated", people["ana"]).collection
    h.join(db, blend, people["dan"])
    signals.send(db, blend, "member_joined", member_id=h.member(db, blend, people["dan"]).id, participants=4)
    db.commit()
    assert set(lh.shares(db, made)) == {people[n].id for n in ("ben", "cleo", "dan")}
    ben = h.member(db, blend, people["ben"])
    user_id = members.erase(db, blend, ben)
    signals.send(db, blend, "member_left", member_id=ben.id, user_id=user_id, participants=3)
    db.commit()
    assert set(lh.shares(db, made)) == {people[n].id for n in ("cleo", "dan")}
    # roles: an administrator may curate, so they may edit the curated collection
    h.member(db, blend, people["cleo"]).role = "administrator"
    db.flush()
    signals.send(
        db,
        blend,
        "role_changed",
        member_id=h.member(db, blend, people["cleo"]).id,
        before="participant",
        after="administrator",
    )
    db.commit()
    assert lh.shares(db, made) == {people["cleo"].id: "edit", people["dan"].id: "view"}


def test_anonymous_and_restricted_people_are_not_on_the_list_of_shares(
    db: Session, people: dict[str, User]
) -> None:
    """The collection's owner reads who it's shared with, and Collections shows stored titles."""
    guarded = h.make_user(db, "gus", hide_explicit=True)
    plain = h.make_user(db, "rea", role="restricted")  # may not use Collections
    blend = h.make_blend(db, people["ana"], people["ben"], guarded, plain)
    h.join(db, blend, people["cleo"], anonymous=True)
    made = _make(db, blend, "curated", people["ana"]).collection
    assert set(lh.shares(db, made)) == {people["ben"].id}
    # Ben chooses to be anonymous later: he isn't on it anymore
    ben = h.member(db, blend, people["ben"])
    consent.change(db, blend, ben, consent.Choices(sharing=consent.current(ben).sharing, anonymous=True))
    db.commit()
    assert lh.shares(db, made) == {}


def test_an_anonymous_owner_shares_nothing(db: Session, blend: Blend, people: dict[str, User]) -> None:
    made = _make(db, blend, "curated", people["ana"]).collection
    h.share(db, blend, people["ana"], anonymous=True)
    library.sync_shares(db, blend)
    db.commit()
    assert lh.shares(db, made) == {}


def test_what_no_signal_tells_is_put_right_by_the_tick(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    made = _make(db, blend, "curated", people["ana"]).collection
    h.deactivate(db, people["ben"])
    people["cleo"].restrictions = {"hide_explicit": True}
    db.commit()
    assert tick._steps["library.shares"].fn(db, utcnow()) == 1
    db.commit()
    assert lh.shares(db, made) == {}


def test_permissions_changed_in_the_settings(db: Session, blend: Blend, people: dict[str, User]) -> None:
    made = _make(db, blend, "curated", people["ana"]).collection
    assert set(lh.shares(db, made).values()) == {"view"}
    _, granted = access.get_blend(db, people["ana"], blend.id, "configure", lock=True)
    service.update_settings(db, blend, {"permissions": {"participant": {"curate": True}}}, actor=people["ana"],
                            granted=granted)  # fmt: skip
    db.commit()
    assert set(lh.shares(db, made).values()) == {"edit"}


def test_a_new_owner_gets_the_collections_made_for_the_blend(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    ana, ben, cleo = people["ana"], people["ben"], people["cleo"]
    made = _make(db, blend, "watchlist", ana).collection
    made.monitoring, made.acquisition_mode = "full", "auto"
    own = collections.create(db, ana, kind="recording_set", name="Ana's")
    db.commit()
    library.link(db, blend, "curated", own.id, actor=ana)
    h.member(db, blend, ana).role = "participant"
    db.flush()
    h.member(db, blend, ben).role = "owner"
    db.flush()
    signals.send(db, blend, "owner_changed", member_id=h.member(db, blend, ben).id)
    db.commit()
    db.refresh(made)
    assert made.owner_id == ben.id
    # nobody's permission is used for someone else's downloads
    assert (made.monitoring, made.acquisition_mode) == ("disabled", "disabled")
    assert set(lh.shares(db, made)) == {ana.id, cleo.id}
    # what Ana linked from her own stays hers, and isn't shared by the Blend anymore
    db.refresh(own)
    assert own.owner_id == ana.id and lh.shares(db, own) == {}
    assert [f.collection.id for f in library.links(db, blend.id)] == [made.id]
    assert collection_access.access(db, ana, made) == "view"


def test_deleting_a_blend_keeps_its_collections_with_the_owner(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    made = _make(db, blend, "curated", people["ana"]).collection
    service.delete(db, blend, actor=people["ana"])
    db.commit()
    assert db.scalar(select(func.count()).select_from(BlendCollection)) == 0
    assert db.get(Collection, made.id) is not None and lh.shares(db, made) == {}


# --- what's in them ---------------------------------------------------------------------------------------------------


def test_shared_favorites_fill_themselves(db: Session, blend: Blend, people: dict[str, User]) -> None:
    before, after, refused = h.song(db, "Before"), h.song(db, "After"), h.song(db, "Refused")
    lh.shared_favorite(db, blend, before)
    found = _make(db, blend, "shared_favorites", people["ana"])
    assert lh.keys_in(db, found.collection) == [lh.key_of(before)]  # what there was already
    lh.shared_favorite(db, blend, after)
    lh.shared_favorite(db, blend, after)
    assert lh.keys_in(db, found.collection) == [lh.key_of(before), lh.key_of(after)]
    assert {r.source for r in lh.requirements(db, found.collection)} == {"blend"}
    # the rows are written, a Collections job checks them
    assert db.scalars(select(CollectionJob.id)).first() is not None
    blend.library = {**(blend.library or {}), "fill_shared_favorites": False}
    db.commit()
    lh.shared_favorite(db, blend, refused)
    assert len(lh.keys_in(db, found.collection)) == 2


def test_discoveries_fill_themselves(db: Session, blend: Blend, people: dict[str, User]) -> None:
    here, outside = h.song(db, "Here"), lh.new_recording(db, "Outside")
    lh.discovery(db, blend, h.song(db, "No"), status="rejected")
    lh.discovery(db, blend, here)
    found = _make(db, blend, "discoveries", people["ana"])
    lh.discovery(db, blend, outside, tell=True)
    lh.discovery(
        db, blend, "s:nobody|untitled", title="Untitled", artist="Nobody", tell=True
    )  # has no lasting name
    assert lh.keys_in(db, found.collection) == [lh.key_of(here), lh.key_of(outside)]


def test_the_archive_gets_what_a_playlist_brings(db: Session, blend: Blend, people: dict[str, User]) -> None:
    one, two, three = (h.song(db, t) for t in ("One", "Two", "Three"))
    h.snapshot(db, blend, [h.entry(one)])
    found = _make(db, blend, "archive", people["ana"])
    assert lh.keys_in(db, found.collection) == [lh.key_of(one)]

    def play(*tracks: Any) -> None:
        made = h.snapshot(db, blend, [h.entry(t) for t in tracks])
        signals.send(db, blend, "snapshot_created", snapshot_id=made.id)
        db.commit()

    play(one, two)
    assert lh.keys_in(db, found.collection) == [lh.key_of(one), lh.key_of(two)]
    # taken out by hand: it doesn't come back with the next refresh
    library.remove(db, blend, lh.linked(db, blend, "archive"), lh.requirements(db, found.collection)[1].id,
                   actor=people["ana"])  # fmt: skip
    db.commit()
    play(two, three)
    assert lh.keys_in(db, found.collection) == [lh.key_of(one), lh.key_of(three)]
    # added by hand between two playlists
    added = h.entry(h.song(db, "Four"), "curated", section="curated")
    assert blend.current_snapshot_id is not None
    added.snapshot_id, added.position, added.first_added_at = blend.current_snapshot_id, 2, utcnow()
    db.add(added)
    db.flush()
    signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)
    db.commit()
    assert lh.keys_in(db, found.collection)[2:] == [added.recording_key]
    library.remove(db, blend, lh.linked(db, blend, "archive"), lh.requirements(db, found.collection)[2].id,
                   actor=people["ana"])  # fmt: skip
    signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)
    db.commit()
    assert len(lh.keys_in(db, found.collection)) == 2


def test_the_owner_never_gets_titles_they_may_not_see(db: Session, people: dict[str, User]) -> None:
    guarded = h.make_user(db, "gus", hide_explicit=True)
    blend = h.make_blend(db, guarded, people["ben"])
    rude, fine = h.song(db, "Rude", explicit=True), h.song(db, "Fine")
    lh.shared_favorite(db, blend, rude)
    lh.shared_favorite(db, blend, fine)
    found = _make(db, blend, "shared_favorites", people["ben"])
    assert lh.keys_in(db, found.collection) == [lh.key_of(fine)]


def test_a_full_collection_says_so(db: Session, blend: Blend, people: dict[str, User]) -> None:
    lh.collections_settings(db, max_requirements_per_collection=10)
    for n in range(12):
        lh.shared_favorite(db, blend, h.song(db, f"Song {n}"))
    found = _make(db, blend, "shared_favorites", people["ana"])
    assert found.full and len(lh.keys_in(db, found.collection)) == 10
    library.remove(db, blend, found, lh.requirements(db, found.collection)[0].id, actor=people["ana"])
    lh.shared_favorite(db, blend, h.song(db, "Song 12"))
    assert not lh.linked(db, blend, "shared_favorites").full


def test_adding_by_hand(db: Session, blend: Blend, people: dict[str, User]) -> None:
    ana = people["ana"]
    here, gone, outside = h.song(db, "Here"), uuid.uuid4(), lh.new_recording(db, "Outside")
    stranger = lh.new_recording(db, "Stranger")  # the Blend doesn't know it
    lh.discovery(db, blend, outside)
    curated = _make(db, blend, "curated", ana)
    wanted = [lh.key_of(here), f"t:{gone}", lh.key_of(outside), lh.key_of(stranger)]
    assert library.add(db, blend, curated, wanted, actor=ana) == (2, 2)
    with pytest.raises(ValidationFailed):
        library.add(db, blend, curated, ["what"], actor=ana)
    watch = _make(db, blend, "watchlist", ana)
    # what is in the library doesn't have to be wanted
    assert library.add(db, blend, watch, [lh.key_of(here), lh.key_of(outside)], actor=ana) == (1, 1)
    db.commit()
    assert lh.keys_in(db, watch.collection) == [lh.key_of(outside)]


# --- one's own collections --------------------------------------------------------------------------------------------


def test_saving_to_ones_own(db: Session, blend: Blend, people: dict[str, User]) -> None:
    ana, ben = people["ana"], people["ben"]
    here, outside = h.song(db, "Here"), lh.new_recording(db, "Outside")
    lh.discovery(db, blend, outside)
    with h.recorded_signals() as seen:
        saved, added, skipped = library.save(db, blend, [lh.key_of(here), lh.key_of(outside)], user=ben)
        db.commit()
    assert (added, skipped) == (2, 0) and saved.owner_id == ben.id and saved.name == blend.name
    assert seen.names == []  # nobody is told
    again, added, _ = library.save(db, blend, [lh.key_of(here)], user=ben, collection_id=saved.id)
    assert again.id == saved.id and added == 0
    with pytest.raises(NotFound):  # someone else's
        library.save(db, blend, [lh.key_of(here)], user=ana, collection_id=saved.id)
    rea = h.make_user(db, "rea", role="restricted")
    h.join(db, blend, rea)
    with pytest.raises(Forbidden):
        library.save(db, blend, [lh.key_of(here)], user=rea)


# --- through the API --------------------------------------------------------------------------------------------------


@pytest.fixture
def api(app: Any, blend: Blend, people: dict[str, User]) -> dict[str, ApiClient]:
    return {n: login(TestClient(app), n, h.PASSWORD) for n in people}


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def test_collections_as_each_person_sees_them(
    api: dict[str, ApiClient], db: Session, blend: Blend, people: dict[str, User]
) -> None:
    url = f"{BLENDS}/{blend.id}/collections"
    empty = _ok(api["ana"].get(url))
    assert empty["items"] == [] and empty["can_create"] and empty["can_link"]
    assert [r["id"] for r in empty["roles"]] == list(library.ROLES)
    assert not _ok(api["ben"].get(url))["can_create"]  # participants don't curate by default
    r = api["ben"].post(url, json={"role": "curated"})
    assert r.status_code == 403, r.text
    made = _ok(api["ana"].post(url, json={"role": "curated", "name": "Kitchen"}), 201)
    assert made["name"] == "Kitchen" and made["yours"] and made["can_add"] and made["can_unlink"]
    assert "actor" not in str(made)
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "blend.collection_add"))
    assert audit is not None and audit.details == {"role": "curated", "linked": False}

    rude, fine = h.song(db, "Rude", explicit=True), h.song(db, "Fine")
    items = f"{url}/{made['id']}/items"
    body = {"keys": [lh.key_of(rude), lh.key_of(fine)]}
    assert api["ben"].post(items, json=body).status_code == 403
    assert _ok(api["ana"].post(items, json=body)) == {"added": 2, "skipped": 0}
    page = _ok(api["ben"].get(items))
    assert [i["track"]["title"] for i in page["items"]] == ["Rude", "Fine"] and page["hidden"] == 0
    assert page["collection"]["can_add"] is False and page["collection"]["can_open"] is True
    people["ben"].restrictions = {"hide_explicit": True}
    db.commit()
    page = _ok(api["ben"].get(items))
    assert [i["track"]["title"] for i in page["items"]] == ["Fine"] and page["hidden"] == 1
    assert "Rude" not in str(page)
    # one at a time
    first = _ok(api["ana"].get(f"{items}?limit=1"))
    second = _ok(api["ana"].get(items, params={"limit": 1, "cursor": first["next_cursor"]}))
    assert [p["items"][0]["track"]["title"] for p in (first, second)] == ["Rude", "Fine"]
    assert _ok(api["ana"].delete(f"{items}/{first['items'][0]['id']}")) == {"removed": True}
    assert [i["track"]["title"] for i in _ok(api["ana"].get(items))["items"]] == ["Fine"]
    assert api["ana"].get(f"{items}?cursor=nonsense").status_code == 400

    assert api["ben"].delete(f"{url}/{made['id']}").status_code == 403
    assert _ok(api["ana"].delete(f"{url}/{made['id']}")) == {"unlinked": True}
    assert _ok(api["ana"].get(url))["items"] == []


def test_a_collection_about_something_hidden_is_counted_not_named(
    api: dict[str, ApiClient], db: Session, blend: Blend, people: dict[str, User]
) -> None:
    album = h.make_album(db, "Filth", "Desert Lights")
    h.song(db, "Rude", artist="Desert Lights", album=album, explicit=True)
    url = f"{BLENDS}/{blend.id}/collections"
    made = _ok(api["ana"].post(url, json={"role": "albums", "album_id": str(album.id)}), 201)
    people["cleo"].restrictions = {"hide_explicit": True}
    db.commit()
    seen = _ok(api["cleo"].get(url))
    assert (seen["items"], seen["hidden"]) == ([], 1) and "Filth" not in str(seen)
    assert api["cleo"].get(f"{url}/{made['id']}/items").status_code == 404


def test_saving_through_the_api(api: dict[str, ApiClient], db: Session, blend: Blend) -> None:
    url = f"{BLENDS}/{blend.id}/collections/save"
    key = lh.key_of(h.song(db, "Here"))
    saved = _ok(api["ben"].post(url, json={"keys": [key], "name": "From the road trip"}))
    assert saved["collection"]["name"] == "From the road trip" and saved["added"] == 1
    r = api["ben"].post(url, json={"keys": [key], "name": "X", "collection_id": saved["collection"]["id"]})
    assert r.status_code == 422
    assert api["dan"].post(url, json={"keys": [key]}).status_code == 404  # not in the Blend


def test_an_anonymous_persons_changes_are_not_put_to_their_name(
    api: dict[str, ApiClient], db: Session, blend: Blend, people: dict[str, User]
) -> None:
    h.join(db, blend, people["dan"], role="administrator", anonymous=True)
    url = f"{BLENDS}/{blend.id}/collections"
    made = _ok(api["dan"].post(url, json={"role": "curated"}), 201)
    key = lh.key_of(h.song(db, "Here"))
    _ok(api["dan"].post(f"{url}/{made['id']}/items", json={"keys": [key]}))
    page = _ok(api["dan"].get(f"{url}/{made['id']}/items"))
    _ok(api["dan"].delete(f"{url}/{made['id']}/items/{page['items'][0]['id']}"))
    db.expire_all()
    rows = db.scalars(select(AuditLog).where(AuditLog.action.like("blend.%"))).all()
    assert rows and people["dan"].id not in {r.actor_id for r in rows}
    history = db.scalars(select(CollectionHistory)).all()
    assert history and people["dan"].id not in {r.actor_id for r in history}
