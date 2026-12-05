"""Sonara Collections (Phase 35), acquisition (B3): missing recordings (one per identity, shared), resolution on
import with verification, the acquisition pipeline through the wishlist and the acquisition engine, failures,
deduplication, permissions, the shared limiter and deferral, unavailable storage, previews and confirmation,
priority aging, missing originals, the review queue and the acquisition history."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    DownloadJob,
    MissingOriginalRecord,
    MissingRecording,
    RecordingMatch,
    Track,
    User,
    WishlistItem,
)
from sonara.providers.acquisition.base import AcquisitionError
from sonara.services import hooks
from sonara.services.collections import acquire, jobs, keys, limits, missing, priority
from tests.helpers import ApiClient, login
from tests.integration.fakes import CHANNEL, FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration
BASE = "/api/v1/collections"
MISSING = "/api/v1/library/missing-recordings"
CHANNEL_URL = "https://www.youtube.com/channel/" + CHANNEL


@pytest.fixture
def lib(setup: dict[str, Any], app: Any, db: Session, fake: FakeProvider) -> dict[str, Any]:
    admin: ApiClient = setup["admin"]
    for name, role in (("sam", "user"), ("lea", "library_manager")):
        r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                              "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
    grant(admin, "channel", CHANNEL_URL)
    _settings(admin, min_free_space_gb=0)  # whatever this machine's disk has free
    return {**setup, "app": app}


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Hook events emitted (type, payload)."""
    out: list[tuple[str, dict[str, Any]]] = []
    real = hooks.emit

    def record(
        db: Session, event_type: str, payload: dict[str, Any], *, user_id: uuid.UUID | None = None
    ) -> int:
        out.append((event_type, payload))
        return real(db, event_type, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", record)
    return out


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    c = TestClient(app, base_url="http://testserver")
    c.__enter__()
    return c, login(c, name, f"{name}-password-1")


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _collection(api: ApiClient, name: str, **extra: Any) -> uuid.UUID:
    r = api.post(BASE, json={"kind": "recording_set", "name": name, **extra})
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


def _req(db: Session, collection_id: uuid.UUID, title: str, artist: str = "Desert Lights", *, isrc: str | None = None,
         mbid: uuid.UUID | None = None, length_ms: int | None = 200_000, identity: str | None = None,
         state: str = "eligible", satisfaction: str = "missing", requirement_key: str | None = None,
         **kw: Any) -> CollectionRequirement:  # fmt: skip
    key = identity or keys.identity_key(musicbrainz_recording_id=mbid, isrc=isrc,
                                        external_recording_id=None if (isrc or mbid) else uuid.uuid4())  # fmt: skip
    rkey = requirement_key or keys.requirement_key("recording", identity=key)
    req = CollectionRequirement(collection_id=collection_id, requirement_key=rkey,
                                identity_key=key, kind="recording", title=title, artist_name=artist,
                                length_ms=length_ms, state=state, satisfaction=satisfaction, source="user", **kw)  # fmt: skip
    db.add(req)
    db.flush()
    return req


def _link(db: Session, collection_id: uuid.UUID) -> int:
    collection = db.get(Collection, collection_id)
    assert collection is not None
    n = missing.for_collection(db, collection)
    db.commit()
    return n


def _row(db: Session, req: CollectionRequirement) -> MissingRecording:
    db.refresh(req)
    assert req.missing_recording_id is not None
    row = db.get(MissingRecording, req.missing_recording_id)
    assert row is not None
    db.refresh(row)
    return row


def _media(fake: FakeProvider, vid: str, title: str, query: str, **kw: Any) -> None:
    fake.add(vid, title, uploader="Desert Lights", **kw)
    fake.search_results.setdefault(query.lower(), []).append(vid)


def _settings(admin: ApiClient, **values: Any) -> None:
    current = admin.get("/api/v1/settings/collections").json()
    r = admin.put("/api/v1/settings/collections", json={**current, **values})
    assert r.status_code == 200, r.text


# --- missing recordings ------------------------------------------------------------------------------------------


def test_one_shared_missing_recording_per_identity_and_the_manager_api(
    lib: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = lib["admin"]
    first, second = _collection(admin, "Road trip"), _collection(admin, "Summer")
    mbid = uuid.uuid4()
    a = _req(db, first, "Mirage", isrc="USRC17607839")
    b = _req(
        db, second, "Mirage (same recording)", isrc="US-RC1-76-07839"
    )  # the same ISRC written differently
    c = _req(db, second, "Dunes", mbid=mbid)
    _req(db, first, "Excluded one", state="excluded")
    db.commit()
    assert _link(db, first) == 1 and _link(db, second) == 2
    # one row per recording, shared by both collections
    assert _row(db, a).id == _row(db, b).id
    assert db.scalar(select(func.count()).select_from(MissingRecording)) == 2
    # a recording known by its MusicBrainz id elsewhere is found by its ISRC too (and the other way round)
    found = missing.ensure(db, identity_key=f"mbrec:{uuid.uuid4()}", title="Mirage", isrc="USRC17607839")
    assert found.id == _row(db, a).id
    found = missing.ensure(db, identity_key="isrc:GBAYE0000001", title="Dunes", musicbrainz_recording_id=mbid)
    assert found.id == _row(db, c).id
    db.commit()

    page = admin.get(MISSING).json()
    assert {i["title"] for i in page["items"]} == {"Mirage", "Dunes"} and page["next_cursor"] is None
    mirage = next(i for i in page["items"] if i["title"] == "Mirage")
    assert (
        mirage["status"] == "missing"
        and mirage["collections_count"] == 2
        and mirage["isrc"] == "USRC17607839"
    )
    # cursor pagination, one at a time, in every sort order
    for sort in ("priority", "discovered", "title"):
        seen_ids, cursor = [], None
        while True:
            params: dict[str, Any] = {"limit": 1, "sort": sort}
            if cursor:
                params["cursor"] = cursor
            got = admin.get(MISSING, params=params).json()
            seen_ids += [i["id"] for i in got["items"]]
            cursor = got["next_cursor"]
            if not cursor:
                break
        assert len(seen_ids) == 2 and len(set(seen_ids)) == 2, sort
    assert admin.get(MISSING, params={"sort": "title"}).json()["items"][0]["title"] == "Dunes"
    assert admin.get(MISSING, params={"status": "bogus"}).status_code == 422
    assert admin.get(MISSING, params={"q": "dun"}).json()["items"][0]["title"] == "Dunes"
    # one collection's list
    one = admin.get(f"{BASE}/{first}/missing").json()["items"]
    assert [i["title"] for i in one] == ["Mirage"]
    counts = admin.get(MISSING + "/counts").json()
    assert counts["missing"] == 2 and counts["open"] == 2 and counts["completed"] == 0 and len(counts) >= 16
    assert admin.get(MISSING + "/counts", params={"collection_id": str(first)}).json()["open"] == 1
    detail = admin.get(f"{MISSING}/{mirage['id']}").json()
    assert {c["name"] for c in detail["collections"]} == {"Road trip", "Summer"}
    assert detail["can"]["decide"] is True and detail["policies"][0]["mode"] == "disabled"

    # personal collections stay private: someone else sees nothing of them
    sam_c, sam = _as(lib["app"], "sam")
    try:
        assert sam.get(MISSING).json()["items"] == []
        assert sam.get(f"{MISSING}/{mirage['id']}").status_code == 404
        assert sam.post(f"{MISSING}/{mirage['id']}/ignore").status_code == 404
    finally:
        sam_c.__exit__(None, None, None)


def test_newly_imported_media_resolves_matching_requirements(lib: dict[str, Any], db: Session,
                                                             seen: list[tuple[str, dict[str, Any]]],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import completeness

    recomputed: list[uuid.UUID] = []
    monkeypatch.setattr(completeness, "recompute", lambda db, c, **_: recomputed.append(c.id) or {})
    admin: ApiClient = lib["admin"]
    first, second = _collection(admin, "One"), _collection(admin, "Two")
    a = _req(db, first, "Mirage", isrc="USRC17607839")
    b = _req(db, second, "Mirage", isrc="USRC17607839")
    other = _req(db, second, "Dunes", isrc="USRC17600001")
    db.commit()
    _link(db, first)
    _link(db, second)
    # a scanned track with that ISRC: the reconcile pass picks it up (collections_checked_at is null for new tracks)
    track = Track(title="Mirage", title_normalized="mirage", isrc="USRC17607839", search_text="mirage")
    db.add(track)
    db.commit()
    assert track.collections_checked_at is None
    result = missing.run_reconcile(db)
    db.commit()
    assert result["tracks"] >= 1 and result["resolved"] == 1
    row = _row(db, a)
    assert row.status == "completed" and row.resolved_track_id == track.id
    for req in (a, b):
        db.refresh(req)
        assert req.satisfaction == "owned" and req.satisfied_track_id == track.id
    db.refresh(other)
    assert other.satisfaction == "missing"
    db.refresh(track)
    assert track.collections_checked_at is not None
    # one event per collection, statistics recomputed for both, history kept
    satisfied = [p for t, p in seen if t == "collection.requirement_satisfied"]
    assert sorted(p["collection_id"] for p in satisfied) == sorted([str(first), str(second)])
    assert all(p["count"] == 1 and p["track_id"] == str(track.id) for p in satisfied)
    assert set(recomputed) == {first, second}
    assert db.scalar(select(func.count()).select_from(CollectionHistory).where(
        CollectionHistory.action == "requirement_matched", CollectionHistory.verified.is_(True))) == 2  # fmt: skip
    # the hook the acquisition engine and the Inbox call resolves right away (here by MusicBrainz id)
    mbid = uuid.uuid4()
    c = _req(db, first, "Oasis", mbid=mbid)
    db.commit()
    _link(db, first)
    arrived = Track(
        title="Oasis", title_normalized="oasis", musicbrainz_recording_id=mbid, search_text="oasis"
    )
    db.add(arrived)
    db.flush()
    assert missing.on_tracks_imported(db, [arrived.id]) == 1
    db.commit()
    assert _row(db, c).status == "completed"
    # a verified recording match (B1's, here written by hand) resolves a recording without identifiers too
    d = _req(db, first, "Sandstorm")
    db.commit()
    _link(db, first)
    plain = Track(title="Sandstorm", title_normalized="sandstorm", search_text="sandstorm")
    db.add(plain)
    db.flush()
    db.add(
        RecordingMatch(
            identity_key=d.identity_key, track_id=plain.id, state="verified", confidence=1.0, origin="user"
        )
    )
    db.commit()
    missing.run_reconcile(db)
    db.commit()
    assert _row(db, d).status == "completed"


def test_identity_changes_mark_tracks_for_another_look(lib: dict[str, Any], db: Session) -> None:
    from sonara.services.library.catalog import CatalogCache, resolve_and_apply
    from sonara.services.metadata import sources

    track = db.scalar(select(Track).where(Track.title == "Midnight City"))
    assert track is not None
    track.collections_checked_at = utcnow()
    db.commit()
    resolve_and_apply(db, track, cache=CatalogCache())  # nothing changed: stays checked
    assert track.collections_checked_at is not None
    embedded = dict(sources.load_sources(db, track.id)[0].values)
    sources.save_source(db, track.id, "embedded", {**embedded, "isrc": "USRC17607839"})
    resolve_and_apply(db, track, cache=CatalogCache())
    assert track.isrc == "USRC17607839" and track.collections_checked_at is None


# --- the acquisition pipeline --------------------------------------------------------------------------------------


def test_acquisition_through_the_wishlist_and_engine_verifies_the_result(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Desert Lights")
    req = _req(db, cid, "Mirage")
    db.commit()
    _link(db, cid)
    row = _row(db, req)
    _media(fake, "mirageVid01", "Desert Lights - Mirage (Official Audio)", "desert lights mirage")
    r = admin.post(f"{MISSING}/{row.id}/acquire")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "queued" and body["outcome"] == "requested" and body["job_id"]
    job = db.get(DownloadJob, uuid.UUID(body["job_id"]))
    assert job is not None and job.origin is not None
    assert job.origin["kind"] == "collection" and job.origin["missing_recording_id"] == str(row.id)
    assert job.origin["automatic"] is False and job.automatic is False
    entry = db.scalar(select(WishlistItem).where(WishlistItem.missing_recording_id == row.id))
    assert entry is not None and entry.origin == "collection" and entry.download_job_id == job.id
    run_jobs(db)
    db.expire_all()
    row = _row(db, req)
    assert row.status == "completed", row.failure
    db.refresh(req)
    assert req.satisfaction == "owned" and req.satisfied_track_id == row.resolved_track_id
    # the verdict is kept as a verified recording match, so catalog rebuilds agree with it
    match = db.scalar(select(RecordingMatch).where(RecordingMatch.identity_key == row.identity_key))
    assert match is not None and match.state == "verified" and match.method == "acquisition_verified"
    assert match.track_id == row.resolved_track_id and match.origin == "auto" and req.match_id == match.id
    acquired = db.scalar(select(CollectionHistory).where(CollectionHistory.action == "recording_acquired"))
    assert acquired is not None and acquired.verified and acquired.details["job_id"] == str(job.id)
    assert {r.action for r in db.scalars(select(CollectionHistory))} >= {
        "acquisition_requested",
        "recording_acquired",
    }
    history = admin.get(MISSING + "/history").json()["items"]
    assert [h["action"] for h in history][:2] == ["recording_acquired", "acquisition_requested"]
    assert history[0]["verified"] is True and history[0]["title"] == "Mirage"
    # asking again does nothing new
    again = admin.post(f"{MISSING}/{row.id}/acquire").json()
    assert again["outcome"] == "already_owned"


def test_verification_rejects_a_wrong_download_and_a_person_decides(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Originals")
    req = _req(db, cid, "Mirage")
    other = _req(db, cid, "Dunes")
    db.commit()
    _link(db, cid)
    row = _row(db, req)
    _media(fake, "mirageVid02", "Desert Lights - Mirage", "desert lights mirage")
    assert admin.post(f"{MISSING}/{row.id}/acquire").json()["status"] == "queued"
    # the source turns out to be a nightcore edit once it's downloaded: it never stands in for the original
    fake.add("mirageVid02", "Desert Lights - Mirage (Nightcore)", uploader="Desert Lights")
    run_jobs(db)
    db.expire_all()
    row = _row(db, req)
    assert row.status == "review" and row.failure is not None and row.failure["kind"] == "verification"
    assert row.resolved_track_id is None and "nightcore" in (row.failure["message"] or "").lower()
    wrong_track = uuid.UUID(row.failure["track_id"])
    db.refresh(req)
    assert req.satisfaction == "missing"
    assert any(c.get("rejected") for c in row.source_candidates)
    queue = admin.get(f"{BASE}/review", params={"kind": "candidate"}).json()["items"]
    assert [i["id"] for i in queue] == [str(row.id)] and queue[0]["actions"] == ["approve", "reject"]
    # searching again doesn't take the pending decision away from the person
    row.last_searched_at = utcnow() - timedelta(hours=1)
    db.commit()
    assert admin.post(f"{MISSING}/{row.id}/search").status_code == 200
    row = _row(db, req)
    assert row.status == "review" and row.failure is not None and row.failure["kind"] == "verification"
    # rejecting keeps the downloaded recording in the library; the recording is missing again
    r = admin.post(f"{MISSING}/{row.id}/reject")
    assert r.status_code == 200 and r.json()["status"] == "missing"
    assert db.get(Track, wrong_track) is not None
    row = _row(db, req)
    assert row.decision == "rejected" and str(wrong_track) in row.failure["rejected_track_ids"]  # type: ignore[index]
    assert row.next_retry_at is not None and row.next_retry_at > utcnow() + timedelta(days=6)
    # a person may accept an unverified result instead
    row2 = _row(db, other)
    _media(fake, "dunesVid001", "Desert Lights - Dunes", "desert lights dunes", duration_s=200)
    assert admin.post(f"{MISSING}/{row2.id}/acquire").json()["status"] == "queued"
    fake.add(
        "dunesVid001", "Desert Lights - Dunes", uploader="Desert Lights", duration_s=290
    )  # far off: not verified
    run_jobs(db)
    db.expire_all()
    row2 = _row(db, other)
    assert row2.status == "review"
    accepted = admin.post(f"{MISSING}/{row2.id}/approve").json()
    assert accepted["status"] == "completed"
    db.refresh(other)
    assert other.satisfaction == "owned"
    row2 = _row(db, other)
    assert row2.decision == "approved" and row2.decided_by_id is not None
    accepted_match = db.scalar(select(RecordingMatch).where(RecordingMatch.identity_key == row2.identity_key))
    assert (
        accepted_match is not None
        and accepted_match.origin == "user"
        and accepted_match.reviewed_at is not None
    )


def test_failed_acquisition_preserves_collection_state(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                       dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Fragile")
    req = _req(db, cid, "Mirage")
    db.commit()
    _link(db, cid)
    row = _row(db, req)
    _media(fake, "mirageVid03", "Desert Lights - Mirage", "desert lights mirage")
    assert admin.post(f"{MISSING}/{row.id}/acquire").json()["status"] == "queued"
    fake.errors["mirageVid03"] = AcquisitionError("Unavailable: removed by the uploader.", "unavailable")
    assert run_jobs(db) == ["failed"]
    db.expire_all()
    missing.run_reconcile(db)
    db.commit()
    row = _row(db, req)
    assert row.status == "failed" and row.resolved_track_id is None
    assert row.failure is not None and row.failure["kind"] == "unavailable"
    assert row.next_retry_at is not None and row.next_retry_at > utcnow()
    assert any(c.get("rejected") for c in row.source_candidates if c.get("url", "").endswith("mirageVid03"))
    db.refresh(req)
    assert req.satisfaction == "missing" and req.satisfied_track_id is None
    assert (
        db.scalar(select(CollectionHistory).where(CollectionHistory.action == "acquisition_failed"))
        is not None
    )
    collection = db.get(Collection, cid)
    assert collection is not None and collection.satisfied_count == 0


def test_concurrent_requests_never_create_duplicate_downloads(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                              dispatched: list[Any]) -> None:  # fmt: skip
    from sonara.db.session import session_scope

    admin: ApiClient = lib["admin"]
    first, second = _collection(admin, "A"), _collection(admin, "B")
    a = _req(db, first, "Mirage", isrc="USRC17607839")
    b = _req(db, second, "Mirage", isrc="USRC17607839")
    db.commit()
    _link(db, first)
    _link(db, second)
    row = _row(db, a)
    assert _row(db, b).id == row.id
    _media(fake, "mirageVid04", "Desert Lights - Mirage", "desert lights mirage")
    admin_id = _user(db, "admin").id
    barrier = threading.Barrier(2)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def worker(collection_id: uuid.UUID) -> None:
        try:
            with session_scope() as s:
                person = s.get(User, admin_id)
                collection = s.get(Collection, collection_id)
                barrier.wait(timeout=10)
                m = s.scalar(select(MissingRecording).where(MissingRecording.id == row.id).with_for_update())
                assert person is not None and m is not None
                results.append(acquire.request(s, person, m, collection=collection))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(c,)) for c in (first, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors
    assert sorted(r["outcome"] for r in results) == ["duplicate_avoided", "requested"]
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 1
    assert (
        db.scalar(select(CollectionHistory).where(CollectionHistory.action == "duplicate_avoided"))
        is not None
    )
    # two recordings whose best source is the same video share its one download job too
    c = _req(db, first, "Mirage (alt)", identity=keys.identity_key(external_recording_id=uuid.uuid4()))
    db.commit()
    _link(db, first)
    other = _row(db, c)
    other.title = "Mirage"
    db.commit()
    response = admin.post(f"{MISSING}/{other.id}/acquire").json()
    assert response["job_id"] == results[0]["job_id"] or response["job_id"] == results[1]["job_id"]
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 1


def test_permissions_prevent_unauthorized_acquisition(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                      dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    _media(fake, "mirageVid05", "Desert Lights - Mirage", "desert lights mirage")
    sam_c, sam = _as(lib["app"], "sam")
    lea_c, lea = _as(lib["app"], "lea")
    try:
        cid = _collection(sam, "Sam's list")
        req = _req(db, cid, "Mirage")
        db.commit()
        _link(db, cid)
        row = _row(db, req)
        # no acquisition.request: asking puts it on the person's wishlist, nothing is downloaded
        r = sam.post(f"{MISSING}/{row.id}/acquire")
        assert r.status_code == 200, r.text
        assert r.json()["outcome"] == "wishlisted" and r.json()["status"] == "wishlisted"
        assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0
        entry = db.scalar(select(WishlistItem).where(WishlistItem.missing_recording_id == row.id))
        assert entry is not None and entry.user_id == _user(db, "sam").id and entry.origin == "collection"
        # modes that request downloads need the permission; automatic also the server switch
        assert sam.patch(f"{BASE}/{cid}", json={"acquisition_mode": "ask"}).status_code == 403
        assert sam.patch(f"{BASE}/{cid}", json={"acquisition_mode": "auto"}).status_code == 403
        assert sam.patch(f"{BASE}/{cid}", json={"acquisition_mode": "wishlist"}).status_code == 200
        # someone else's wishlist entry: sam can't ignore it for everyone, a manager can
        other = _collection(admin, "Admin's")
        shared = _req(db, other, "Dunes", isrc="USRC17600002")
        mine = _req(db, cid, "Dunes", isrc="USRC17600002")
        db.commit()
        _link(db, other)
        _link(db, cid)
        assert _row(db, mine).id == _row(db, shared).id
        assert admin.post(f"{MISSING}/{_row(db, shared).id}/wishlist").json()["outcome"] == "wishlisted"
        r = sam.post(f"{MISSING}/{_row(db, mine).id}/ignore")
        assert r.status_code == 403 and r.json()["error"]["details"]["reason"] == "shared"
        assert lea.get(f"{MISSING}/{_row(db, mine).id}").status_code == 404  # lea can't see either collection
        # a download awaiting approval: approving needs acquisition.approve
        lea_collection = _collection(lea, "Lea's", acquisition_mode="ask")
        waiting = _req(db, lea_collection, "Oasis")
        db.commit()
        _link(db, lea_collection)
        wrow = _row(db, waiting)
        _media(fake, "oasisVid001", "Desert Lights - Oasis", "desert lights oasis")
        r = lea.post(f"{MISSING}/{wrow.id}/acquire")
        assert r.status_code == 200 and r.json()["status"] == "awaiting_approval", r.text
        approvals = lea.get(f"{BASE}/review", params={"kind": "approval"}).json()["items"]
        assert [i["id"] for i in approvals] == [str(wrow.id)] and approvals[0]["actions"] == [
            "approve",
            "reject",
        ]
        assert lea.post(f"{MISSING}/{wrow.id}/approve").json()["status"] == "queued"
    finally:
        sam_c.__exit__(None, None, None)
        lea_c.__exit__(None, None, None)


def test_automatic_acquisition_respects_limits_and_the_shared_limiter(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any],
    seen: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    from sonara.core.errors import Conflict
    from sonara.models import Notification
    from sonara.services import acquisition

    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Automatic")
    a = _req(db, cid, "Mirage")
    b = _req(db, cid, "Dunes")
    db.commit()
    _link(db, cid)
    _media(fake, "mirageVid06", "Desert Lights - Mirage", "desert lights mirage")
    _media(fake, "dunesVid002", "Desert Lights - Dunes", "desert lights dunes")
    # off by default: the pass does nothing, and a collection can't be set to automatic
    assert acquire.run_due(db) == {"skipped": "auto_acquire_off"}
    assert admin.patch(f"{BASE}/{cid}", json={"acquisition_mode": "auto"}).status_code == 409
    # Flow's automatic requests are not limited by Collections while its automatic acquisition is off
    owner = _user(db, "admin")
    acquisition.request(db, owner, "https://www.youtube.com/watch?v=dunesVid002", automatic=True)
    db.rollback()
    _settings(
        admin,
        auto_acquire_enabled=True,
        max_auto_acquisitions_per_day=1,
        max_auto_acquisitions_per_user_day=1,
    )
    assert admin.patch(f"{BASE}/{cid}", json={"acquisition_mode": "auto"}).status_code == 200
    db.execute(Collection.__table__.update().where(Collection.id == cid).values(monitoring="full"))  # type: ignore[attr-defined]
    db.commit()
    result = acquire.run_due(db)
    db.commit()
    assert result["requested"] == 1 and result["deferred"] == 1, result
    jobs_made = list(db.scalars(select(DownloadJob)))
    assert len(jobs_made) == 1 and jobs_made[0].automatic and jobs_made[0].origin["automatic"] is True  # type: ignore[index]
    rows = sorted((_row(db, a), _row(db, b)), key=lambda m: m.status)
    waiting = next(m for m in rows if m.deferred_reason)
    assert waiting.deferred_reason == "daily_acquisitions"
    assert waiting.next_retry_at is not None and waiting.next_retry_at > utcnow() + timedelta(hours=20)
    quota = [p for t, p in seen if t == "collection.quota_reached"]
    assert quota and quota[0]["limit"] == "daily_acquisitions" and quota[0]["maximum"] == 1
    assert db.scalar(select(Notification).where(Notification.category == "collections")) is not None
    # the next run stops before searching or requesting anything (no retry storm)
    searches = len(fake.searches)
    assert acquire.run_due(db) == {"deferred": "daily_acquisitions", "retry_at": acquire.limits.count_room(
        db, user_id=None).retry_at}  # fmt: skip
    assert len(fake.searches) == searches
    # the shared limiter: a workflow (or a Discover rule) can't go past it either
    with pytest.raises(Conflict) as refused:
        acquisition.request(db, owner, "https://www.youtube.com/watch?v=dunesVid002", automatic=True)
    assert refused.value.details["reason"] == "limit"
    db.rollback()
    from sonara.services.external_discovery import wishlist

    item = wishlist.add(db, owner, title="Dunes", artists=["Desert Lights"])
    with pytest.raises(Conflict):
        wishlist.acquire(db, owner, item, "https://www.youtube.com/watch?v=dunesVid002", automatic=True)
    db.rollback()
    # a person's own request is never limited by it
    assert admin.post(f"{MISSING}/{waiting.id}/acquire").json()["outcome"] == "requested"
    # weekly limits count the same way
    _settings(admin, max_auto_acquisitions_per_day=5, max_auto_acquisitions_per_week=5,
              max_auto_acquisitions_per_user_day=5, max_auto_acquisitions_per_user_week=1)  # fmt: skip
    room = limits.acquisition_room(db, user_id=owner.id, collection_id=cid)
    assert room.allowed == 0 and room.reason == "weekly_acquisitions" and room.scope == "user"
    # and the collection's profile caps its own week (the key a profile stores)
    from sonara.models import CollectionProfile

    _settings(admin, max_auto_acquisitions_per_user_week=5)
    profile = CollectionProfile(
        owner_id=owner.id, name="One a week", settings={"max_acquisitions_per_week": 1}
    )
    db.add(profile)
    db.flush()
    db.execute(Collection.__table__.update().where(Collection.id == cid).values(profile_id=profile.id))  # type: ignore[attr-defined]
    db.commit()
    room = limits.acquisition_room(db, user_id=owner.id, collection_id=cid)
    assert room.allowed == 0 and room.reason == "weekly_acquisitions" and room.scope == "collection"


def test_unavailable_storage_never_triggers_a_replacement(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                          dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    owned = db.scalar(select(Track).where(Track.title == "Midnight City"))
    assert owned is not None
    owned.isrc = "USRC17600009"
    owned.available = False  # its disk is unreachable
    db.execute(AudioFile.__table__.update().where(AudioFile.track_id == owned.id).values(  # type: ignore[attr-defined]
        status="missing", missing_since=utcnow()))  # fmt: skip
    cid = _collection(admin, "Unreachable")
    satisfied = _req(db, cid, "Midnight City", "M83", satisfaction="owned", satisfied_track_id=owned.id)
    wanted = _req(db, cid, "Midnight City", "M83", isrc="USRC17600009")
    db.commit()
    _link(db, cid)
    db.refresh(satisfied)
    assert satisfied.missing_recording_id is None  # owned (even if unavailable): nothing to acquire
    row = _row(db, wanted)
    _media(fake, "midnightVid", "M83 - Midnight City", "m83 midnight city")
    r = admin.post(f"{MISSING}/{row.id}/acquire").json()
    assert r["outcome"] == "already_owned" and r["status"] == "completed"
    assert fake.acquired == [] and db.scalar(select(func.count()).select_from(DownloadJob)) == 0


# --- previews and completion ---------------------------------------------------------------------------------------


def test_previews_and_confirmation(
    lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    _settings(admin, confirm_over_requirements=2)
    cid = _collection(admin, "Big one", kind="custom", definition={"notes": "v1"})
    for title in ("Mirage", "Dunes", "Oasis"):
        _req(db, cid, title)
    _req(db, cid, "Mirage again", isrc="USRC17600010")
    _req(db, cid, "Mirage again", isrc="USRC17600010", identity="isrc:USRC17600010", requirement_key="other")
    _req(db, cid, "Skipped", state="excluded")
    _req(db, cid, "Midnight City", "M83", satisfaction="owned")
    db.commit()
    r = admin.post(f"{BASE}/{cid}/complete", json={})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "preview_required"
    r = admin.post(f"{BASE}/{cid}/preview", json={"include_replication": True})
    assert r.status_code == 202, r.text
    job_id = uuid.UUID(r.json()["job"]["id"])
    again = admin.post(f"{BASE}/{cid}/preview", json={"include_replication": True}).json()["job"]
    assert again["id"] == str(job_id)  # the same rules: the same preview
    db.commit()
    assert jobs.run(job_id) == "ready"
    got = admin.get(f"/api/v1/collection-jobs/{job_id}").json()
    assert got["state"] == "ready" and got["expires_at"]
    result = got["result"]
    assert result["estimated"] is True and result["needs_confirmation"] is True
    assert result["expected"]["recordings"] == 6 and result["missing"] == 5 and result["existing"] == 1
    assert result["excluded"] == 1 and result["duplicates_avoided"]["same_recording"] == 1
    assert result["storage"]["estimated"] is True and result["storage"]["acquisition_bytes"] > 0
    assert result["cost"]["estimated"] is True and "estimate" in result["cost"]["notice"].lower()
    assert result["policies"]["mode"] == "disabled" and {q["key"] for q in result["quotas"]} >= {"server_day"}
    # the rules changed after the preview: confirming it is refused
    assert admin.patch(f"{BASE}/{cid}", json={"definition": {"notes": "v2"}}).status_code == 200
    r = admin.post(f"/api/v1/collection-jobs/{job_id}/confirm")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "preview_stale"
    # a fresh preview, confirmed: the completion starts
    fresh = uuid.UUID(admin.post(f"{BASE}/{cid}/preview", json={}).json()["job"]["id"])
    db.commit()
    assert jobs.run(fresh) == "ready"
    _media(fake, "mirageVid07", "Desert Lights - Mirage", "desert lights mirage")
    r = admin.post(f"/api/v1/collection-jobs/{fresh}/confirm")
    assert r.status_code == 202, r.text
    complete = r.json()["job"]
    assert complete["kind"] == "complete" and complete["params"]["preview_job_id"] == str(fresh)
    assert admin.post(f"/api/v1/collection-jobs/{fresh}/confirm").status_code == 409  # used once
    db.commit()
    assert jobs.run(uuid.UUID(complete["id"])) == "completed"
    done = admin.get(f"/api/v1/collection-jobs/{complete['id']}").json()["result"]
    assert done["total"] == 4 and done.get("requested") == 1, done
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 1
    # an expired preview can't be confirmed
    stale = uuid.UUID(
        admin.post(f"{BASE}/{cid}/preview", json={"include_replication": False}).json()["job"]["id"]
    )
    db.commit()
    jobs.run(stale)
    db.expire_all()
    found = db.get(jobs.CollectionJob, stale)
    assert found is not None
    found.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    r = admin.post(f"/api/v1/collection-jobs/{stale}/confirm")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "preview_expired"


def test_small_completion_needs_no_preview_and_follows_the_mode(lib: dict[str, Any], db: Session,
                                                                 fake: FakeProvider, dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Small", acquisition_mode="wishlist")
    _req(db, cid, "Mirage")
    db.commit()
    r = admin.post(f"{BASE}/{cid}/complete", json={})
    assert r.status_code == 202, r.text
    db.commit()
    assert jobs.run(uuid.UUID(r.json()["job"]["id"])) == "completed"
    db.expire_all()
    assert (
        db.scalar(select(func.count()).select_from(DownloadJob)) == 0
    )  # wishlist mode: wishlist entries only
    assert db.scalar(select(WishlistItem).where(WishlistItem.origin == "collection")) is not None
    assert (
        admin.post(f"{BASE}/{cid}/complete", json={}).status_code == 202
    )  # still missing: asking again is fine


# --- priority -------------------------------------------------------------------------------------------------------


def test_priority_weights_overrides_and_aging(lib: dict[str, Any], db: Session) -> None:
    from sonara.models import Artist, Favorite

    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Priorities")
    artist = Artist(name="Desert Lights", sort_name="Desert Lights", name_normalized="desert lights")
    db.add(artist)
    db.flush()
    old = _req(db, cid, "Old")
    fresh = _req(db, cid, "Fresh", artist_id=artist.id)
    db.add(Favorite(user_id=_user(db, "admin").id, entity_type="artist", entity_id=artist.id))
    db.commit()
    _link(db, cid)
    a, b = _row(db, old), _row(db, fresh)
    a.discovered_at = utcnow() - timedelta(days=60)
    db.commit()
    priority.recompute(db, [a.id, b.id])
    db.commit()
    assert a.priority_score == 60  # waited 60 days: 60 points, nothing else
    assert b.priority_score == 30  # the owner's favorite artist
    factors = priority.factors(db, b, viewer_id=_user(db, "admin").id)
    assert factors == {"favorite_artist": 30}
    # someone else's favorites are never shown to another person
    assert priority.factors(db, b, viewer_id=_user(db, "sam").id) == {}
    assert [i["title"] for i in admin.get(MISSING).json()["items"]] == ["Old", "Fresh"]
    r = admin.patch(f"{MISSING}/{b.id}", json={"priority_override": 90})
    assert r.status_code == 200 and r.json()["priority"] == 90 and r.json()["priority_override"] == 90
    assert [i["title"] for i in admin.get(MISSING).json()["items"]] == ["Fresh", "Old"]
    assert admin.patch(f"{MISSING}/{b.id}", json={"priority_override": 500}).status_code == 422
    assert (
        priority.job_priority(90) == 9
        and priority.job_priority(-500) == -10
        and priority.job_priority(4) == 0
    )


def test_the_longest_waiting_recording_is_never_starved(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                        dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    _settings(
        admin,
        auto_acquire_enabled=True,
        max_auto_acquisitions_per_day=1,
        max_auto_acquisitions_per_user_day=1,
    )
    cid = _collection(admin, "Fair", acquisition_mode="auto")
    db.execute(Collection.__table__.update().where(Collection.id == cid).values(monitoring="full"))  # type: ignore[attr-defined]
    old = _req(db, cid, "Mirage")
    loud = _req(db, cid, "Dunes")
    db.commit()
    _link(db, cid)
    a, b = _row(db, old), _row(db, loud)
    a.discovered_at = utcnow() - timedelta(days=5)
    b.priority_override = 100  # always louder
    db.commit()
    _media(fake, "mirageVid08", "Desert Lights - Mirage", "desert lights mirage")
    _media(fake, "dunesVid003", "Desert Lights - Dunes", "desert lights dunes")
    assert acquire.run_due(db)["requested"] == 1
    db.commit()
    assert _row(db, old).status == "queued"  # the fairness reserve goes first
    assert _row(db, loud).deferred_reason == "daily_acquisitions"


# --- missing originals, review, history, limits --------------------------------------------------------------------


def test_missing_originals_are_linked_not_duplicated(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    version = db.scalar(select(Track).where(Track.title == "Midnight City"))
    assert version is not None
    mbid = uuid.uuid4()
    db.add(MissingOriginalRecord(track_id=version.id, status="missing", original_title="Midnight City",
                                 original_artist="M83", musicbrainz_recording_id=mbid))  # fmt: skip
    cid = _collection(admin, "Originals I'm missing")
    req = _req(db, cid, "Midnight City", "M83", mbid=mbid)
    db.commit()
    _link(db, cid)
    row = _row(db, req)
    detail = admin.get(f"{MISSING}/{row.id}").json()
    assert [m["track_id"] for m in detail["missing_originals"]] == [str(version.id)]
    assert {f["factor"] for f in detail["priority_factors"]} >= {"missing_original"}
    assert db.scalar(select(func.count()).select_from(MissingOriginalRecord)) == 1


def test_review_queue_kinds_and_counts(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                       dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Review me")
    weak = _req(db, cid, "Mirage")
    db.commit()
    _link(db, cid)
    # a source that isn't close enough waits for a person (candidate)
    _media(fake, "mirageVid09", "Desert Lights - Mirage", "desert lights mirage", duration_s=212)
    r = admin.post(f"{MISSING}/{_row(db, weak).id}/acquire").json()
    assert r["outcome"] == "review", r
    # a possible recording match for what the collection expects (B1's table)
    track = db.scalar(select(Track).where(Track.title == "Midnight City"))
    assert track is not None
    expected = _req(db, cid, "Midnight City", "M83")
    db.add(
        RecordingMatch(
            identity_key=expected.identity_key, track_id=track.id, state="possible", confidence=0.85
        )
    )
    # an imported collection to review
    db.add(Collection(owner_id=_user(db, "admin").id, scope="personal", kind="custom", name="Imported",
                      needs_review=True, origin="import", state="paused"))  # fmt: skip
    db.commit()
    counts = admin.get(f"{BASE}/review/counts").json()
    assert counts == {"match": 1, "candidate": 1, "approval": 0, "import": 1, "total": 3}
    merged = admin.get(f"{BASE}/review").json()["items"]
    assert sorted(i["kind"] for i in merged) == ["candidate", "import", "match"]
    match = next(i for i in merged if i["kind"] == "match")
    assert match["actions"] == ["confirm", "reject"] and match["collection_id"] == str(cid)
    assert admin.get(f"{BASE}/review", params={"kind": "nope"}).status_code == 422
    # a person accepts the candidate: it's requested
    approved = admin.post(f"{MISSING}/{_row(db, weak).id}/approve").json()
    assert approved["status"] == "queued"
    assert admin.get(f"{BASE}/review/counts").json()["candidate"] == 0


def test_ignore_and_restore(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Ignorable")
    req = _req(db, cid, "Mirage")
    db.commit()
    _link(db, cid)
    row = _row(db, req)
    r = admin.post(f"{MISSING}/{row.id}/ignore").json()
    assert r["status"] == "ignored"
    assert admin.get(MISSING).json()["items"] == []
    assert [i["id"] for i in admin.get(MISSING, params={"status": "ignored,excluded"}).json()["items"]] == [
        str(row.id)
    ]
    bulk = admin.post(
        f"{MISSING}/actions", json={"ids": [str(row.id), str(uuid.uuid4())], "action": "restore"}
    ).json()
    assert [i["ok"] for i in bulk["items"]] == [True, False]
    assert _row(db, req).status == "missing"
    # requirements a person excluded make their recording "excluded" (not wanted by anyone else)
    req.state = "excluded"
    db.commit()
    _link(db, cid)
    assert _row(db, req).status == "excluded"
    req.state = "eligible"
    db.commit()
    _link(db, cid)
    assert _row(db, req).status == "missing"


def test_search_is_budgeted_and_unavailable_needs_repeated_empty_searches(
    lib: dict[str, Any], db: Session, fake: FakeProvider, seen: list[tuple[str, dict[str, Any]]]
) -> None:
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Rare")
    req = _req(db, cid, "Nowhere")
    db.commit()
    _link(db, cid)
    row = _row(db, req)
    r = admin.post(f"{MISSING}/{row.id}/search").json()
    assert r["status"] == "missing" and "No source" in r["message"]
    assert admin.post(f"{MISSING}/{row.id}/search").json()["message"] == "It was searched a moment ago."
    m = _row(db, req)
    for _ in range(2):
        m.last_searched_at = utcnow() - timedelta(hours=1)
        db.commit()
        admin.post(f"{MISSING}/{row.id}/search")
        db.refresh(m)
    assert m.status == "unavailable" and m.empty_searches == 3
    unavailable = [p for t, p in seen if t == "collection.requirement_unavailable"]
    assert unavailable and unavailable[0]["reason"] == "no_source" and unavailable[0]["title"] == "Nowhere"
    # a provider that fails is "temporarily unavailable", never "unavailable"
    other = _req(db, cid, "Elsewhere")
    db.commit()
    _link(db, cid)
    o = _row(db, other)

    def broken(query: str, *, limit: int) -> list[Any]:
        raise AcquisitionError("YouTube is down", "transient")

    fake.search = broken  # type: ignore[method-assign]
    admin.post(f"{MISSING}/{o.id}/search")
    db.refresh(o)
    assert o.status == "temporarily_unavailable" and o.failure is not None and o.failure["kind"] == "provider"


def test_catalog_budget_and_download_rate(lib: dict[str, Any], db: Session) -> None:
    from sonara.core.redis import get_redis
    from sonara.providers.acquisition.base import DOWNLOAD_RATE_BPS
    from sonara.providers.acquisition.ytdlp import YtDlpProvider
    from sonara.services import acquisition

    admin: ApiClient = lib["admin"]
    get_redis().delete(limits._catalog_key())
    _settings(admin, catalog_requests_per_run=3, catalog_requests_per_day=4)
    budget = limits.catalog_budget(db)
    assert (budget.run_left, budget.day_left) == (3, 4)
    assert limits.spend_catalog(db, budget, 2) and not limits.spend_catalog(db, budget, 2)
    assert limits.spend_catalog(db, budget, 1)
    assert limits.catalog_budget(db).day_left == 1  # shared by every run today
    other = limits.catalog_budget(db)
    assert limits.spend_catalog(db, other, 1) and not limits.spend_catalog(db, other, 1)
    get_redis().delete(limits._catalog_key())
    # automatic downloads get the bandwidth cap; a person's own downloads don't
    _settings(admin, max_download_mbps=8)
    job = DownloadJob(
        job_key="k", provider="youtube", source_kind="video", source_id="x", source_url="u", automatic=True
    )
    assert acquisition._download_rate(db, job) == 1_000_000
    job.automatic, job.origin = False, {"kind": "collection", "automatic": False}
    assert acquisition._download_rate(db, job) is None
    token = DOWNLOAD_RATE_BPS.set(1_000_000)
    try:
        assert YtDlpProvider._rate_args() == ["--limit-rate", "1000000"]
    finally:
        DOWNLOAD_RATE_BPS.reset(token)
    assert YtDlpProvider._rate_args() == []


def test_scans_ask_for_a_reconcile_only_when_collections_exist(lib: dict[str, Any], db: Session,
                                                               dispatched: list[tuple[str, dict[str, Any]]],
                                                               music_dir: Any) -> None:  # fmt: skip
    from sonara.models import LibraryScan
    from sonara.services.library import scanner
    from tests.audio import make_mp3

    admin: ApiClient = lib["admin"]
    existing = music_dir / "Existing"

    def scan(title: str) -> list[str]:
        make_mp3(existing / f"{title}.mp3", title=title, artist="M83", album="Hurry Up", seconds=30)
        dispatched.clear()
        assert admin.post("/api/v1/library/scan", json={}).status_code == 202
        for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
            scanner.run_scan(scan_id)
        return [name for name, _ in dispatched]

    assert "collections.reconcile" not in scan("Wait")
    _collection(admin, "Any")
    assert "collections.reconcile" in scan("Outro")


def test_reconcile_job_for_large_imports(lib: dict[str, Any], db: Session, dispatched: list[Any]) -> None:
    admin: ApiClient = lib["admin"]
    cid = _collection(admin, "Bulk")
    req = _req(db, cid, "Mirage", isrc="USRC17607839")
    db.commit()
    _link(db, cid)
    tracks = [
        Track(title=f"T{i}", title_normalized=f"t{i}", search_text=f"t{i}")
        for i in range(missing.IMPORT_INLINE)
    ]
    tracks.append(Track(title="Mirage", title_normalized="mirage", isrc="USRC17607839", search_text="mirage"))
    db.add_all(tracks)
    db.flush()
    assert missing.on_tracks_imported(db, [t.id for t in tracks]) == 0  # too many: a job does it
    db.commit()
    job = db.scalar(select(jobs.CollectionJob).where(jobs.CollectionJob.kind == "reconcile"))
    assert job is not None
    assert jobs.run(job.id) == "completed"
    assert _row(db, req).status == "completed"


def test_alternative_versions_respect_reverse_discovery_limits(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                               dispatched: list[Any],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.models import Composition, RecordingRelationship, RecordingVersionAssignment
    from sonara.services.external_discovery import policy as discovery_policy

    admin: ApiClient = lib["admin"]
    _settings(admin, auto_acquire_enabled=True, max_versions_per_composition=1)
    # the owner's Discover policy for other versions caps the collection's mode (here it allows automatic)
    monkeypatch.setattr(discovery_policy, "policy", lambda db, user: discovery_policy.Policy(mode="auto"))
    song = Composition(title="Mirage", title_normalized="mirage")
    db.add(song)
    db.flush()
    owned = db.scalar(select(Track).where(Track.title == "Midnight City"))
    assert owned is not None
    db.add(
        RecordingRelationship(
            track_id=owned.id, kind="recording_of", composition_id=song.id, status="confirmed"
        )
    )
    db.add(RecordingVersionAssignment(track_id=owned.id, version_slug="nightcore", status="confirmed"))
    cid = _collection(admin, "Nightcore", acquisition_mode="auto")
    db.execute(Collection.__table__.update().where(Collection.id == cid).values(monitoring="full"))  # type: ignore[attr-defined]
    key = keys.identity_key(composition_id=song.id, versions=["nightcore"])
    req = _req(db, cid, "Mirage", identity=key, composition_id=song.id)
    db.commit()
    _link(db, cid)
    row = _row(db, req)
    assert row.required_version == "nightcore"  # read from the composition identity
    _media(fake, "mirageNc001", "Desert Lights - Mirage (Nightcore)", "desert lights mirage (nightcore)")
    result = acquire.run_due(db)
    db.commit()
    assert result.get("deferred") == 1 and _row(db, req).deferred_reason == "versions_per_composition"
    # the person's own Discover limits for other versions apply too
    _settings(admin, max_versions_per_composition=5)
    _row(db, req).next_retry_at = None
    db.commit()
    monkeypatch.setattr(
        discovery_policy, "policy", lambda db, user: discovery_policy.Policy(mode="auto", per_day=0)
    )
    acquire.run_due(db)
    db.commit()
    assert _row(db, req).deferred_reason == "daily_version_acquisitions"
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0
    # within the limits, the nightcore version wanted is requested (a version is fine when it's the one wanted)
    monkeypatch.setattr(discovery_policy, "policy", lambda db, user: discovery_policy.Policy(mode="auto"))
    _row(db, req).next_retry_at = None
    db.commit()
    result = acquire.run_due(db)
    db.commit()
    assert result.get("requested") == 1, (result, _row(db, req).status, _row(db, req).source_candidates)
