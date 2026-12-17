"""Sonara Blend (Phase 42) when a recording or artist gets another name: duplicates that are merged, music that arrives,
tracks deleted for good. A veto wins every merge; nobody's word gets lost or counted twice."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendChallenge,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendExclusion,
    BlendFeedback,
    BlendInfluence,
    BlendLedgerEntry,
    BlendNote,
    BlendRecap,
    BlendSnapshot,
    BlendSuggestion,
    Track,
    User,
)
from sonara.services.blend import items, merges
from sonara.services.blend.items import EntryRow
from sonara.services.library import duplicates
from tests import blend_helpers as h
from tests import blend_library_helpers as lh

pytestmark = pytest.mark.integration


@pytest.fixture
def two(db: Session) -> dict[str, Any]:
    """A Blend of Ana and Ben, and two tracks that turn out to be the same recording."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    copy, keep = h.song(db, "Mirage (copy)"), h.song(db, "Mirage")
    return {"blend": blend, "ana": ana, "ben": ben, "copy": copy, "keep": keep,
            "a": h.member(db, blend, ana).id, "b": h.member(db, blend, ben).id}  # fmt: skip


def _row(model: Any, blend: Blend, track: Track, **values: Any) -> Any:
    row = model(blend_id=blend.id, recording_key=lh.key_of(track), **values)
    if hasattr(row, "track_id"):
        row.track_id, row.title = track.id, track.title
    return row


def _all(db: Session, model: Any, *order: Any) -> list[Any]:
    return list(db.scalars(select(model).order_by(*order).execution_options(populate_existing=True)))


def _merge(db: Session, two: dict[str, Any]) -> str:
    duplicates.merge_track_into(db, two["copy"].id, two["keep"].id)
    db.commit()
    return lh.key_of(two["keep"])


def test_votes_after_a_merge(db: Session, two: dict[str, Any]) -> None:
    blend, copy, keep, a, b = two["blend"], two["copy"], two["keep"], two["a"], two["b"]
    now = utcnow()
    db.add_all([
        _row(BlendFeedback, blend, copy, member_id=a, aspect="veto", value="veto", anonymous=True),
        _row(BlendFeedback, blend, keep, member_id=a, aspect="reaction", value="like", updated_at=now),
        _row(BlendFeedback, blend, copy, member_id=a, aspect="reaction", value="dislike",
             updated_at=now - timedelta(days=3)),
        _row(BlendFeedback, blend, copy, member_id=b, aspect="reaction", value="love", updated_at=now),
        _row(BlendFeedback, blend, keep, member_id=b, aspect="reaction", value="skip",
             updated_at=now - timedelta(days=3)),
    ])  # fmt: skip
    db.commit()
    key = _merge(db, two)
    rows = {(r.member_id, r.aspect): r for r in _all(db, BlendFeedback)}
    assert {r.recording_key for r in rows.values()} == {key} and {r.track_id for r in rows.values()} == {
        keep.id
    }
    assert {k: r.value for k, r in rows.items()} == {
        (a, "veto"): "veto", (a, "reaction"): "like", (b, "reaction"): "love"}  # fmt: skip
    assert rows[a, "veto"].anonymous  # as they asked


def test_what_stays_out_stays_out(db: Session, two: dict[str, Any]) -> None:
    blend, copy, keep = two["blend"], two["copy"], two["keep"]
    soon = date.today() + timedelta(days=3)

    def rule(track: Track, until: date | None, member: uuid.UUID | None) -> BlendExclusion:
        return BlendExclusion(blend_id=blend.id, member_id=member, kind="recording", ref_id=track.id,
                              ref_key=lh.key_of(track), until=until)  # fmt: skip

    db.add_all([rule(copy, None, None), rule(keep, soon, None), rule(copy, soon, two["b"]),
                _row(BlendDiscovery, blend, copy, status="rejected"),
                _row(BlendDiscovery, blend, keep, status="available")])  # fmt: skip
    db.commit()
    key = _merge(db, two)
    rules = {r.member_id: r for r in _all(db, BlendExclusion)}
    assert len(rules) == 2 and {r.ref_key for r in rules.values()} == {key}
    assert rules[None].until is None and rules[two["b"]].until == soon
    assert rules[two["b"]].ref_id == keep.id
    assert [(d.recording_key, d.status) for d in _all(db, BlendDiscovery)] == [(key, "rejected")]


