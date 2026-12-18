"""Sonara Blend (Phase 42) in the Vault: the recycle bin, a whole server restored, and what must not come back with either:
people who left, were removed, deleted or turned off since, choices people changed since, invitations and guests; and what
administrators don't learn from the bin and the list of deletion records (votes, who is in a Blend). Restores from a
recovery point: ``test_blend_vault_restore.py``."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound
from sonara.core.timeutil import utcnow
from sonara.db.base import Base
from sonara.models import (
    Artwork,
    AuditLog,
    Blend,
    BlendCollection,
    BlendConsent,
    BlendCurated,
    BlendEntry,
    BlendExclusion,
    BlendFeedback,
    BlendGuest,
    BlendInfluence,
    BlendInvitation,
    BlendJob,
    BlendMember,
    BlendNote,
    BlendRecap,
    BlendSnapshot,
    CollectionShare,
    Playlist,
    User,
    VaultDeletionRecord,
    VaultRecycleBin,
    VaultSnapshot,
)
from sonara.services import accounts
from sonara.services.blend import config, consent, library, members, recordings, service, signals, tick
from sonara.services.blend import vault as blend_vault
from sonara.services.collections import service as collections
from sonara.services.vault import (
    deletions,
    recovery_instance,
    recycle,
    recycle_entities,
    restore_apply,
    rowgraph,
)
from tests import blend_helpers as h
from tests import blend_library_helpers as lh
from tests.helpers import ApiClient, login
from tests.integration import recycle_helpers

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal")]
journal = recycle_helpers.journal

API = "/api/v1"


@pytest.fixture
def trip(db: Session) -> tuple[Blend, dict[str, User]]:
    return lh.road_trip(db)


@pytest.fixture
def blend(trip: tuple[Blend, dict[str, User]]) -> Blend:
    return trip[0]


@pytest.fixture
def people(trip: tuple[Blend, dict[str, User]]) -> dict[str, User]:
    return trip[1]


def _api(app: Any, name: str) -> ApiClient:
    return login(TestClient(app), name, h.PASSWORD)


def _count(db: Session, model: Any, *where: Any) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def _remove(db: Session, blend: Blend, actor: User) -> VaultRecycleBin:
    """Delete a Blend the way its route does; returns the recycle bin entry."""
    blend_id = blend.id
    service.delete(db, blend, actor=actor)
    db.commit()
    db.expire_all()
    assert db.get(Blend, blend_id) is None
    return _entry(db, "blend")


def _entry(db: Session, entity_type: str) -> VaultRecycleBin:
    entry = db.scalar(select(VaultRecycleBin).where(VaultRecycleBin.entity_type == entity_type,
                                                    VaultRecycleBin.state == "trashed"))  # fmt: skip
    assert entry is not None
    return entry


def _bring_back(db: Session, entry: VaultRecycleBin, actor: User) -> Blend:
    recycle.restore(db, entry.id, actor=actor)
    db.commit()
    db.expire_all()
    blend = db.get(Blend, uuid.UUID(entry.entity_id))
    assert blend is not None
    return blend


def _records(db: Session, kind: str) -> list[VaultDeletionRecord]:
    return list(db.scalars(select(VaultDeletionRecord).where(VaultDeletionRecord.kind == kind)
                           .order_by(VaultDeletionRecord.created_at)))  # fmt: skip


# --- the recycle bin --------------------------------------------------------------------------------------------------


def test_a_deleted_blend_comes_back_whole(
    db: Session, app: Any, blend: Blend, people: dict[str, User]
) -> None:
    ana, ben = people["ana"], people["ben"]
    keep = h.keep(db, blend, ben, [h.song(db, "Kept")])
    lh.guest(db, blend, "Robin")
    blend_id, current = blend.id, blend.current_snapshot_id
    switches = dict(h.member(db, blend, ben).sharing)
    before = [c.given_at for c in consent.mine(db, ben.id, blend_id)]
    entry = _remove(db, blend, ana)
    assert (entry.owner_id, entry.label) == (ana.id, "Road trip")
    assert db.get(Playlist, keep.id).kind == "custom"  # type: ignore[union-attr]
    assert all(c.withdrawn_at is not None for c in consent.mine(db, ben.id, blend_id))
    # what the entry says about it: how big it was, not how many votes there were, and nobody's name
    seen = _api(app, "ana").get(f"{API}/vault/recycle-bin/{entry.id}").json()
    assert seen["relationships"]["participants"] == 4 and seen["copy_possible"] is False
    assert "blend_feedback" not in json.dumps(seen) and "Ben" not in json.dumps(seen)
    assert _api(app, "ben").get(f"{API}/vault/recycle-bin/{entry.id}").status_code == 404  # only the owner's
    # an administrator sees it, but not whose it was: the owner may have been in it without their name
    assert (seen["owner"], seen["deleted_by"]) == ("Ana", "Ana")
    root = _api(app, "root")
    told = root.get(f"{API}/vault/recycle-bin/{entry.id}")
    assert told.json()["label"] == "Road trip" and told.json()["owner"] is told.json()["deleted_by"] is None
    assert str(ana.id) not in told.text
    for asked in ("owner_id", "deleted_by_id"):
        url = f"{API}/vault/recycle-bin?{asked}={ana.id}"
        assert root.get(url).json()["items"] == [] and len(_api(app, "ana").get(url).json()["items"]) == 1
    stored = db.get(VaultSnapshot, entry.snapshot_id)
    assert stored is not None
    kept = rowgraph.load(stored)
    there = {name for name, rows in kept.counts().items() if rows}
    assert not {"blend_invitations", "blend_guests", "blend_jobs", "blend_notes"} & there
    assert (
        len(kept.rows("blend_feedback")) == 4
    )  # the guest is gone with everything they gave: not in the bin either

    back = _bring_back(db, entry, ana)
    assert back.name == "Road trip" and back.current_snapshot_id == current
    assert (_count(db, BlendSnapshot), _count(db, BlendEntry), _count(db, BlendFeedback)) == (2, 4, 4)
    # everybody is in it again with what they agreed to: nobody had decided anything else
    assert lh.active(db, blend_id) == {people[n].id for n in ("ana", "ben", "cleo", "dan")}
    assert h.member(db, back, ben).sharing == switches
    now = consent.mine(db, ben.id, blend_id)
    assert [c.given_at for c in now] == before and now[0].withdrawn_at is None
    # the guest and the invitation link ended with it, and the playlist Ben kept stays an ordinary one
    assert (_count(db, BlendInvitation), _count(db, BlendGuest)) == (0, 0)
    assert db.scalar(select(BlendMember.status).where(BlendMember.kind == "guest")) == "left"
    assert (h.member(db, back, ben).playlist_id, h.member(db, back, ben).keep_playlist) == (None, False)
    # its playlist is out of date: one refresh is queued (and taste profiles for who is in it)
    assert back.dirty_since is not None
    assert _count(db, BlendJob, BlendJob.blend_id == blend_id, BlendJob.kind == "generate") == 1
    assert db.get(VaultRecycleBin, entry.id).state == "restored"  # type: ignore[union-attr]


def _held(db: Session, snapshot: Any) -> dict[str, tuple[int, int]]:
    """Per table of a recycle bin snapshot: how many rows it holds, and how many of those are in the database now."""
    found = {}
    for name in snapshot.counts():
        keys = list(Base.metadata.tables[name].primary_key.columns)
        wanted = {tuple(str(row[c.name]) for c in keys) for row in snapshot.rows(name)}
        there = {tuple(str(v) for v in row) for row in db.execute(select(*keys))}
        found[name] = (len(wanted), len(wanted & there))
    return found


def _covers(db: Session, dispatched: list[Any]) -> list[uuid.UUID]:
    """The cover jobs that were queued (other Blend jobs, as taste profiles, aren't run here)."""
    db.commit()
    ids = [uuid.UUID(m[1]["job_id"]) for m in dispatched if m[0] == "blend.job"]
    return [i for i in ids if db.scalar(select(BlendJob.kind).where(BlendJob.id == i)) == "artwork"]


def test_a_blend_with_everything_in_it_through_the_bin(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row in each of a Blend's tables, a guest, a kept copy that shows its drawn cover, a linked collection, a design,
    a job queued and one drawing the cover when the Blend is deleted. The bin holds all of it but the guest, the links
    and the jobs. The drawn cover goes with the Blend, from the kept copy too, and the job that was drawing stores
    nothing. What the bin held comes back; the cover is drawn again, the kept copy stays an ordinary playlist, the
    collection is shared with who is in the Blend, the vote that waits is still only Dan's and nothing of the guest's
    is there."""
    from sonara.services.blend import access, appearances, artwork, cover, exclusions, feedback, jobs, recaps
    from tests import blend_people_helpers as pp

    ana, ben, cleo, dan = (people[n] for n in ("ana", "ben", "cleo", "dan"))
    b, c, d = (h.member(db, blend, p) for p in (ben, cleo, dan))
    blend_id = blend.id
    # a note, a veto, suggestions, picks, scores, influence, a quiz Cleo played
    pp.everything_of(db, blend, c, d, h.song(db, "Everything"))
    song = h.song(db, "Later")
    later = recordings.Recording(lh.key_of(song), song.id, None, song.title)
    # a vote without a name: it counts from the next tick (the ledger notes it)
    assert not feedback.give(db, blend, d, later, "reaction", "love", anonymous=True)
    exclusions.add(db, blend, b, ben, "recording", lh.key_of(song))
    lh.discovery(db, blend, lh.new_recording(db, "Far away"))
    assert appearances.absorb(db, blend) == 1
    recaps.build(db, blend, "lifetime", "all")
    made = library.create(db, blend, "curated", actor=ana).collection.id
    robin = lh.guest(db, blend, "Robin").id
    copy = h.keep(db, blend, ben, [song]).id
    content = {"format": cover.FORMAT, "version": 1, "name": "Stripes", "description": "",
               "design": {"layout": {"kind": "row", "tiles": 3, "gap": 10}, "text": {"position": "top"}}}  # fmt: skip
    design = artwork.save_design(db, ana, content)
    locked, granted = access.get_blend(db, ana, blend_id, "configure", lock=True)
    artwork.choose(db, locked, actor=ana, granted=granted, design_id=design.id)
    db.commit()
    [drawing] = _covers(db, dispatched)
    dispatched.clear()
    assert jobs.run(drawing, worker_id="test") == "completed"
    db.expire_all()
    blend = db.get_one(Blend, blend_id)
    drawn = blend.artwork_id
    assert drawn is not None
    # a copy from before kept copies showed their tracks' covers
    db.get_one(Playlist, copy).artwork_id = drawn
    queued, _ = recaps.start(db, blend, "month", utcnow().strftime("%Y-%m"), origin="user", actor_id=ana.id)
    redraw = artwork.refresh(db, blend, force=True)
    assert redraw is not None
    db.commit()
    queued_id, redraw_id = queued.id, redraw.id
    assert (_count(db, BlendInvitation), _count(db, BlendGuest)) == (2, 1)  # the Blend's link and the guest's

    # the Blend is deleted while its cover is drawn
    draw = cover.draw
    outcome: dict[str, Any] = {}

    def deleted_meanwhile(*args: Any, **kwargs: Any) -> Any:
        outcome["entry"] = _remove(db, db.get_one(Blend, blend_id), ana)
        return draw(*args, **kwargs)

    monkeypatch.setattr(cover, "draw", deleted_meanwhile)
    assert jobs.run(redraw_id, worker_id="test") == "gone"
    monkeypatch.setattr(cover, "draw", draw)
    assert jobs.run(queued_id, worker_id="test") in ("gone", "skipped")
    entry = outcome["entry"]
    db.expire_all()
    assert _count(db, BlendJob, BlendJob.blend_id == blend_id) == 0
    assert db.get(Artwork, drawn) is None and _count(db, Artwork, Artwork.source == "generated") == 0
    kept_copy = db.get_one(Playlist, copy)
    assert (kept_copy.kind, kept_copy.artwork_id) == ("custom", None)
    assert lh.shares(db, made) == {}

    # what the bin holds: a row in every one of the Blend's tables but these
    stored = db.get(VaultSnapshot, entry.snapshot_id)
    assert stored is not None
    kept = rowgraph.load(stored)
    tables = {name for name in Base.metadata.tables if name.startswith("blend")}
    held = {name for name, rows in kept.counts().items() if rows}
    # consents are people's own and outlive the Blend; taste profiles are people's, never a Blend's
    left_out = {"blend_jobs", "blend_invitations", "blend_guests", "blend_consents", "blend_taste_profiles"}
    assert tables - held == left_out
    # of the guest only the membership that ended: nothing they gave, not their name
    assert all(str(robin) not in json.dumps(kept.rows(name)) for name in held - {"blend_members"})
    [guest_row] = [r for r in kept.rows("blend_members") if r["id"] == str(robin)]
    assert guest_row["status"] == "left" and "Robin" not in json.dumps({n: kept.rows(n) for n in held})

    back = _bring_back(db, entry, ana)
    # everything it held is there again
    assert {name: rows for name, rows in _held(db, kept).items() if rows[0] != rows[1]} == {}
    assert lh.active(db, blend_id) == {p.id for p in (ana, ben, cleo, dan)}
    # but no guest, link or old job, and Ben's copy stays his ordinary playlist
    assert (_count(db, BlendGuest), _count(db, BlendInvitation)) == (0, 0)
    assert not {queued_id, redraw_id} & set(db.scalars(select(BlendJob.id)))
    assert (h.member(db, back, ben).playlist_id, db.get_one(Playlist, copy).kind) == (None, "custom")
    # the collection is the Blend's and shared with who is in it, the vote that waits is Dan's alone
    assert [f.collection.id for f in library.links(db, blend_id)] == [made]
    assert set(lh.shares(db, made)) == {ben.id, cleo.id, dan.id}
    waiting = db.scalar(select(BlendFeedback).where(BlendFeedback.recording_key == later.recording_key))
    assert waiting is not None and (waiting.member_id, waiting.held, waiting.anonymous) == (d.id, True, True)
    # the cover is drawn again with the design that came back
    assert back.artwork_id is None
    [redrawn] = _covers(db, dispatched)
    assert jobs.run(redrawn, worker_id="test") == "completed"
    db.expire_all()
    again = db.get_one(Blend, blend_id).artwork_id
    assert again is not None and again != drawn and db.get_one(Artwork, again).source == "generated"


def _guests_who_took_part(db: Session, blend: Blend) -> tuple[BlendMember, BlendMember, BlendRecap]:
    """Robin and Sky (without a name) entered music, rated it and love the Road trip's first song, as the site does it; a
    Rewind of the whole Blend counts Robin's vote (Sky's waits for the next tick: it is in no recap)."""
    from sonara.services.blend import feedback, recaps
    from sonara.services.blend.taste.document import GuestInput

    first = db.scalar(select(BlendEntry).where(BlendEntry.position == 0).order_by(BlendEntry.first_added_at))
    assert first is not None and first.track_id is not None
    taste = GuestInput.model_validate({"artists": [{"name": "Desert Lights"}], "genres": [],
                                       "ratings": [{"key": first.recording_key, "rating": 5}]})  # fmt: skip
    robin = h.guest(db, blend, "Robin", taste=taste)
    sky = h.guest(db, blend, "Sky", taste=taste, sharing={"attribution": False})
    song = recordings.Recording(first.recording_key, first.track_id, None, first.title)
    assert feedback.give(db, blend, robin, song, "reaction", "love")
    assert not feedback.give(db, blend, sky, song, "reaction", "love")
    recap = recaps.build(db, blend, "lifetime", "all")
    db.commit()
    assert str(robin.id) in json.dumps(recap.data["likes"]) and str(sky.id) not in json.dumps(recap.data)
    assert _count(db, BlendFeedback, BlendFeedback.member_id.in_([robin.id, sky.id])) == 2
    return robin, sky, recap


def test_guests_leave_a_deleted_blend_as_they_leave_any(
    db: Session, app: Any, blend: Blend, people: dict[str, User]
) -> None:
    """A Blend that goes into the recycle bin takes its guests along their own way out (``guests.end``): what they
    entered, rated and voted goes, held votes too, and what a Rewind made of it. None of it is in the bin or comes back."""
    robin, sky, _ = _guests_who_took_part(db, blend)
    blend_id, ids = blend.id, {str(robin.id), str(sky.id)}
    entry = _remove(db, blend, people["ana"])
    stored = db.get(VaultSnapshot, entry.snapshot_id)
    assert stored is not None
    kept = rowgraph.load(stored)
    assert not kept.rows("blend_guests") and len(kept.rows("blend_feedback")) == 4  # the people's
    assert not ids & {str(r["member_id"]) for r in kept.rows("blend_feedback")}
    assert len(kept.rows("blend_recaps")) == 1 and not any(
        i in json.dumps(kept.rows("blend_recaps")) for i in ids
    )
    left = {r["id"]: r for r in kept.rows("blend_members") if r["kind"] == "guest"}
    assert set(left) == ids and all((r["status"], r["sharing"]) == ("left", {}) for r in left.values())

    back = _bring_back(db, entry, people["ana"])
    assert (_count(db, BlendGuest), _count(db, BlendFeedback)) == (0, 4)
    recap = db.scalar(select(BlendRecap).where(BlendRecap.blend_id == blend_id))
    assert recap is not None and not any(i in json.dumps(recap.data) for i in ids)
    assert _count(db, BlendMember, BlendMember.kind == "guest", BlendMember.status == "active") == 0
    shown = _api(app, "ana").get(f"{API}/blends/{back.id}/recaps/lifetime/all")
    assert shown.status_code == 200, shown.text
    assert "Robin" not in shown.text and "Sky" not in shown.text


def test_what_people_decided_while_it_was_in_the_bin(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    """One account deleted, one turned off: they're former participants, without votes."""
    ana, ben, cleo, dan = (people[n] for n in ("ana", "ben", "cleo", "dan"))
    bens_place = h.member(db, blend, ben).id
    entry = _remove(db, blend, ana)
    deletions.user_deleted(db, ben, actor_id=people["root"].id)
    db.delete(ben)
    db.commit()
    h.deactivate(db, dan)
    back = _bring_back(db, entry, ana)
    assert lh.active(db, back.id) == {ana.id, cleo.id}
    gone = db.get(BlendMember, bens_place)
    assert gone is not None and (gone.status, gone.user_id, gone.sharing) == ("left", None, {})
    assert _count(db, BlendFeedback) == 2
    assert _count(db, BlendCurated) == 1  # what Ben pinned stays, and leads to nobody
    assert all(c.withdrawn_at is not None for c in consent.mine(db, dan.id, back.id))


def test_restoring_needs_room_and_someone_to_run_it(
    db: Session, app: Any, blend: Blend, people: dict[str, User]
) -> None:
    ana, root = people["ana"], people["root"]
    entry = _remove(db, blend, ana)
    h.set_settings(db, max_blends_per_person=1)
    another = h.make_blend(db, ana, name="Another")
    url = f"{API}/vault/recycle-bin/{entry.id}/restore"
    refused = _api(app, "ana").post(url, json={})
    assert refused.status_code == 409 and "Blends of your own" in refused.json()["error"]["message"]
    service.archive(db, another, actor=ana)
    db.commit()
    assert (
        _api(app, "ana").post(url, json={"mode": "copy"}).status_code == 400
    )  # people agreed to this one only
    # the owner's account is off: the next person who may run it has it when an administrator brings it back
    h.deactivate(db, ana)
    back = _bring_back(db, entry, root)
    heir = library.owner_of(db, back)
    assert heir is not None and heir[1].id == people["ben"].id
    # and when nobody is left, it can't come back
    again = _remove(db, back, people["ben"])
    for name in ("ben", "cleo", "dan"):
        h.deactivate(db, people[name])
    with pytest.raises(Conflict) as failed:
        recycle.restore(db, again.id, actor=root)
    db.rollback()
    assert failed.value.message == blend_vault.NOBODY
    assert db.get(VaultRecycleBin, again.id).state == "trashed"  # type: ignore[union-attr]


def test_a_purged_blend_is_gone(db: Session, app: Any, blend: Blend, people: dict[str, User]) -> None:
    blend_id = blend.id
    entry = _remove(db, blend, people["ana"])
    purged = _api(app, "ana").post(f"{API}/vault/recycle-bin/{entry.id}/purge", json={"confirm": 1})
    assert purged.status_code == 200, purged.text
    # the audit log says that Ana deleted something for good, not that it was a Blend of theirs
    told = db.scalar(select(AuditLog).where(AuditLog.action == "vault.bin.purge"))
    assert told is not None and (told.actor_id, told.target_id) == (people["ana"].id, None)
    db.expire_all()
    assert str(blend_id) in deletions.hidden_subjects(db)["blend"]
    assert _count(db, VaultSnapshot, VaultSnapshot.entity_type == "blend") == 0


def test_moving_one_to_the_bin_through_the_vault_asks_the_blend(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    stranger = h.make_user(db, "eve")
    ids = [str(blend.id)]
    with pytest.raises(Forbidden):
        recycle.trash(db, entity_type="blend", entity_ids=ids, actor=people["ben"])
    with pytest.raises(NotFound):
        recycle.trash(db, entity_type="blend", entity_ids=ids, actor=stranger)
    [entry] = recycle.trash(db, entity_type="blend", entity_ids=ids, actor=people["ana"])
    assert entry.entity_type == "blend" and entry.owner_id == people["ana"].id


def test_a_blend_nobody_can_run_goes_without_the_bin(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    """``members.succeed`` deletes it: there is nobody whose recycle bin it could be in."""
    for name in ("ana", "ben", "cleo", "dan"):
        lh.leaves(db, blend, people[name])
    assert members.succeed(db, blend) is None
    db.commit()
    assert _count(db, VaultRecycleBin) == 0


def test_the_vaults_lists_agree() -> None:
    spec = recycle_entities.ENTITIES["blend"]
    assert spec.skip_tables == blend_vault.SKIP == restore_apply.SPECS["blend"].skip
    assert spec.counted == blend_vault.COUNTED
    assert not spec.copyable and not restore_apply.SPECS["blend"].copyable


# --- collections and the bin ------------------------------------------------------------------------------------------


def test_the_blends_collections_after_a_restore(db: Session, blend: Blend, people: dict[str, User]) -> None:
    ana, ben, cleo = people["ana"], people["ben"], people["cleo"]
    made_id = library.create(db, blend, "curated", actor=ana).collection.id
    gone = library.create(db, blend, "archive", actor=ana).collection
    db.commit()
    entry = _remove(db, blend, ana)
    assert lh.shares(db, made_id) == {}
    collections.delete(db, ana, gone)
    db.commit()
    h.deactivate(db, cleo)
    back = _bring_back(db, entry, ana)
    assert [f.collection.id for f in library.links(db, back.id)] == [made_id]
    assert set(lh.shares(db, made_id)) == {ben.id, people["dan"].id}


def test_a_collection_from_the_bin_is_shared_with_who_is_in_the_blend_now(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    ana, ben, cleo, dan = (people[n] for n in ("ana", "ben", "cleo", "dan"))
    stranger = h.make_user(db, "eve")
    made = library.create(db, blend, "curated", actor=ana).collection
    made_id = made.id
    db.add(CollectionShare(collection_id=made_id, user_id=stranger.id, access="view"))  # Ana's own
    db.commit()
    collections.delete(db, ana, made)
    db.commit()
    lh.leaves(db, blend, ben)
    recycle.restore(db, _entry(db, "collection").id, actor=ana)
    db.commit()
    assert set(lh.shares(db, made_id)) == {cleo.id, dan.id, stranger.id}  # not Ben

    # the Blend is gone meanwhile: the collection is Ana's alone again, but for the share she made herself
    db.expire_all()
    back = db.get(type(made), made_id)
    assert back is not None
    collections.delete(db, ana, back)
    service.delete(db, blend, actor=ana)
    db.commit()
    recycle.restore(db, _entry(db, "collection").id, actor=ana)
    db.commit()
    assert set(lh.shares(db, made_id)) == {stranger.id}
    assert _count(db, BlendCollection) == 0


def test_a_copy_of_a_collection_belongs_to_no_blend(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    ana = people["ana"]
    made = library.create(db, blend, "curated", actor=ana).collection
    db.commit()
    collections.delete(db, ana, made)
    db.commit()
    result = recycle.restore(db, _entry(db, "collection").id, actor=ana, mode="copy")
    db.commit()
    assert lh.shares(db, uuid.UUID(result["restored_as"])) == {}
    assert library.links(db, blend.id) == []


# --- what is written down ---------------------------------------------------------------------------------------------


def test_leaving_and_changing_choices_are_recorded_without_saying_who_did_what(
    db: Session, app: Any, blend: Blend, people: dict[str, User]
) -> None:
    ben, cleo = people["ben"], people["cleo"]
    lh.leaves(db, blend, ben)
    consent.change(db, blend, h.member(db, blend, cleo), consent.Choices(anonymous=True))
    db.commit()
    [left], [changed] = _records(db, "blend_membership"), _records(db, "blend_data")
    assert left.subject["user_id"] == str(ben.id) and changed.subject["user_id"] == str(cleo.id)
    assert (
        set(left.subject) == set(changed.subject) == {"blend_id", "user_id", "before"}
    )  # nothing about what
    assert left.reason == changed.reason and left.actor_id is None and changed.actor_id is None
    rows = _api(app, "root").get(f"{API}/vault/deletion-records").json()["items"]
    assert len(rows) == 2
    for row in rows:
        assert "user_id" not in row["subject"] and row["subject"]["blend_id"] == str(blend.id)
    # the person's own page tells them what backups still hold
    mine = _api(app, "ben").get(f"{API}/vault/privacy").json()
    assert [d["kind"] for d in mine["deletions"]] == ["blend_membership"]
    assert mine["deletions"][0]["text"].startswith(
        "What you shared, voted and wrote in a Blend you left was deleted"
    )
    assert mine["blend_deletion"].startswith(
        "What you shared, voted and wrote in a Blend you leave is deleted"
    )
    assert _api(app, "cleo").get(f"{API}/vault/privacy").json()["deletions"] == []
    # guests have no account to record
    robin = h.guest(db, blend, "Robin")
    members.erase(db, blend, robin)
    signals.send(db, blend, "member_left", member_id=robin.id)
    db.commit()
    assert len(_records(db, "blend_membership")) == 1


# --- a whole server restored ------------------------------------------------------------------------------------------


def _point() -> datetime:
    """When the backup was made: a moment before anything that happens next (a clock tick can be 15 ms long)."""
    return utcnow() - timedelta(seconds=1)


def _photograph(db: Session, blend: Blend) -> dict[str, Any]:
    """The Blend's rows and everyone's consent records as a backup of now holds them."""
    db.commit()
    rows = db.execute(text("SELECT to_jsonb(c.*)::text FROM blend_consents c")).scalars().all()
    return {"blend": rowgraph.capture(db, "blends", [blend.id]), "consents": [json.loads(r) for r in rows]}


def _put_back(db: Session, blend_id: uuid.UUID, photo: dict[str, Any]) -> None:
    """Replace today's rows by the backup's, as restoring the whole database does (it knows no deletion records)."""
    db.commit()
    db.execute(delete(VaultDeletionRecord))
    db.execute(delete(Blend).where(Blend.id == blend_id))
    db.execute(delete(BlendConsent))
    rowgraph.restore(db, photo["blend"], conflicts="fail")
    db.execute(
        text("INSERT INTO blend_consents SELECT r.* FROM "
             "jsonb_populate_recordset(NULL::blend_consents, CAST(:rows AS jsonb)) r"),
        {"rows": json.dumps(photo["consents"])},
    )  # fmt: skip
    db.commit()
    db.expire_all()


def test_a_restored_server_keeps_what_people_decided_since(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, cleo, dan = (people[n] for n in ("ana", "ben", "cleo", "dan"))
    blend_id, point_at = blend.id, _point()
    photo = _photograph(db, blend)
    lh.leaves(db, blend, ben)
    less = consent.Choices(sharing=config.Sharing(history=False, attribution=False))
    consent.change(db, blend, h.member(db, blend, cleo), less)
    db.commit()
    dans_place = h.member(db, blend, dan).id
    _put_back(db, blend_id, photo)
    assert ben.id in lh.active(db, blend_id)  # the old state

    result = deletions.reapply(db, since=point_at)
    assert result["reinserted"] == 2 and result["applied"] == {"blend_membership": 1, "blend_data": 1}
    db.commit()
    dispatched.clear()
    counts = blend_vault.after_recovery(db)
    db.commit()
    db.expire_all()
    back = db.get(Blend, blend_id)
    assert back is not None and counts["blends"] == 1
    assert lh.active(db, blend_id) == {ana.id, cleo.id, dan.id}
    asked = h.member(db, back, cleo)
    assert asked.sharing == {} and asked.anonymous and consent.outdated(back, asked)
    assert all(c.withdrawn_at is not None for c in consent.mine(db, cleo.id, blend_id))
    same = h.member(db, back, dan)
    assert (
        same.id == dans_place and same.sharing == config.Sharing().model_dump()
    )  # changed nothing: as it was
    assert back.dirty_since is not None and back.next_refresh_at is not None
    assert dispatched == []  # planned, not started: the server is in recovery mode
    # they confirm, and that counts
    consent.record(db, back, asked, consent.Choices())
    db.commit()
    assert "asked_again" not in blend_vault.after_recovery(db)
    assert h.member(db, back, cleo).sharing == config.Sharing().model_dump()
    assert deletions.reapply(db, since=point_at)["applied"] == {}  # twice changes nothing


def test_no_guest_comes_back_with_a_restored_server(
    db: Session, app: Any, blend: Blend, people: dict[str, User]
) -> None:
    """Guests were told that what they enter is deleted when they leave or their time is over. Nothing outside the
    database knows who did, so a restored server ends all of them, also who was still there."""
    left, removed, expired, stayed = (lh.guest(db, blend, n) for n in ("Robin", "Sky", "Toni", "Uli"))
    ids = [m.id for m in (left, removed, expired, stayed)]
    ended = h.member(db, blend, people["ben"]).id  # not a guest: stays
    blend_id, point_at = blend.id, _point()
    photo = _photograph(db, blend)
    members.erase(db, blend, left)
    members.erase(db, blend, removed, status="removed")
    db.execute(update(BlendGuest).where(BlendGuest.member_id == expired.id).values(expires_at=point_at))
    db.commit()
    assert tick.run(only="guests.expire") == {"guests.expire": 1}
    _put_back(db, blend_id, photo)
    assert (
        _count(db, BlendGuest) == 4 and _count(db, BlendFeedback) == 8 and _count(db, BlendNote) == 4
    )  # the old state

    deletions.reapply(db, since=point_at)
    counts = blend_vault.after_recovery(db)
    revoked = recovery_instance._revoke(db, keep=True)  # also when other keys are kept
    db.commit()
    db.expire_all()
    assert (
        counts["guests"] == 4 and revoked["blend_invitations"] == 5
    )  # four guest links and the open one for people
    rows = {m.id: m for m in db.scalars(select(BlendMember).where(BlendMember.kind == "guest"))}
    assert set(rows) == set(ids)
    assert all((m.status, m.sharing, m.consented_at) == ("left", {}, None) for m in rows.values())
    # their names, tokens and entries, their votes and ratings, and what they wrote
    assert _count(db, BlendGuest) == 0 and _count(db, BlendNote) == 0
    for model in (BlendFeedback, BlendNote, BlendExclusion):
        assert _count(db, model, model.member_id.in_(ids)) == 0
    assert _count(db, BlendFeedback) == 4 and db.get(BlendMember, ended).status == "active"  # type: ignore[union-attr]
    usable = BlendInvitation.revoked_at.is_(None)
    assert (
        _count(db, BlendInvitation, usable) == 0
        and _count(db, BlendInvitation, BlendInvitation.for_guests) == 4
    )
    back = db.get(Blend, blend_id)
    assert back is not None and "leave" in back.dirty_reasons  # the next playlist is made without them
    shown = _api(app, "ana").get(f"{API}/blends/{blend_id}").text
    assert not any(name in shown for name in ("Robin", "Sky", "Toni", "Uli"))
    assert "guests" not in blend_vault.after_recovery(db)  # twice changes nothing


def test_guests_a_restored_server_brought_back_leave_their_own_way(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    """Guests who entered music, rated and voted (Sky without a name: that vote waited for the tick) are ended as when
    they leave: their votes go and the Rewind no longer counts Robin's. Nothing is queued in recovery mode."""
    robin, sky, _ = _guests_who_took_part(db, blend)
    blend_id, ids = blend.id, {str(robin.id), str(sky.id)}
    photo = _photograph(db, blend)
    _put_back(db, blend_id, photo)
    dispatched.clear()
    counts = blend_vault.after_recovery(db)
    db.commit()
    db.expire_all()
    assert counts["guests"] == 2 and dispatched == []
    assert (_count(db, BlendGuest), _count(db, BlendFeedback)) == (0, 4)
    recap = db.scalar(select(BlendRecap).where(BlendRecap.blend_id == blend_id))
    assert recap is not None and not any(i in json.dumps(recap.data) for i in ids)
    back = db.get(Blend, blend_id)
    assert back is not None and "leave" in back.dirty_reasons and back.next_refresh_at is not None


def test_someone_who_came_back_stays(db: Session, blend: Blend, people: dict[str, User]) -> None:
    """They left and joined again; the backup is from after that."""
    ben = people["ben"]
    lh.leaves(db, blend, ben)
    h.join(db, blend, ben)
    photo = _photograph(db, blend)
    blend_id, since = blend.id, utcnow() - timedelta(days=1)
    _put_back(db, blend_id, photo)
    deletions.reapply(db, since=since)
    blend_vault.after_recovery(db)
    db.commit()
    assert ben.id in lh.active(db, blend_id)
    back = db.get(Blend, blend_id)
    assert back is not None and h.member(db, back, ben).sharing == config.Sharing().model_dump()


def test_a_deleted_owner_after_a_restore(db: Session, blend: Blend, people: dict[str, User]) -> None:
    """The account is deleted again; the Blend it owned then, and its collections, go to someone who is in it."""
    ana, ben = people["ana"], people["ben"]
    made_id = library.create(db, blend, "curated", actor=ana).collection.id
    db.commit()
    ana_id, blend_id, since = ana.id, blend.id, _point()
    deletions.user_deleted(db, ana, actor_id=people["root"].id)
    db.commit()
    deletions.reapply(db, since=since)
    blend_vault.after_recovery(db)
    db.commit()
    db.expire_all()
    assert db.get(User, ana_id) is None
    back = db.get(Blend, blend_id)
    assert back is not None
    owner = library.owner_of(db, back)
    assert owner is not None and owner[1].id == ben.id
    [link] = library.links(db, blend_id)
    assert link.collection.id == made_id and link.collection.owner_id == ben.id


def test_a_deleted_account_after_a_restore(db: Session, blend: Blend, people: dict[str, User]) -> None:
    """``accounts.delete_user`` writes one record, and that is enough for every Blend the person was in."""
    ben, blend_id = people["ben"], blend.id
    ben_id = ben.id
    photo, since = _photograph(db, blend), _point()
    for member in db.scalars(
        select(BlendMember).where(BlendMember.user_id == ben_id)
    ):  # as builder BS ends it
        members.erase(db, blend, member)
    accounts.delete_user(db, ben, actor=people["root"])
    db.commit()
    db.add(User(id=ben_id, username="ben", display_name="Ben", password_hash="x"))
    db.commit()
    _put_back(db, blend_id, photo)
    deletions.reapply(db, since=since)
    blend_vault.after_recovery(db)
    db.commit()
    assert lh.active(db, blend_id) == {people[n].id for n in ("ana", "cleo", "dan")}
    assert db.get(User, ben_id) is None


def test_a_purged_blend_is_deleted_again(db: Session, blend: Blend, people: dict[str, User]) -> None:
    ana, ben = people["ana"], people["ben"]
    h.keep(db, blend, ben)
    made_id = library.create(db, blend, "curated", actor=ana).collection.id
    db.commit()
    blend_id, since = blend.id, _point()
    deletions.record(db, kind="entity_purge", subject={"entity_type": "blend", "entity_id": str(blend_id)},
                     actor_id=ana.id)  # fmt: skip
    db.commit()
    assert deletions.reapply(db, since=since)["applied"] == {"entity_purge": 1}
    db.commit()
    db.expire_all()
    assert db.get(Blend, blend_id) is None
    assert lh.shares(db, made_id) == {}  # Ana keeps the collection, the others' access ended
    assert db.scalar(select(Playlist.kind).where(Playlist.owner_id == ben.id)) == "custom"
    assert all(c.withdrawn_at is not None for c in consent.mine(db, ben.id, blend_id))


def test_deleted_history_takes_what_blends_made_of_it(
    db: Session, blend: Blend, people: dict[str, User]
) -> None:
    ben, cleo = people["ben"], people["cleo"]
    ana = h.member(db, blend, people["ana"]).id
    for user, days in ((ben, 40), (ben, 1), (cleo, 40)):
        db.add(BlendInfluence(
            blend_id=blend.id, listener_id=h.member(db, blend, user).id, introducer_ids=[ana], kind="first_play",
            certainty="confirmed", subject_key=f"t:{uuid.uuid4()}",
            occurred_on=(utcnow() - timedelta(days=days)).date(),
        ))  # fmt: skip
    db.commit()
    since = utcnow() - timedelta(days=7)
    deletions.history_deleted(db, ben, since=since, actor_id=ben.id)
    db.commit()
    deletions.reapply(db, since=since)
    assert _count(db, BlendInfluence) == 2  # the older one isn't part of what Ben deleted
    deletions.history_deleted(db, ben, since=None, actor_id=ben.id)
    db.commit()
    deletions.reapply(db, since=since)
    assert _count(db, BlendInfluence) == 1  # Cleo's


def test_links_and_guests_end_with_the_other_credentials(db: Session, blend: Blend) -> None:
    h.guest(db, blend, "Robin")
    db.add(BlendInvitation(blend_id=blend.id, token_hash=b"u" * 32, expires_at=utcnow() + timedelta(days=7),
                           accepted_at=utcnow()))  # fmt: skip
    db.commit()
    counts = recovery_instance._revoke(db, keep=True)  # also when other keys are kept
    db.commit()
    # the Blend's open link, and the one that was used already: a link can work more than once
    assert (counts["blend_invitations"], counts["blend_guests"]) == (2, 1)
    assert _count(db, BlendInvitation, BlendInvitation.revoked_at.is_(None)) == 0
    assert tick.run(only="guests.expire") == {"guests.expire": 1}
    db.expire_all()
    assert db.scalar(select(BlendMember.status).where(BlendMember.kind == "guest")) == "left"
