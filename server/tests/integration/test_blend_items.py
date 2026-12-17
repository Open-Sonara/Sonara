"""Sonara Blend (Phase 42): a Blend's tracks as one person may see them (decisions §5.2, BP19): restrictions, outside
recordings, what can't be played, and names beside tracks with everyone's switches as they are now."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendCurated, BlendSuggestion, User
from sonara.services.blend import items, naming, reasons
from sonara.services.blend.items import EntryRow
from tests import blend_helpers as h


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def trio(db: Session) -> tuple[Blend, User, User, User]:
    ana, ben, cleo = (h.make_user(db, name) for name in ("ana", "ben", "cleo"))
    return h.make_blend(db, ana, ben, cleo), ana, ben, cleo


def _rows(snapshot: Any, db: Session) -> list[EntryRow]:
    from sqlalchemy import select

    from sonara.models import BlendEntry

    return [EntryRow.of(e) for e in db.scalars(
        select(BlendEntry).where(BlendEntry.snapshot_id == snapshot.id).order_by(BlendEntry.position))]  # fmt: skip


def _names(found: items.Resolved) -> list[str]:
    return [i.track.title if i.track is not None else i.reference["title"] for i in found.items]


def test_what_a_playlist_holds(db: Session, trio: Any) -> None:
    blend, ana, ben, _ = trio
    local = h.song(db, "Local", file=True)
    remote = h.song(db, "Remote", remote=True)
    gone = h.song(db, "Gone", available=False)
    outside = h.make_external(db, "Outside", ["Someone"])
    here_now = h.make_external(db, "Came home", ["Someone"])
    here_now.local_track_id = local.id
    me = h.member(db, blend, ben)
    snapshot = h.snapshot(db, blend, [
        h.entry(local, "member_favorite", members=[me]), h.entry(remote, "shared_favorite", members=[me]),
        h.entry(gone), h.entry(outside, "discovery"), h.entry(here_now, "discovery", pinned=True),
        h.entry("t:00000000-0000-4000-8000-000000000000", title="Deleted", artist="Nobody", section="curated")])  # fmt: skip
    found = items.resolve(db, ana, blend, _rows(snapshot, db))
    assert [(name, i.availability, i.playable) for name, i in zip(_names(found), found.items, strict=True)] == [
        ("Local", "local", True), ("Remote", "remote", True), ("Gone", "unavailable", False),
        ("Outside", "external", False), ("Local", "local", True), ("Deleted", "unavailable", False)]  # fmt: skip
    assert found.hidden == found.skipped == 0 and found.warnings == []
    first, last = found.items[0].out(), found.items[5].out()
    assert first["reason"]["text"] == "One of Ben's favorites" and first["track"]["id"] == str(local.id)
    assert (
        first["availability"] == {"code": "local", "label": "In your library"} and first["reference"] is None
    )
    assert last["track"] is None and last["reference"]["title"] == "Deleted" and last["section"] == "curated"
    assert found.items[4].out()["pinned"] is True
    only = items.resolve(db, ana, blend, _rows(snapshot, db), unavailable="skip")
    assert _names(only) == ["Local", "Remote", "Local"] and only.skipped == 3


def test_a_restricted_person_sees_fewer_tracks_and_learns_no_titles(db: Session, trio: Any) -> None:
    blend, ana, *_ = trio
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.join(db, blend, kid)
    clean, rude = h.song(db, "Clean", artist="Ada"), h.song(db, "Rude", artist="Bad", explicit=True)
    outside = h.make_external(db, "Rude outside", ["Bad"])
    outside.explicit = True
    fine = h.make_external(db, "Fine outside", ["Good"])
    deleted = "t:00000000-0000-4000-8000-000000000000"
    snapshot = h.snapshot(db, blend, [
        h.entry(clean, "similar_artist", members=[h.member(db, blend, ana)],
                seed={"kind": "track", "id": str(rude.id), "label": "Rude"}),
        h.entry(rude), h.entry(outside), h.entry(fine), h.entry(deleted, title="Deleted")])  # fmt: skip
    rows = _rows(snapshot, db)
    found = items.resolve(db, kid, blend, rows)
    assert _names(found) == ["Clean", "Fine outside"] and found.hidden == 3
    assert [w["code"] for w in found.warnings] == ["restricted_hidden"]
    assert "Rude" not in str([i.out() for i in found.items]) and "Deleted" not in str(
        [i.out() for i in found.items]
    )
    assert found.items[0].reason is not None and found.items[0].reason.text == "Similar to music Ana likes"
    everything = items.resolve(db, ana, blend, rows)
    assert len(everything.items) == 5 and everything.hidden == 0
    assert items.resolve_one(db, kid, blend, rows[1]) is None
    one = items.resolve_one(db, ana, blend, rows[1])
    assert one is not None and one.track is not None


def test_names_follow_the_switches_at_once(db: Session, trio: Any) -> None:
    blend, ana, ben, cleo = trio
    dee, eve = h.make_user(db, "dee"), h.make_user(db, "eve")
    for person in (dee, eve):
        h.join(db, blend, person)
    track = h.song(db, "One")
    ids = [h.member(db, blend, p) for p in (ben, cleo, dee)]
    rows = _rows(h.snapshot(db, blend, [h.entry(track, "shared_favorite", members=ids)]), db)

    def text(viewer: User) -> str:
        item = items.resolve_one(db, viewer, blend, rows[0])
        assert item is not None and item.reason is not None
        return item.reason.text

    assert text(ana) == "Ben, Cleo and Dee like this" and text(ben) == "You, Cleo and Dee like this"
    h.share(db, blend, cleo, attribution=False)
    # only one isn't named: saying "one participant" would name them, so nobody is mentioned
    assert text(ana) == reasons.GENERIC and text(ben) == "One of your favorites"
    assert text(cleo) == "Ben, you and Dee like this".replace("Ben, you", "You, Ben")
    h.share(db, blend, eve, anonymous=True)
    assert text(ana) == "Ben, Dee and one participant like this"
    h.share(db, blend, ben, tracks=False)  # the playlist still holds the track until it's made again
    assert text(ana) == "Dee and one participant like this"
    h.leave(db, blend, dee)
    assert text(ana) == "One participant and a former participant like this"
    h.leave(db, blend, cleo)
    assert text(ana) == reasons.GENERIC  # only Eve is left unnamed now


def test_people_as_the_viewer_may_see_them(db: Session, trio: Any) -> None:
    blend, ana, ben, cleo = trio
    h.share(db, blend, ben, anonymous=True)
    h.share(db, blend, cleo, attribution=False)
    gwen = h.guest(db, blend, "Gwen")
    vic = h.make_user(db, "vic")
    h.join(db, blend, vic, role="viewer")
    seen = {p.kind + p.role: p for p in naming.people(db, blend, ana).present.values()}
    assert seen["userowner"].you and seen["guestguest"].name == "Gwen" and seen["userviewer"].listed == "Vic"
    by_id = naming.people(db, blend, ana).present
    ben_id, cleo_id = h.member(db, blend, ben).id, h.member(db, blend, cleo).id
    assert (by_id[ben_id].name, by_id[ben_id].listed) == (None, None)  # not even in the list of participants
    assert (by_id[cleo_id].name, by_id[cleo_id].listed) == (None, "Cleo")  # in the list, not beside tracks
    people = naming.people(db, blend, ana)
    assert (people.contributing, people.unnamed, people.guarded) == (4, 2, False)
    assert naming.people(db, blend, viewer_member_id=gwen.id).present[gwen.id].you
    assert naming.people(db, blend, cleo).unnamed == 1 and naming.people(db, blend, cleo).guarded
    nobody = naming.people(db, blend, ana, names=False)  # API keys, exports
    assert not any(p.you or p.name or p.listed for p in nobody.present.values())
    h.leave(db, blend, ben)
    assert naming.people(db, blend, ana).unnamed_former == {ben_id}


def test_added_and_suggested_tracks_say_by_whom(db: Session, trio: Any) -> None:
    blend, ana, ben, cleo = trio
    track = h.song(db, "One")
    key, me = f"t:{track.id}", h.member(db, blend, ben)
    added = BlendCurated(blend_id=blend.id, recording_key=key, member_id=me.id, kind="added", title="One")
    pinned = BlendCurated(
        blend_id=blend.id, recording_key=f"{key}", member_id=me.id, kind="pinned", hide_name=True
    )
    suggested = BlendSuggestion(blend_id=blend.id, recording_key=key, member_id=h.member(db, blend, cleo).id)
    for row in (added, pinned, suggested):
        row.hide_name = bool(row.hide_name)
    found = items.resolve(
        db, ana, blend, [EntryRow.of(r, votes=n) for n, r in enumerate((added, pinned, suggested))]
    )
    assert [i.reason.text for i in found.items] == [
        "Added by Ben",
        "Pinned by a participant",
        "Suggested by Cleo",
    ]
    assert [i.data["votes"] for i in found.items] == [0, 1, 2]


def test_long_lists_take_few_queries(db: Session, trio: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, ana, ben, _ = trio
    me = h.member(db, blend, ben)
    monkeypatch.setattr(items, "BATCH", 10)
    tracks = [h.make_track(db, f"T{n}") for n in range(25)]
    rows = _rows(h.snapshot(db, blend, [h.entry(t, "member_favorite", members=[me]) for t in tracks]), db)
    counted = {}
    for size in (5, 25):
        db.expire_all()
        _ = (ana.id, ana.permission_codes, blend.id)
        queries: list[str] = []

        def count(conn: Any, cursor: Any, statement: str, *rest: Any, _seen: list[str] = queries) -> None:
            _seen.append(statement)

        event.listen(db.get_bind(), "before_cursor_execute", count)
        try:
            found = items.resolve(db, ana, blend, rows[:size])
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", count)
        assert _names(found) == [f"T{n}" for n in range(size)]
        counted[size] = len(queries)
    assert counted[25] <= 3 * counted[5]  # by the batch, never by the track
    assert items.resolve(db, ana, blend, []).items == []