def test_playlists_notes_and_the_rest(db: Session, two: dict[str, Any]) -> None:
    blend, copy, keep, a, b = two["blend"], two["copy"], two["keep"], two["a"], two["b"]
    middle = h.song(db, "Middle")
    h.snapshot(db, blend, [h.entry(copy)])
    now = h.snapshot(db, blend, [h.entry(copy), h.entry(middle), h.entry(keep, pinned=True)])
    old, new = lh.key_of(copy), lh.key_of(keep)
    db.add_all([
        _row(BlendCurated, blend, copy, kind="pinned", member_id=a),
        _row(BlendCurated, blend, keep, kind="added", position=1, member_id=b),
        _row(BlendSuggestion, blend, copy, member_id=a, status="pending"),
        _row(BlendSuggestion, blend, keep, member_id=b, status="pending"),
        _row(BlendSuggestion, blend, middle, member_id=b, kind="version", replaces_key=old),
        BlendNote(blend_id=blend.id, member_id=a, recording_key=old, text="One"),
        BlendNote(blend_id=blend.id, member_id=a, recording_key=new, text="Two"),
        BlendNote(blend_id=blend.id, member_id=b, recording_key=old, text="Ben's"),
        BlendLedgerEntry(blend_id=blend.id, kind="shared_favorite", subject_key=old),
        BlendLedgerEntry(blend_id=blend.id, kind="shared_favorite", subject_key=new),
        BlendInfluence(blend_id=blend.id, listener_id=a, kind="first_play", certainty="confirmed", subject_key=old,
                       recording_key=old, track_id=copy.id, occurred_on=date.today()),
        BlendInfluence(blend_id=blend.id, listener_id=a, kind="first_play", certainty="inferred", subject_key=new,
                       recording_key=new, track_id=keep.id, occurred_on=date.today()),
        BlendChallenge(blend_id=blend.id, kind="who_added", title="Who?", questions=[{"key": old}]),
    ])  # fmt: skip
    db.commit()
    key = _merge(db, two)
    entries = [e for e in _all(db, BlendEntry, BlendEntry.position) if e.snapshot_id == now.id]
    assert [(e.recording_key, e.pinned) for e in entries] == [(key, True), (lh.key_of(middle), False)]
    assert len(_all(db, BlendSnapshot)) == 2 and all(e.track_id != copy.id for e in _all(db, BlendEntry))
    assert [(c.recording_key, c.kind) for c in _all(db, BlendCurated)] == [(key, "pinned")]
    open_ = [s for s in _all(db, BlendSuggestion) if s.recording_key == key]
    assert len(open_) == 1 and {s.replaces_key for s in _all(db, BlendSuggestion)} == {None, key}
    assert {n.member_id: n.text for n in _all(db, BlendNote)} == {a: "Two\nOne", b: "Ben's"}
    assert [r.subject_key for r in _all(db, BlendLedgerEntry) if r.kind == "shared_favorite"] == [key]
    assert [(i.certainty, i.subject_key) for i in _all(db, BlendInfluence)] == [("confirmed", key)]
    assert _all(db, BlendChallenge)[0].questions == [{"key": key}]


