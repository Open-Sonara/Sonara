"""Phase 43: how often someone watched a video (``video_plays``), and the privacy of the server's own records: what's
in a person's export, what goes with their history, and what stays when their account is deleted."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AcquisitionLog,
    Device,
    MusicVideo,
    Track,
    TransferUsageRecord,
    User,
    VideoPlay,
)
from sonara.services import demo
from sonara.services.storage import metering
from sonara.services.vault import deletions
from sonara.services.videos import plays
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import make_user
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def video(admin: ApiClient, db: Session) -> MusicVideo:
    row = MusicVideo(title="Open Road", artist="Highway Band", source_kind="youtube", source_ref="abcdefghijk",
                     duration_ms=200_000)  # fmt: skip
    db.add(row)
    db.commit()
    return row


def _all(db: Session) -> list[tuple[uuid.UUID, int]]:
    db.expire_all()
    return [(p.user_id, p.plays) for p in db.scalars(select(VideoPlay).order_by(VideoPlay.plays.desc()))]


def _earlier(db: Session, **delta: int) -> None:
    db.execute(update(VideoPlay).values(last_at=VideoPlay.last_at - timedelta(**delta)))
    db.commit()


def test_watching_a_video_counts_once_per_play(
    admin: ApiClient, client: TestClient, db: Session, video: MusicVideo
) -> None:
    url = f"{API}/videos/{video.id}/plays"
    assert admin.get(f"{API}/videos/{video.id}").json()["counts_after_ms"] == 30_000
    assert admin.post(url).json() == {"counted": True}
    assert admin.post(url).json() == {"counted": False}  # sent twice: nobody watches 30 seconds in no time
    _earlier(db, minutes=10)
    assert admin.post(url).json() == {"counted": True}
    sam, sam_id = make_user(admin, client, "sam")
    assert sam.post(url).json() == {"counted": True}
    me = db.scalars(select(User.id).where(User.username == "admin")).one()
    assert _all(db) == [(me, 2), (uuid.UUID(sam_id), 1)]

    (mine,) = plays.of(db, me)
    assert (mine["title"], mine["plays"]) == ("Open Road", 2)
    total = plays.totals(db, [video.id, uuid.uuid4()])
    assert list(total) == [video.id] and total[video.id].plays == 3 and total[video.id].last_at

    assert admin.post(f"{API}/videos/{uuid.uuid4()}/plays").status_code == 404
    key = admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:write"]}).json()["token"]
    other = TestClient(client.app, base_url="http://testserver")
    assert other.post(url).status_code == 401
    assert other.post(url, headers={"Authorization": f"Bearer {key}"}).status_code == 403
    db.delete(db.get(MusicVideo, video.id))
    db.commit()
    assert _all(db) == []


def test_how_long_a_video_must_be_watched(admin: ApiClient, db: Session) -> None:
    """The rule plays of songs follow: 30 seconds or half of it, whichever is less (both are settings)."""
    assert plays.counts_after_ms(db, None) == 30_000
    assert plays.counts_after_ms(db, 20_000) == 10_000 and plays.counts_after_ms(db, 600_000) == 30_000
    settings = admin.get(f"{API}/settings").json()["insights"]
    changed = settings | {"play_min_seconds": 100, "play_min_percent": 25}
    assert admin.put(f"{API}/settings/insights", json=changed).status_code == 200
    assert plays.counts_after_ms(db, 200_000) == 50_000


def test_nothing_is_counted_in_private(
    admin: ApiClient, client: TestClient, db: Session, video: MusicVideo
) -> None:
    """A running count can't leave a private session out afterwards, as the history can."""
    url = f"{API}/videos/{video.id}/plays"
    sam, _ = make_user(admin, client, "sam")
    assert sam.put(f"{API}/me/public-profile", json={"private_minutes": 60}).status_code == 200
    assert sam.post(url).json() == {"counted": False}
    assert sam.put(f"{API}/me/public-profile", json={"private_minutes": 0}).status_code == 200
    db.execute(update(User).where(User.username == "sam").values(history_enabled=False))
    db.commit()
    assert sam.post(url).json() == {"counted": False} and _all(db) == []


def test_video_plays_go_with_the_history(
    admin: ApiClient, client: TestClient, db: Session, video: MusicVideo
) -> None:
    url, sam, sam_id = f"{API}/videos/{video.id}/plays", *make_user(admin, client, "sam")
    for api in (admin, sam):
        assert api.post(url).json() == {"counted": True}
    _earlier(db, days=2)
    yesterday = (utcnow() - timedelta(days=1)).isoformat()
    assert sam.delete(f"{API}/me/history", params={"since": yesterday}).status_code == 204
    assert len(_all(db)) == 2  # watched before that
    week = (utcnow() - timedelta(days=7)).isoformat()
    assert sam.delete(f"{API}/me/history", params={"since": week}).status_code == 204
    me = db.scalars(select(User.id).where(User.username == "admin")).one()
    assert _all(db) == [(me, 1)]
    sam.post(url)
    assert sam.delete(f"{API}/me/history").status_code == 204 and _all(db) == [(me, 1)]

    # an older backup brings it back; the deletion is done again, and what was watched since stays
    at = utcnow()
    other = MusicVideo(title="Other", source_kind="youtube", source_ref="bbbbbbbbbbb")
    db.add(other)
    db.flush()
    db.add_all([VideoPlay(video_id=video.id, user_id=uuid.UUID(sam_id), plays=4, last_at=at - timedelta(hours=3)),
                VideoPlay(video_id=other.id, user_id=uuid.UUID(sam_id), plays=1, last_at=at + timedelta(hours=3))])  # fmt: skip
    db.commit()
    deletions._apply_history(db, {"user_id": sam_id}, at, replaced=True)
    db.commit()
    assert _all(db) == [(me, 1), (uuid.UUID(sam_id), 1)]


