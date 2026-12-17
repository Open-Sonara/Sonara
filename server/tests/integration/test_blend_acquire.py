"""Sonara Blend (Phase 42), getting music a Blend found: asking as oneself with one's own permission and limits, one
request whoever asks, the watchlist and its mode, what happens when music arrives or can't be played anymore, failures
(no authorized source, a download that fails, a limit that is reached), and other versions of something missing."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendDiscovery,
    BlendLedgerEntry,
    Collection,
    CollectionHistory,
    DownloadJob,
    FlowExecution,
    MissingRecording,
    Notification,
    Track,
    WishlistItem,
)
from sonara.providers.acquisition.base import AcquisitionError
from sonara.services.blend import acquire, library, signals, tick
from sonara.services.collections import acquire as collection_acquire
from sonara.services.collections import missing as collection_missing
from sonara.services.flow.entities import ENTITIES
from tests import blend_helpers as h
from tests import blend_library_helpers as lh
from tests.helpers import ApiClient, login
from tests.integration.fakes import CHANNEL, FakeProvider, grant, run_jobs
from tests.integration.flow_helpers import create, drain, execution, graph, node, steps

pytestmark = pytest.mark.integration

BLENDS = "/api/v1/blends"
CHANNEL_URL = "https://www.youtube.com/channel/" + CHANNEL


@pytest.fixture
def lib(setup: dict[str, Any], app: Any, db: Session) -> dict[str, Any]:
    """Lea and Max may request music, Sam may not. Two Blends found the same recording."""
    admin: ApiClient = setup["admin"]
    grant(admin, "channel", CHANNEL_URL)
    lh.collections_settings(db, min_free_space_gb=0, monitoring_enabled=True)
    lea, maxi = (h.make_user(db, n, role="library_manager") for n in ("lea", "max"))
    sam = h.make_user(db, "sam")
    blend = h.make_blend(db, lea, sam, name="Duo")
    other = h.make_blend(db, maxi, sam, name="Other")
    mirage = lh.new_recording(db, "Mirage", isrc="USRC17607839")
    return {
        **setup, "lea": lea, "max": maxi, "sam": sam, "blend": blend, "other": other, "mirage": mirage,
        "found": lh.discovery(db, blend, mirage), "found_too": lh.discovery(db, other, mirage),
        "api": {n: login(TestClient(app), n, h.PASSWORD) for n in ("lea", "max", "sam")},
    }  # fmt: skip


def _source(fake: FakeProvider, vid: str = "mirageVid01", title: str = "Mirage", **kw: Any) -> None:
    fake.add(vid, f"Desert Lights - {title} (Official Audio)", uploader="Desert Lights", **kw)
    fake.search_results.setdefault(f"desert lights {title.lower()}", []).append(vid)


def _count(db: Session, model: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


def _status(db: Session, row: BlendDiscovery) -> str:
    return str(db.scalar(select(BlendDiscovery.status).where(BlendDiscovery.id == row.id)))


# --- asking -----------------------------------------------------------------------------------------------------------


def test_two_blends_wanting_one_recording_make_one_request(
    lib: dict[str, Any], db: Session, fake: FakeProvider
) -> None:
    _source(fake)
    first = acquire.request(db, lib["blend"], lib["found"], lib["lea"])
    db.commit()
    second = acquire.request(db, lib["other"], lib["found_too"], lib["max"])
    db.commit()
    assert first.state == "requested" and first.id is not None
    # someone else's download: that it's on its way, not whose or which
    assert second.state == "already_requested" and second.id is None
    assert _count(db, MissingRecording) == 1 and _count(db, DownloadJob) == 1
    job = db.scalar(select(DownloadJob))
    assert job is not None and job.requested_by_id == lib["lea"].id and job.automatic is False
    assert _status(db, lib["found"]) == _status(db, lib["found_too"]) == "requested"


def test_asking_twice_makes_one_request(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    """As a workflow that runs twice does: while it's on its way, and once it's there."""
    _source(fake)
    blend, found, lea = lib["blend"], lib["found"], lib["lea"]
    first = acquire.request(db, blend, found, lea)
    db.commit()
    missing = db.scalar(select(MissingRecording))
    assert missing is not None and found.missing_recording_id == missing.id
    again = acquire.request(db, blend, found, lea)
    db.commit()
    assert (first.state, again.state) == ("requested", "already_requested") and first.id == again.id
    run_jobs(db)
    db.expire_all()
    there = acquire.request(db, blend, found, lea)  # imported, and no worker looked yet
    db.commit()
    track = db.scalar(select(Track).where(Track.title == "Mirage"))
    assert track is not None and (there.state, there.id) == ("in_library", track.id)
    assert found.resolved_track_id == track.id and _count(db, DownloadJob) == 1


def test_the_same_recording_from_another_provider(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    """Two entries with one ISRC are one missing recording: each discovery finds it, and the track when it comes."""
    _source(fake)
    third = h.make_blend(db, lib["max"], lib["sam"], name="Third")
    entry = lh.new_recording(db, "Mirage (Remastered)", isrc="USRC17607839")
    twin, beside = lh.discovery(db, third, entry), lh.discovery(db, lib["other"], entry)
    acquire.request(db, lib["blend"], lib["found"], lib["lea"])
    second = acquire.request(db, third, twin, lib["max"])
    db.commit()
    assert (
        second.state == "already_requested" and _count(db, MissingRecording) == _count(db, DownloadJob) == 1
    )
    assert twin.missing_recording_id == lib["found"].missing_recording_id
    ids, pair = [lib["found"].id, twin.id], [lib["found_too"].id, beside.id]
    run_jobs(db)
    db.expire_all()
    acquire.resolve_arrivals(db, imported=True)
    db.commit()
    db.expire_all()
    track = db.scalar(select(Track).where(Track.title == "Mirage"))
    assert track is not None
    rows = [db.get(BlendDiscovery, i) for i in ids]
    assert [(r.status, r.resolved_track_id) for r in rows if r] == [("available", track.id)] * 2
    # one Blend had discovered both entries: that's one discovery now
    both = db.scalars(select(BlendDiscovery).where(BlendDiscovery.id.in_(pair)))
    assert [(r.status, r.recording_key) for r in both] == [("available", f"t:{track.id}")]


def test_without_the_permission_it_goes_on_ones_wishlist(
    lib: dict[str, Any], db: Session, fake: FakeProvider
) -> None:
    _source(fake)
    answer = acquire.request(db, lib["blend"], lib["found"], lib["sam"])
    again = acquire.request(db, lib["blend"], lib["found"], lib["sam"])
    db.commit()
    entry = db.scalar(select(WishlistItem))
    assert entry is not None and entry.user_id == lib["sam"].id
    assert answer.state == again.state == "wishlist" and answer.id == again.id == entry.id
    assert _count(db, DownloadJob) == 0 and _count(db, WishlistItem) == 1
    # nothing was requested, so the others aren't told it was
    assert _status(db, lib["found"]) == "new"


# --- from a workflow --------------------------------------------------------------------------------------------------


def _everyone_likes(db: Session, blend: Blend, row: BlendDiscovery, dispatched: list[Any]) -> None:
    signals.send(db, blend, "discovery_liked", discovery_id=row.id, recording_key=row.recording_key, likes=2,
                 participants=2, state="open")  # fmt: skip
    db.commit()
    drain(dispatched)


def _asked(db: Session, api: ApiClient, workflow: dict[str, Any], node_id: str) -> list[dict[str, Any]]:
    """What the node did in each run of the workflow, the first first."""
    db.expire_all()
    ids = db.scalars(
        select(FlowExecution.id)
        .where(FlowExecution.workflow_id == uuid.UUID(workflow["id"]))
        .order_by(FlowExecution.created_at)
    ).all()
    return [steps(execution(api, str(i)))[node_id] for i in ids]


def test_a_workflow_that_runs_twice_asks_once(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    """Lea's workflow asks for a discovery each time everyone likes it: the second run asks nothing again."""
    _source(fake)
    blend, found, api = lib["blend"], lib["found"], lib["api"]["lea"]
    flow = create(api, graph([node("start", "trigger.blend.discovery_liked"),
                              node("ask", "action.blend.request_acquisition")], [("start", "ask")]))  # fmt: skip
    _everyone_likes(db, blend, found, dispatched)
    searched = len(fake.searches)
    _everyone_likes(db, blend, found, dispatched)
    first, second = _asked(db, api, flow, "ask")
    assert (first["state"], second["state"]) == ("completed", "completed")
    assert (first["output"]["status"], second["output"]["status"]) == ("requested", "already_requested")
    assert first["output"]["request_id"] == second["output"]["request_id"] is not None
    assert len(fake.searches) == searched and _count(db, DownloadJob) == _count(db, MissingRecording) == 1
    job = db.scalar(select(DownloadJob))
    assert job is not None and job.requested_by_id == lib["lea"].id