def test_recaps_and_challenges_after_a_merge(db: Session, two: dict[str, Any]) -> None:
    """They hold plain ids, also as the keys of an object, and what was counted for both is put together."""
    from sonara.services.metadata import genres

    blend, a, b = two["blend"], str(two["a"]), str(two["b"])
    copy, keep, other = str(two["copy"].id), str(two["keep"].id), str(h.song(db, "Other").id)
    gone, stays = h.genre(db, "Desert Rokk"), h.genre(db, "Desert Rock")
    facts = {"artists": [], "album": None}
    db.add_all([
        BlendRecap(blend_id=blend.id, kind="month", period_key="2027-01", data={
            "members": {a: {"plays": 9, "tracks": {copy: 3, other: 4, keep: 2}}, b: {"plays": 1, "tracks": {copy: 1}}},
            "tracks": {copy: {**facts, "genres": [str(gone.id), str(stays.id)]}, keep: {**facts, "genres": []}},
            "discovered": sorted([copy, keep, other]), "likes": {keep: [b], copy: [a, b]},
            "forgotten": [{"track": copy, "members": [a, b], "plays": 7}]}),
        BlendChallenge(blend_id=blend.id, kind="shared_favorite", title="Which?", questions=[
            {"kind": "shared_favorite", "members": [a, b], "answer": 1, "track": copy,
             "choices": [{"track": other}, {"track": copy}]}]),
        BlendChallenge(blend_id=blend.id, kind="explore_genre", title="Listen",
                       config={"target": 10, "genre_id": str(gone.id), "member_id": a}),
        BlendLedgerEntry(blend_id=blend.id, kind="shared_genre", subject_key=str(gone.id), data={"members": [a, b]}),
        BlendLedgerEntry(blend_id=blend.id, kind="taste_shift", subject_key=a, period_key="2027-01",
                         data={"genres": {"distance": 0.5, "changes": [[str(gone.id), 0.1, 0.4]]}}),
    ])  # fmt: skip
    db.commit()
    _merge(db, two)
    genres.merge_genres(db, stays, [gone.id])
    db.commit()
    genre = str(stays.id)
    data = _all(db, BlendRecap)[0].data
    assert data["members"] == {
        a: {"plays": 9, "tracks": {keep: 5, other: 4}},
        b: {"plays": 1, "tracks": {keep: 1}},
    }
    assert data["tracks"] == {keep: {**facts, "genres": [genre]}}
    assert set(data["discovered"]) == {keep, other} and len(data["discovered"]) == 2
    assert {k: set(v) for k, v in data["likes"].items()} == {keep: {a, b}}
    assert data["forgotten"] == [{"track": keep, "members": [a, b], "plays": 7}]
    which, listen = sorted(_all(db, BlendChallenge), key=lambda c: c.kind, reverse=True)
    assert which.questions[0]["track"] == keep and which.questions[0]["answer"] == 1
    assert which.questions[0]["choices"] == [{"track": other}, {"track": keep}]
    assert listen.config == {"target": 10, "genre_id": genre, "member_id": a}
    notes = {r.kind: r for r in _all(db, BlendLedgerEntry)}
    assert notes["shared_genre"].subject_key == genre  # not "a genre you share now" once more
    assert notes["taste_shift"].data["genres"]["changes"] == [[genre, 0.1, 0.4]]


def test_merged_artists(db: Session, two: dict[str, Any]) -> None:
    blend, ana = two["blend"], two["ana"]
    from sonara.services.metadata import editor

    admin = h.make_user(db, "root", role="admin")
    gone, stays = h.make_artist(db, "Desert Light"), h.make_artist(db, "Desert Lights")
    blend.rules = {**(blend.rules or {}), "content": {"artists_exclude": [str(gone.id)]}}

    def rule(artist: Any, until: date | None) -> BlendExclusion:
        return BlendExclusion(blend_id=blend.id, member_id=None, kind="artist", ref_id=artist.id,
                              ref_key=f"artist:{artist.id}", until=until)  # fmt: skip

    db.add_all([rule(gone, None), rule(stays, date.today())])
    db.commit()
    stays_id = stays.id
    editor.merge_artists(db, admin, stays, [gone.id])
    db.commit()
    rules = _all(db, BlendExclusion)
    assert [(r.ref_id, r.ref_key, r.until) for r in rules] == [(stays_id, f"artist:{stays_id}", None)]
    db.refresh(blend)
    assert blend.rules["content"]["artists_exclude"] == [str(stays_id)] and ana.id