def _transfer(db: Session, user_id: uuid.UUID, size: int, *, device: uuid.UUID | None = None,
              day: date | None = None) -> None:  # fmt: skip
    db.add(TransferUsageRecord(day=day or utcnow().date(), user_id=user_id, device_id=device, media_type="audio",
                               traffic_class="interactive", delivery="local", network="local", exact_bytes=size,
                               requests=1))  # fmt: skip
    db.commit()


def _traffic(db: Session) -> list[tuple[Any, Any, int, int]]:
    db.expire_all()
    return sorted(((r.user_id, r.device_id, r.exact_bytes, r.requests) for r in db.scalars(select(TransferUsageRecord))),
                  key=lambda r: r[2])  # fmt: skip


def test_the_export_has_the_servers_records_of_a_person_and_nobody_elses(
    admin: ApiClient, client: TestClient, db: Session, video: MusicVideo
) -> None:
    sam, raw = make_user(admin, client, "sam")
    sam_id = uuid.UUID(raw)
    me = db.scalars(select(User.id).where(User.username == "admin")).one()
    track = Track(title="Neon Rain", title_normalized="neon rain")
    device = Device(user_id=sam_id, name="Kitchen", device_type="speaker", group_name="Downstairs")
    db.add_all([track, device])
    db.flush()
    db.add_all([AcquisitionLog(event="completed", provider="youtube", requester_id=sam_id, track_id=track.id, bytes=5),
                AcquisitionLog(event="failed", provider="youtube", requester_id=me, failure_kind="policy")])  # fmt: skip
    db.commit()
    assert sam.post(f"{API}/videos/{video.id}/plays").json()["counted"]
    _transfer(db, sam_id, 100, device=device.id)
    _transfer(db, me, 7777)

    mine = json.loads(sam.get(f"{API}/me/export").text)
    assert [(d["name"], d["group"]) for d in mine["devices"]] == [("Kitchen", "Downstairs")]
    assert [(v["title"], v["plays"], v["source"]) for v in mine["video_plays"]] == [
        ("Open Road", 1, "youtube")
    ]
    assert mine["transfers"] == [{"day": utcnow().date().isoformat(), "device": "Kitchen", "media": "audio",
                                  "purpose": "interactive", "delivery": "local", "network": "local", "bytes": 100,
                                  "estimated_bytes": 0, "requests": 1, "signed_links": 0}]  # fmt: skip
    (download,) = mine["downloads"]
    assert (download["event"], download["track"], download["asked_by"]) == (
        "completed",
        "Neon Rain",
        "person",
    )
    assert "7777" not in json.dumps(mine)
    theirs = json.loads(admin.get(f"{API}/me/export").text)
    assert theirs["video_plays"] == [] and [t["bytes"] for t in theirs["transfers"]] == [7777]
    assert [d["failure"] for d in theirs["downloads"]] == ["policy"]


def test_a_deleted_account_leaves_totals_without_the_person(
    admin: ApiClient, client: TestClient, db: Session, video: MusicVideo
) -> None:
    """II8: the rows kept the id of an account that was gone."""
    sam, raw = make_user(admin, client, "sam")
    me, sam_id, device = (
        db.scalars(select(User.id).where(User.username == "admin")).one(),
        uuid.UUID(raw),
        uuid.uuid4(),
    )
    sam.post(f"{API}/videos/{video.id}/plays")
    assert sam.post(f"{API}/devices", json={"name": "Phone"}).status_code == 201
    _transfer(db, me, 5)
    _transfer(db, sam_id, 100)
    _transfer(db, sam_id, 1000, device=device)
    metering.record_transfer(location_id=None, user_id=sam_id, traffic_class="interactive", delivery="local",
                             network="local", exact_bytes=20_000, requests=1)  # fmt: skip
    recent_database_point()  # Sonara Vault wants one before an account is deleted
    gone = admin.delete(f"{API}/users/{sam_id}")
    assert gone.status_code == 204, gone.text
    assert _traffic(db) == [(me, None, 5, 1), (None, None, 1100, 2)]
    metering.flush(db)  # what was still being counted goes the same way
    db.commit()
    assert _traffic(db) == [(me, None, 5, 1), (None, None, 21_100, 3)]
    assert _all(db) == [] and db.scalar(select(Device.id)) is None

    _transfer(
        db, uuid.uuid4(), 3, day=utcnow().date() - timedelta(days=1)
    )  # an account removed some other way
    metering.forget(db)
    db.commit()
    assert [(u, n) for u, _, n, _ in _traffic(db)] == [(None, 3), (me, 5), (None, 21_100)]


def test_the_same_for_demo_guests_and_accounts_deleted_again_after_a_restore(
    admin: ApiClient, client: TestClient, db: Session
) -> None:
    guest = User(username="guest-1", display_name="Guest", password_hash="x", kind=demo.GUEST_KIND)
    db.add(guest)
    db.commit()
    _transfer(db, guest.id, 10)
    demo.remove(db, guest)
    db.commit()
    assert _traffic(db) == [(None, None, 10, 1)]
    _, raw = make_user(admin, client, "sam")
    _transfer(db, uuid.UUID(raw), 100)
    deletions._apply_user(db, uuid.UUID(raw), {"id": "x"}, [])
    db.commit()
    assert _traffic(db) == [(None, None, 110, 2)]


def test_the_privacy_page_says_what_stays(admin: ApiClient) -> None:
    r = admin.get(f"{API}/vault/privacy")
    assert r.status_code == 200, r.text
    assert "daily totals" in r.json()["account_deletion"]