def test_a_workflow_finds_the_missing_recording_a_discovery_asked_for(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    """Asked for under another provider's entry with the same ISRC, the Blend's track still names the one missing
    recording (``blend_track.missing_recording_id``), for whoever may see it: Sam, whose wishlist points at it."""
    _source(fake)
    blend, sam = lib["blend"], lib["sam"]
    assert acquire.request(db, blend, lib["found"], sam).state == "wishlist"
    db.commit()
    twin = lh.discovery(db, blend, lh.new_recording(db, "Mirage (Remastered)", isrc="USRC17607839"))
    assert acquire.request(db, blend, twin, sam).state == "wishlist"
    db.commit()
    missing = db.scalar(select(MissingRecording))
    assert missing is not None and _count(db, MissingRecording) == 1
    assert (
        twin.missing_recording_id == missing.id
        and missing.external_recording_id != twin.external_recording_id
    )
    seen = ENTITIES["blend_track"].loader
    assert seen(db, twin.id, sam)["missing_recording_id"] == str(missing.id)
    assert seen(db, lib["found"].id, sam)["missing_recording_id"] == str(missing.id)
    assert seen(db, twin.id, lib["lea"])["missing_recording_id"] is None  # not hers to see
    api = lib["api"]["sam"]
    flow = create(api, graph([node("start", "trigger.blend.discovery_liked"),
                              node("wish", "action.collection.wishlist",
                                   missing_recording_id="{{trigger.blend_track.missing_recording_id}}")],
                             [("start", "wish")]))  # fmt: skip
    _everyone_likes(db, blend, twin, dispatched)
    _everyone_likes(db, blend, twin, dispatched)
    assert [s["state"] for s in _asked(db, api, flow, "wish")] == ["completed", "completed"]
    assert _count(db, WishlistItem) == 1 and _count(db, DownloadJob) == 0


def test_a_source_that_is_not_authorized_is_not_used(
    lib: dict[str, Any], db: Session, fake: FakeProvider
) -> None:
    _source(fake, channel_id="UC" + "y" * 22)
    answer = acquire.request(db, lib["blend"], lib["found"], lib["lea"])
    db.commit()
    assert answer.state == "wishlist" and _count(db, DownloadJob) == 0 and fake.acquired == []
    assert _status(db, lib["found"]) == "new"
    # asking again right away doesn't search again
    searched = len(fake.searches)
    acquire.request(db, lib["blend"], lib["found"], lib["lea"])
    assert len(fake.searches) == searched


def test_a_recording_known_only_by_name(lib: dict[str, Any], db: Session, fake: FakeProvider) -> None:
    row = lh.discovery(db, lib["blend"], "s:" + "0" * 32, title="Dunes", artist="Desert Lights")
    one = acquire.request(db, lib["blend"], row, lib["lea"])
    two = acquire.request(db, lib["blend"], row, lib["lea"])
    assert one.state == two.state == "wishlist" and one.id == two.id
    assert fake.searches == [] and _count(db, MissingRecording) == 0


def test_what_is_there_already_is_not_requested(lib: dict[str, Any], db: Session, fake: FakeProvider) -> None:
    track = h.song(db, "Mirage", artist="Desert Lights")
    track.isrc = "USRC17607839"
    db.commit()
    answer = acquire.request(db, lib["blend"], lib["found"], lib["lea"])
    assert answer.state == "in_library" and answer.id == track.id
    assert lib["found"].resolved_track_id == track.id  # known from now on, before a worker has looked
    assert _count(db, DownloadJob) == 0 and fake.searches == []


def test_a_restricted_person_cannot_ask_for_what_they_may_not_see(lib: dict[str, Any], db: Session) -> None:
    lib["mirage"].explicit = True
    lib["sam"].restrictions = {"hide_explicit": True}
    db.commit()
    with pytest.raises(NotFound):
        acquire.request(db, lib["blend"], lib["found"], lib["sam"])
    r = lib["api"]["sam"].post(f"{BLENDS}/{lib['blend'].id}/discoveries/{lib['found'].id}/request", json={})
    assert r.status_code == 404 and "Mirage" not in r.text


def test_a_failed_download_changes_nothing_in_the_blend(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    blend = lib["blend"]
    kept = h.snapshot(db, blend, [h.entry(h.song(db, "Here"))])
    _source(fake)
    acquire.request(db, blend, lib["found"], lib["lea"])
    db.commit()
    fake.errors["mirageVid01"] = AcquisitionError("Unavailable: removed by the uploader.", "unavailable")
    assert run_jobs(db) == ["failed"]
    db.expire_all()
    collection_missing.run_reconcile(db)
    db.commit()
    assert acquire.resolve_arrivals(db) == 0
    db.commit()
    db.refresh(blend)
    assert blend.current_snapshot_id == kept.id and blend.dirty_since is None
    # it can be asked for again, with another source
    fake.errors.clear()
    _source(fake, "mirageVid02")
    row = db.scalar(select(MissingRecording))
    assert row is not None and row.status == "failed"
    row.last_searched_at = None
    db.commit()
    assert acquire.request(db, blend, lib["found"], lib["max"]).state in ("requested", "wishlist")


def test_collections_do_not_say_who_asked(lib: dict[str, Any], db: Session, fake: FakeProvider) -> None:
    blend = lib["blend"]
    watch = library.create(db, blend, "watchlist", actor=lib["lea"])
    library.add(db, blend, watch, [lh.key_of(lib["mirage"])], actor=lib["sam"])
    db.commit()
    collection_missing.for_collection(db, watch.collection)
    db.commit()
    h.join(db, blend, lib["max"], anonymous=True)
    _source(fake)
    assert acquire.request(db, blend, lib["found"], lib["max"]).state == "requested"
    db.commit()
    asked = db.scalar(select(CollectionHistory).where(CollectionHistory.action == "acquisition_requested"))
    row = db.scalar(select(MissingRecording))
    assert asked is not None and asked.actor_id is None and row is not None and row.decided_by_id is None
    assert row.id in {r.missing_recording_id for r in lh.requirements(db, watch.collection)}


# --- through the API --------------------------------------------------------------------------------------------------


def test_asking_through_the_api(lib: dict[str, Any], db: Session, fake: FakeProvider) -> None:
    _source(fake)
    url = f"{BLENDS}/{lib['blend'].id}/discoveries"
    r = lib["api"]["lea"].post(f"{url}/{lib['found'].id}/request", json={})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "requested" and r.json()["status"] == "requested" and r.json()["id"]
    r = lib["api"]["sam"].post(f"{url}/{lib['found'].id}/request", json={})
    assert r.json()["state"] == "already_requested" and r.json()["id"] is None
    assert "lea" not in r.text.lower()
    # a discovery of another Blend, or one they aren't in
    assert lib["api"]["lea"].post(f"{url}/{lib['found_too'].id}/request", json={}).status_code == 404
    other = f"{BLENDS}/{lib['other'].id}/discoveries/{lib['found_too'].id}/request"
    assert lib["api"]["lea"].post(other, json={}).status_code == 404


def test_the_watchlist_through_the_api(lib: dict[str, Any], db: Session) -> None:
    url = f"{BLENDS}/{lib['blend'].id}/watchlist"
    sam, lea = lib["api"]["sam"], lib["api"]["lea"]
    empty = sam.get(url).json()
    assert empty["collection"] is None and empty["items"] == [] and not empty["can_add"]
    body = {"keys": [lh.key_of(lib["mirage"])]}
    r = sam.post(url, json=body)  # participants may suggest, not start collections
    assert r.status_code == 409 and r.json()["error"]["details"] == {"reason": "no_watchlist"}
    assert lea.post(url, json=body).json() == {"added": 1, "skipped": 0}
    dunes = lh.new_recording(db, "Dunes")
    lh.discovery(db, lib["blend"], dunes)
    assert sam.post(url, json={"keys": [lh.key_of(dunes)]}).json() == {"added": 1, "skipped": 0}
    page = sam.get(url).json()
    assert [i["reference"]["title"] for i in page["items"]] == ["Mirage", "Dunes"]
    assert page["items"][0]["state"]["code"] == "missing" and page["items"][0]["progress"]["code"] == "wanted"
    assert page["can_add"] and not page["can_change_mode"] and page["acquisition"]["mode"] == "off"
    # how it's fetched is the owner's choice
    assert sam.put(url, json={"mode": "ask"}).status_code == 403
    r = lea.put(url, json={"mode": "ask"})
    assert r.status_code == 200 and r.json()["acquisition"]["mode"] == "ask", r.text
    assert lea.put(url, json={"mode": "everything"}).status_code == 422
    assert sam.delete(f"{url}/{page['items'][0]['id']}").status_code == 403
    assert lea.delete(f"{url}/{page['items'][0]['id']}").json() == {"removed": True}
    assert len(sam.get(url).json()["items"]) == 1


# --- the watchlist's mode ---------------------------------------------------------------------------------------------


def test_only_the_owner_turns_on_requests_and_only_with_the_permission(
    lib: dict[str, Any], db: Session
) -> None:
    sams = h.make_blend(db, lib["sam"], lib["lea"])
    with pytest.raises(NotFound):
        acquire.set_mode(db, sams, "ask", actor=lib["sam"])
    library.create(db, sams, "watchlist", actor=lib["sam"])
    db.commit()
    with pytest.raises(Forbidden):  # it happens in the owner's name
        acquire.set_mode(db, sams, "ask", actor=lib["lea"])
    with pytest.raises(Forbidden):  # and Sam may not request music
        acquire.set_mode(db, sams, "ask", actor=lib["sam"])
    made = acquire.set_mode(db, sams, "wishlist", actor=lib["sam"])
    assert acquire.mode_of(db, made)["mode"] == "wishlist"
    offered = {m["id"]: m["available"] for m in acquire.modes(db, lib["sam"])}
    assert offered == {"off": True, "suggest": True, "wishlist": True, "ask": False, "auto": False}
    # automatic needs the server's switch
    library.create(db, lib["blend"], "watchlist", actor=lib["lea"])
    with pytest.raises(Conflict):
        acquire.set_mode(db, lib["blend"], "auto", actor=lib["lea"])
    # nothing happens by itself while Collections watches nothing on this server
    lh.collections_settings(db, monitoring_enabled=False)
    assert acquire.mode_of(db, made) == {"mode": "wishlist", "effective": "off", "limited_by": "monitoring"}
    assert [m["id"] for m in acquire.modes(db, lib["lea"]) if m["available"]] == ["off"]


def test_an_automatic_watchlist_stays_within_the_limits(
    lib: dict[str, Any], db: Session, fake: FakeProvider
) -> None:
    lh.collections_settings(db, auto_acquire_enabled=True, max_auto_acquisitions_per_day=1,
                            max_auto_acquisitions_per_user_day=1)  # fmt: skip
    blend = lib["blend"]
    dunes = lh.new_recording(db, "Dunes")
    lh.discovery(db, blend, dunes)
    _source(fake)
    _source(fake, "dunesVid001", "Dunes")
    watch = library.create(db, blend, "watchlist", actor=lib["lea"])
    library.add(db, blend, watch, [lh.key_of(lib["mirage"]), lh.key_of(dunes)], actor=lib["sam"])
    acquire.set_mode(db, blend, "auto", actor=lib["lea"])
    db.commit()
    collection_missing.for_collection(db, watch.collection)
    db.commit()
    result = collection_acquire.run_due(db)
    db.commit()
    assert result["requested"] == 1 and result["deferred"] == 1, result
    job = db.scalar(select(DownloadJob))
    assert _count(db, DownloadJob) == 1 and job is not None and job.automatic
    assert job.requested_by_id == lib["lea"].id  # the owner, who chose it
    # the owner loses the permission: nothing is requested in their name anymore
    lib["lea"].roles = []
    db.commit()
    db.expire_all()
    shown = acquire.mode_of(db, watch.collection)
    assert shown["mode"] == "auto" and shown["effective"] != "auto" and shown["limited_by"]


# --- arrivals ---------------------------------------------------------------------------------------------------------


def test_a_download_that_arrives(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    blend, other = lib["blend"], lib["other"]
    h.snapshot(db, blend, [h.entry(h.song(db, "Here")), h.entry(lib["mirage"], "discovery")])
    _source(fake)
    acquire.request(db, blend, lib["found"], lib["lea"])
    db.commit()
    run_jobs(db)
    assert [name for name, _ in dispatched].count(acquire.TASK) >= 1  # the import only asks a worker to look
    db.expire_all()
    with h.recorded_signals() as seen:
        assert acquire.resolve_arrivals(db, imported=True) == 1
        db.commit()
        assert acquire.resolve_arrivals(db, imported=True) == 0  # once
        db.commit()
    track = db.scalar(select(Track).where(Track.title == "Mirage"))
    assert track is not None
    told = seen.of("track_available")
    assert len(told) == 2 and {t.track_id for t in told} == {track.id}
    assert {t.discovery_id for t in told} == {lib["found"].id, lib["found_too"].id}
    db.expire_all()
    for row in (lib["found"], lib["found_too"]):
        assert (row.status, row.recording_key) == ("available", f"t:{track.id}")
        assert row.resolved_track_id == track.id and row.external_recording_id == lib["mirage"].id
    assert "new_music" in (blend.dirty_reasons or []) and "new_music" in (other.dirty_reasons or [])
    entries = [r.key for r in library.known(db, blend, [f"t:{track.id}", lh.key_of(lib["mirage"])]).values()]
    assert entries == [f"t:{track.id}"]


def test_the_task_looks_for_arrivals(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.worker import tasks_blend

    track = h.song(db, "Mirage", artist="Desert Lights")
    lib["mirage"].local_track_id = track.id
    db.commit()
    assert tasks_blend.blend_arrivals() == 1
    db.expire_all()
    assert _status(db, lib["found"]) == "available"


def test_what_a_scan_brings_is_found_by_the_tick(lib: dict[str, Any], db: Session) -> None:
    """A library scan tells nobody: the wishlist's and Collections' matching sets the link, the tick sees it."""
    blend = lib["blend"]
    fan = h.member(db, blend, lib["sam"])
    from sonara.models import BlendFeedback

    db.add(BlendFeedback(blend_id=blend.id, member_id=fan.id, recording_key=lh.key_of(lib["mirage"]),
                         external_recording_id=lib["mirage"].id, aspect="veto", value="veto"))  # fmt: skip
    track = h.song(db, "Mirage", artist="Desert Lights")
    lib["mirage"].local_track_id = track.id
    db.commit()
    assert tick._steps["library.arrivals"].fn(db, utcnow()) == 1
    db.commit()
    # a veto from before counts for the track
    assert db.scalar(select(BlendFeedback.recording_key)) == f"t:{track.id}"
    assert _status(db, lib["found"]) == "available"
    assert "new_music" in (db.get(Blend, blend.id).dirty_reasons or [])  # type: ignore[union-attr]


def test_a_rejected_discovery_is_not_announced(lib: dict[str, Any], db: Session) -> None:
    lib["found"].status = "rejected"
    lib["mirage"].local_track_id = h.song(db, "Mirage", artist="Desert Lights").id
    db.commit()
    with h.recorded_signals() as seen:
        acquire.resolve_arrivals(db)
        db.commit()
    assert [s.discovery_id for s in seen.of("track_available")] == [lib["found_too"].id]
    assert _status(db, lib["found"]) == "rejected"


def test_something_on_the_watchlist_arrives(lib: dict[str, Any], db: Session) -> None:
    blend, dunes = lib["blend"], lh.new_recording(db, "Dunes", isrc="USRC17600002")
    lh.discovery(db, blend, dunes, status="rejected")  # nobody else in the Blend waits for it
    watch = library.create(db, blend, "watchlist", actor=lib["lea"])
    library.add(db, blend, watch, [lh.key_of(dunes)], actor=lib["lea"])
    db.commit()
    track = h.song(db, "Dunes", artist="Desert Lights")
    row = lh.requirements(db, watch.collection)[0]
    row.satisfaction, row.satisfied_track_id = "owned", track.id
    db.commit()
    with h.recorded_signals() as seen:
        acquire.resolve_arrivals(db)
        acquire.resolve_arrivals(db)
        db.commit()
    assert [s.track_id for s in seen.of("track_available")] == [track.id]


def test_imports_mark_blends_that_follow_new_music(lib: dict[str, Any], db: Session) -> None:
    follows = h.make_blend(db, lib["lea"], lib["sam"], settings={"refresh": {"on_new_music": True}})
    still = h.make_blend(db, lib["lea"], lib["sam"], settings={"refresh": {"on_new_music": False}})
    acquire.resolve_arrivals(db)
    db.commit()
    assert follows.dirty_since is None
    acquire.resolve_arrivals(db, imported=True)
    db.commit()
    db.refresh(follows)
    db.refresh(still)
    assert follows.dirty_reasons == ["new_music"] and still.dirty_since is None


def test_an_import_never_fails_because_of_blend(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.worker import dispatch

    monkeypatch.setattr(dispatch, "enqueue_after_commit", lambda *a, **k: 1 / 0)
    acquire.on_tracks_imported(db, [uuid.uuid4()])
    db.commit()


# --- what can't be played anymore -------------------------------------------------------------------------------------


def test_a_track_that_is_gone_and_one_that_is_back(lib: dict[str, Any], db: Session) -> None:
    blend = lib["blend"]
    away, deleted, stays = (h.song(db, t) for t in ("Away", "Deleted", "Stays"))
    h.snapshot(db, blend, [h.entry(t) for t in (away, deleted, stays)])
    away.available = False
    db.commit()
    db.delete(deleted)
    db.commit()
    with h.recorded_signals() as seen:
        assert acquire.check_unavailable(db) == 2
        db.commit()
        assert acquire.check_unavailable(db) == 0  # said once
        db.commit()
        assert {s.state for s in seen.of("track_unavailable")} == {"unavailable", "gone"}
        away.available = True
        db.commit()
        assert acquire.check_unavailable(db) == 1
        db.commit()
    assert [s.track_id for s in seen.of("track_available")] == [away.id]
    assert db.get(Blend, blend.id).current_snapshot_id is not None  # type: ignore[union-attr]


def test_a_drive_that_is_away_is_not_told_track_by_track(lib: dict[str, Any], db: Session) -> None:
    blend = lib["blend"]
    tracks = [h.song(db, f"Song {n}") for n in range(8)]
    h.snapshot(db, blend, [h.entry(t) for t in tracks])
    for t in tracks:
        t.available = False
    db.commit()
    with h.recorded_signals() as seen:
        assert acquire.check_unavailable(db) == 8
        db.commit()
        for t in tracks:
            t.available = True
        db.commit()
        acquire.check_unavailable(db)
        db.commit()
    assert seen.names == []
    assert db.scalar(select(func.count()).select_from(BlendLedgerEntry).where(
        BlendLedgerEntry.kind == acquire.UNAVAILABLE)) == 0  # fmt: skip


# --- other versions ---------------------------------------------------------------------------------------------------


def test_other_versions_of_something_missing(lib: dict[str, Any], db: Session) -> None:
    blend = lib["blend"]
    live = h.song(db, "Mirage (Live)", artist="Desert Lights", versions=["live"])
    h.song(db, "Mirage (Remix)", artist="Desert Lights", explicit=True)
    h.song(db, "Mirage", artist="Someone Else")
    lib["sam"].restrictions = {"hide_explicit": True}
    db.commit()
    found = acquire.alternatives(db, blend, lib["sam"], lh.key_of(lib["mirage"]))
    assert [i.track and i.track.title for i in found.found.items] == ["Mirage (Live)"]
    assert [v["id"] for v in found.versions[live.id]] == ["live"] and found.missing is None
    assert found.found.hidden == 0  # that there's another one they can't see isn't said
    with pytest.raises(NotFound):  # a recording the Blend doesn't know
        acquire.alternatives(db, blend, lib["sam"], lh.key_of(lh.new_recording(db, "Secret")))
    r = lib["api"]["lea"].get(f"{BLENDS}/{blend.id}/alternatives", params={"key": lh.key_of(lib["mirage"])})
    assert r.status_code == 200 and len(r.json()["items"]) == 2, r.text


def test_nobody_is_told_who_asked(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                  monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    _source(fake)
    with h.recorded_events(monkeypatch) as events:
        acquire.request(db, lib["blend"], lib["found"], lib["lea"])
        db.commit()
    sent = [p for _, name, p in events.realtime if name.startswith("blend.")]
    sent += [p for name, p, _ in events.hooks if name.startswith("blend.")]
    assert str(lib["lea"].id) not in str(sent)
    assert not db.scalars(select(Notification).where(Notification.user_id == lib["sam"].id)).all()
    assert isinstance(db.scalar(select(Collection.id)), type(None))  # no collection is made by asking