def test_merged_genres_and_songs(db: Session, two: dict[str, Any]) -> None:
    from sonara.services.metadata import genres
    from sonara.services.versions import service as versions

    blend, admin = two["blend"], h.make_user(db, "root", role="admin")
    gone, stays = h.genre(db, "Desert Rokk"), h.genre(db, "Desert Rock")
    song, same = h.work(db, "Mirage"), h.work(db, "Mirage (song)")
    blend.rules = {**(blend.rules or {}), "content": {"genres": {"include": [], "exclude": [str(gone.id)]}}}
    db.add_all([
        BlendExclusion(blend_id=blend.id, member_id=two["a"], kind=kind, ref_id=row.id, ref_key=f"{kind}:{row.id}")
        for kind, row in (("genre", gone), ("work", song))
    ])  # fmt: skip
    db.commit()
    wanted = {"genre": stays.id, "work": same.id}
    genres.merge_genres(db, stays, [gone.id])
    versions.merge_compositions(db, admin, song, same)
    db.commit()
    assert {r.kind: r.ref_id for r in _all(db, BlendExclusion)} == wanted
    assert {r.ref_key for r in _all(db, BlendExclusion)} == {f"{k}:{v}" for k, v in wanted.items()}
    db.refresh(blend)
    assert blend.rules["content"]["genres"]["exclude"] == [str(wanted["genre"])]


def test_arriving_music_keeps_where_it_came_from(db: Session, two: dict[str, Any]) -> None:
    blend, outside = two["blend"], lh.new_recording(db, "Mirage")
    lh.discovery(db, blend, outside)
    h.snapshot(db, blend, [h.entry(outside, "discovery")])
    db.add(BlendLedgerEntry(blend_id=blend.id, kind="shared_favorite", subject_key=f"x:{outside.id}"))
    merges.arrived(db, outside.id, two["keep"].id)
    db.commit()
    # milestones count these, and voting knows both keys: it stays the one row it is
    noted = [r.subject_key for r in _all(db, BlendLedgerEntry) if r.kind == "shared_favorite"]
    assert noted == [f"x:{outside.id}"]
    entry = _all(db, BlendEntry)[0]
    assert entry.recording_key == lh.key_of(two["keep"]) and entry.external_recording_id == outside.id
    assert entry.track_id == two["keep"].id


def test_tracks_deleted_for_good_stay_by_name(db: Session, two: dict[str, Any]) -> None:
    """What was stored without its text gets it before the track goes; a restricted person still isn't told it."""
    from sonara.services.vault import recycle_purge

    blend, ben, keep = two["blend"], two["ben"], two["keep"]
    made = h.snapshot(db, blend, [h.entry(keep)])
    entry = _all(db, BlendEntry)[0]
    entry.title = entry.artist = None
    lh.discovery(db, blend, keep)
    db.commit()
    recycle_purge.fill_snapshots(db, [keep.id])
    db.delete(keep)
    db.commit()
    entry = _all(db, BlendEntry)[0]
    assert (entry.title, entry.artist, entry.snapshot_id) == ("Mirage", "Artist", made.id)

    def seen(user: User) -> items.Resolved:
        return items.resolve(db, user, blend, [EntryRow.of(entry)])

    shown = seen(ben).items[0]
    assert shown.reference is not None and shown.reference["title"] == "Mirage" and not shown.playable
    ben.restrictions = {"hide_explicit": True}
    db.commit()
    assert seen(ben).items == [] and seen(ben).hidden == 1
