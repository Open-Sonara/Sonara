"""Phase 34, stream authorization: allowances on the stream path (exact on files and proxied streams, estimated on
direct links), allowances surviving restarts, the ordered fallback (local and cached copies, an authorized paid
fallback, emergency bytes, administrator approval) without breaking outage failover, stream leases, rate limits,
protective actions, the budget suspension, ``/stream-info`` and the administration API. Against moto's S3 server for
remote copies; nothing contacts the internet."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import (
    Notification,
    StorageLocation,
    StorageProtectiveAction,
    TransferAllowanceCounter,
    User,
)
from sonara.services.storage import costs, enforce, protection, quota, streams
from tests.helpers import ApiClient
from tests.integration import test_storage_streaming as streaming_tests
from tests.integration.test_storage_streaming import (
    audio_of,
    cache_copy,
    make_user,
    read_cache_table,
    replica,
    set_location,
    take_down,
    to_cloud,
)

pytestmark = pytest.mark.integration
API = "/api/v1"

# Fixtures shared with the streaming tests: an administrator, three scanned local tracks, a remote library root.
admin = streaming_tests.admin
library = streaming_tests.library
cloud = streaming_tests.cloud
_remove_cache_files = streaming_tests._remove_cache_files


@pytest.fixture(autouse=True)
def _forget_enforcement() -> None:
    enforce.invalidate()


def allowance(admin: ApiClient, **fields: Any) -> dict[str, Any]:
    body = {"name": fields.pop("name", "Test allowance"), "scope": "installation", **fields}
    r = admin.post(f"{API}/storage/allowances", json=body)
    assert r.status_code == 201, r.text
    enforce.invalidate()
    return dict(r.json())


def stream(client: ApiClient, track_id: str, **params: Any) -> Any:
    headers = params.pop("headers", None)
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return client.get(f"{API}/tracks/{track_id}/stream" + (f"?{query}" if query else ""), headers=headers)


def file_size(db: Session, track_id: str) -> int:
    return int(audio_of(db, track_id).size_bytes or 0)


# --- nothing configured -----------------------------------------------------------------------------------------------


def test_a_local_only_server_without_allowances_streams_as_before(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    r = stream(admin, library["Alpha"])
    assert r.status_code == 200 and len(r.content) == file_size(db, library["Alpha"])
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert not {"prefetch_allowed", "quality_hint", "enforcement", "remaining_bytes"} & set(info)
    leftovers = {
        k for k in get_redis().scan_iter("sonara:*") if k.startswith(("sonara:quota", "sonara:streams"))
    }
    # no lease and no counter; only the number of streams playing is kept (Phase 43), under ids that say nothing
    assert leftovers <= {"sonara:streams:z:seen", "sonara:streams:z:seen-remote"}
    from sonara.services.storage import streams

    assert streams.listing() == [] and streams.sample() in {(1, 0), (1, 1)}


# --- allowances on files Sonara sends -----------------------------------------------------------------------------------


def test_a_daily_allowance_counts_local_files_exactly_and_refuses_when_used_up(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    size = file_size(db, library["Alpha"])
    made = allowance(admin, name="Daily", scope="installation", deliveries="all", period="day",
                     transfer_bytes=size + size // 2, actions=[])  # fmt: skip
    first = stream(admin, library["Alpha"])
    assert first.status_code == 200 and len(first.content) == size
    second = stream(admin, library["Alpha"])  # cut where the allowance ends
    assert len(second.content) == size // 2
    refused = stream(admin, library["Alpha"])
    assert refused.status_code == 403
    error = refused.json()["error"]
    assert error["code"] == "quota_exhausted" and "Daily" in error["message"]
    assert error["details"]["reason"] == "quota_exhausted" and error["details"]["enforcement"] == "strict"
    assert "what_to_do" in error["details"] and error["details"]["resets_at"]
    usage = admin.get(f"{API}/storage/allowances/{made['id']}/usage").json()["items"]
    assert usage[0]["used_bytes"] == size + size // 2 and usage[0]["exhausted"] is True
    note = db.scalar(
        select(Notification).where(Notification.data["kind"].astext == "storage_allowance_exhausted")
    )
    assert note is not None  # administrators heard about it once


def test_allowances_survive_a_restart_and_the_loss_of_redis(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    size = file_size(db, library["Alpha"])
    made = allowance(admin, scope="installation", deliveries="all", period="month", transfer_bytes=size * 2,
                     actions=[])  # fmt: skip
    assert stream(admin, library["Alpha"]).status_code == 200
    assert quota.flush(db) == 1  # storage.enforcement mirrors the counters every minute
    db.commit()
    row = db.scalar(
        select(TransferAllowanceCounter).where(TransferAllowanceCounter.allowance_id == uuid.UUID(made["id"]))
    )
    assert row is not None and row.used_bytes == size
    get_redis().flushall()  # Redis lost everything; the process restarted
    enforce.invalidate()
    assert len(stream(admin, library["Alpha"]).content) == size  # seeded from Postgres: the second play fits
    assert stream(admin, library["Alpha"]).status_code == 403  # and the third doesn't


def test_a_role_allowance_per_user_gives_everyone_their_own_counter(
    app: Any, admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    size = file_size(db, library["Alpha"])
    listener = make_user(app, admin, db, "listener", roles=("user",))
    role_id = next(r["id"] for r in admin.get(f"{API}/roles").json()["items"] if r["code"] == "user")
    allowance(admin, scope="role", scope_id=role_id, per_user=True, deliveries="all", period="week",
              transfer_bytes=size, actions=[])  # fmt: skip
    assert stream(listener, library["Alpha"]).status_code == 200
    assert stream(listener, library["Alpha"]).status_code == 403
    assert stream(admin, library["Alpha"]).status_code == 200  # the administrator isn't in the role


def test_cloud_allowances_never_count_music_on_this_server(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    allowance(admin, scope="installation", deliveries="cloud", transfer_bytes=10, actions=[])
    for _ in range(3):
        assert stream(admin, library["Alpha"]).status_code == 200


# --- remote copies: exact when proxied, estimated when direct ---------------------------------------------------------


def test_a_proxied_stream_is_bounded_by_the_allowance(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    allowance(
        admin, scope="location", scope_id=cloud["location"]["id"], transfer_bytes=len(data) + 1000, actions=[]
    )
    assert stream(admin, library["Alpha"]).content == data
    tail = stream(admin, library["Alpha"], headers={"Range": "bytes=0-"})
    assert tail.status_code == 206 and tail.headers["content-range"] == f"bytes 0-999/{len(data)}"
    assert tail.content == data[:1000]
    refused = stream(admin, library["Alpha"], headers={"Range": "bytes=1000-"})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "quota_exhausted"


def test_direct_links_are_estimated_once_per_link_lifetime(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    set_location(admin, cloud["location"]["id"], streaming_mode="direct")
    made = allowance(admin, scope="location", scope_id=cloud["location"]["id"], transfer_bytes=len(data) * 3,
                     actions=[])  # fmt: skip
    for _ in range(3):  # the player asks again for ranges and seeks: counted once
        r = admin.client.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False)
        assert r.status_code == 307
    usage = admin.get(f"{API}/storage/allowances/{made['id']}/usage").json()["items"][0]
    assert usage["used_bytes"] == len(data) and usage["requests"] == 3
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert info["enforcement"] == "estimated" and info["remaining_bytes"] == len(data) * 2


def test_force_proxy_streams_through_sonara_when_the_allowance_runs_low(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    set_location(admin, cloud["location"]["id"], streaming_mode="direct")
    allowance(admin, scope="location", scope_id=cloud["location"]["id"], transfer_bytes=len(data) * 10,
              low_percent=50, actions=["force_proxy"])  # fmt: skip
    assert (
        admin.client.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False).status_code == 307
    )
    counter = quota.key_for(db, user=None, device_id=None, location=db.get(StorageLocation,
                            uuid.UUID(cloud["location"]["id"])), delivery="direct")  # fmt: skip
    get_redis().hset(counter.counters[0].key, "used", len(data) * 6)  # 40 % left
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert info["enforcement"] == "strict"
    r = admin.client.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False)
    assert r.status_code == 200 and r.content == data  # proxied: counted exactly from here on


def test_reduce_quality_hints_a_lower_quality_while_some_allowance_remains(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    size = file_size(db, library["Charlie"])
    allowance(admin, scope="installation", deliveries="all", transfer_bytes=size * 10, low_percent=50,
              reduced_quality="standard", actions=["reduce_quality"])  # fmt: skip
    info = admin.get(f"{API}/tracks/{library['Charlie']}/stream-info").json()
    assert "quality_hint" not in info and info["prefetch_allowed"] is True  # plenty left
    key = quota.key_for(db, user=None, device_id=None, location=None, delivery="local")
    get_redis().hset(key.counters[0].key, "used", size * 6)  # 40 % left
    info = admin.get(f"{API}/tracks/{library['Charlie']}/stream-info").json()
    assert info["quality_hint"] == "standard" and info["remaining_bytes"] == size * 4


# --- the ordered fallback ---------------------------------------------------------------------------------------------


def test_prefer_local_plays_the_cached_copy_when_the_cloud_allowance_is_used_up(
    admin: ApiClient,
    library: dict[str, str],
    cloud: dict[str, Any],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    audio = audio_of(db, library["Alpha"])
    allowance(admin, scope="location", scope_id=cloud["location"]["id"], transfer_bytes=100, actions=[])
    assert stream(admin, library["Alpha"]).status_code in (200, 206)  # the first 100 bytes, then it's used up
    assert stream(admin, library["Alpha"]).status_code == 403
    cache_copy(db, audio, data)
    read_cache_table(monkeypatch, db, audio)
    # the cache comes first in copy order anyway: a cached copy is never counted against a cloud allowance
    assert stream(admin, library["Alpha"]).content == data


def test_the_paid_fallback_flag_decides_whether_another_provider_may_serve(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, moto_s3: str
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    other = replica(admin, moto_s3, db, audio_of(db, library["Alpha"]), data)
    set_location(admin, cloud["location"]["id"], priority=1)
    set_location(admin, other["location"]["id"], priority=50)
    allowance(admin, name="Primary bucket", scope="location", scope_id=cloud["location"]["id"], transfer_bytes=10,
              actions=["prefer_local", "other_location"])  # fmt: skip
    stream(admin, library["Alpha"])  # uses up the 10 bytes
    refused = stream(admin, library["Alpha"])
    assert refused.status_code == 403  # never silently switched to another paid provider
    set_location(admin, other["location"]["id"], paid_fallback=True)
    enforce.invalidate()
    assert stream(admin, library["Alpha"]).content == data  # authorized: the replica plays


def test_outage_failover_still_works_when_allowances_exist(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, moto_s3: str
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    replica(admin, moto_s3, db, audio_of(db, library["Alpha"]), data)
    allowance(admin, scope="location", scope_id=cloud["location"]["id"], transfer_bytes=10**9, actions=[])
    take_down(admin, cloud["provider"]["id"])
    assert stream(admin, library["Alpha"]).content == data  # the replica, as before (no paid_fallback needed)


def test_the_emergency_allowance_keeps_playback_going(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    size = file_size(db, library["Alpha"])
    allowance(admin, scope="installation", deliveries="all", transfer_bytes=size, emergency_bytes=size,
              actions=["emergency"])  # fmt: skip
    assert stream(admin, library["Alpha"]).status_code == 200
    assert len(stream(admin, library["Alpha"]).content) == size  # from the emergency bytes
    assert stream(admin, library["Alpha"]).status_code == 403  # those are used up too
    notes = db.scalars(
        select(Notification).where(Notification.data["kind"].astext == "storage_allowance_emergency")
    )
    assert len(list(notes)) == 1


def test_administrator_approval(admin: ApiClient, library: dict[str, str], db: Session) -> None:
    size = file_size(db, library["Alpha"])
    made = allowance(
        admin, scope="installation", deliveries="all", transfer_bytes=size, actions=["require_approval"]
    )
    assert stream(admin, library["Alpha"]).status_code == 200
    refused = stream(admin, library["Alpha"])
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "approval_required"
    db.expire_all()
    usage = admin.get(f"{API}/storage/allowances/{made['id']}/usage").json()["items"]
    assert usage[0]["approval_requested_at"] is not None
    assert admin.get(f"{API}/storage/allowances").json()["items"][0]["approvals_waiting"] == 1
    granted = admin.post(f"{API}/storage/allowances/{made['id']}/grant", json={"subject": "*", "bytes": size})
    assert granted.status_code == 200 and granted.json()["granted_bytes"] == size
    assert stream(admin, library["Alpha"]).status_code == 200  # approved for the rest of the period


def test_exhaustion_restrictions(admin: ApiClient, library: dict[str, str], db: Session) -> None:
    size = file_size(db, library["Alpha"])
    allowance(admin, scope="installation", deliveries="all", transfer_bytes=size,
              actions=["prefer_local", "disable_prefetch", "block_offline", "pause_background"])  # fmt: skip
    assert stream(admin, library["Alpha"]).status_code == 200
    prefetch = stream(admin, library["Bravo"], purpose="prefetch")
    assert prefetch.status_code == 403 and prefetch.json()["error"]["code"] == "prefetch_disabled"
    offline = stream(admin, library["Bravo"], purpose="offline")
    assert offline.status_code == 403 and offline.json()["error"]["code"] == "offline_disabled"
    location = db.scalars(select(StorageLocation)).first()
    assert location is not None and not costs.background_allowed(db, location)


def test_videos_can_be_restricted_when_an_allowance_runs_out(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    from sonara.models import VideoFile

    size = file_size(db, library["Alpha"])
    allowance(admin, scope="installation", deliveries="all", transfer_bytes=size, actions=["restrict_video"])
    stream(admin, library["Alpha"])
    user = db.scalars(select(User)).first()
    decision = quota.decide(db, user=user, device_id=None, track_or_video=VideoFile(), location=None,
                            purpose="stream", delivery="local")  # fmt: skip
    assert not decision.allow and decision.code == "video_restricted"


# --- leases and rate limits -------------------------------------------------------------------------------------------


def test_simultaneous_streams_are_limited_per_device(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    allowance(admin, scope="installation", per_user=True, deliveries="all", max_streams=1, actions=[])
    one, two = uuid.uuid4(), uuid.uuid4()
    assert stream(admin, library["Alpha"], device_id=one).status_code == 200
    assert (
        stream(admin, library["Bravo"], device_id=one).status_code == 200
    )  # the same device, the next track
    assert (
        stream(admin, library["Alpha"], device_id=two, purpose="prefetch").status_code == 200
    )  # not a stream
    assert admin.client.head(f"{API}/tracks/{library['Alpha']}/stream?device_id={two}").status_code == 200
    refused = stream(admin, library["Alpha"], device_id=two)
    assert refused.status_code == 429 and refused.json()["error"]["code"] == "stream_limit"
    assert refused.headers["retry-after"]
    assert streams.touch(db.scalars(select(User)).one().id, uuid.UUID(library["Bravo"]), final=True) == 1
    assert stream(admin, library["Alpha"], device_id=two).status_code == 200  # the first device stopped


def test_playback_reports_keep_a_lease_alive(admin: ApiClient, library: dict[str, str], db: Session) -> None:
    allowance(admin, scope="installation", deliveries="all", max_streams=5, actions=[])
    assert stream(admin, library["Alpha"], device_id=uuid.uuid4()).status_code == 200
    r = admin.post(f"{API}/playback/events", json={"client_event_id": "e1", "track_id": library["Alpha"],
                                                   "started_at": "2026-12-01T00:00:00Z", "played_ms": 0,
                                                   "final": False})  # fmt: skip
    assert r.status_code in (200, 422)
    assert streams.active_streams() == 1


def test_stream_authorization_requests_can_be_rate_limited(admin: ApiClient, library: dict[str, str]) -> None:
    r = admin.put(f"{API}/settings/storage_protection", json={"stream_requests_per_minute": 2})
    assert r.status_code == 200, r.text
    assert stream(admin, library["Alpha"]).status_code == 200
    assert admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").status_code == 200
    limited = stream(admin, library["Alpha"])
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "rate_limited"


# --- protective actions and suspensions -------------------------------------------------------------------------------


def test_protective_actions_restrict_expire_and_can_be_lifted(
    app: Any, admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    listener = make_user(app, admin, db, "listener", roles=("user",))
    user_id = next(u["id"] for u in admin.get(f"{API}/users").json()["items"] if u["username"] == "listener")
    taken = admin.post(f"{API}/storage/protection/actions",
                       json={"user_id": user_id, "action": "restrict_account", "minutes": 30, "reason": "test"})  # fmt: skip
    assert taken.status_code == 201, taken.text
    refused = stream(listener, library["Alpha"])
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "playback_restricted"
    assert stream(admin, library["Alpha"]).status_code == 200  # only that account
    extended = admin.post(
        f"{API}/storage/protection/actions/{taken.json()['id']}/extend", json={"minutes": 30}
    )
    assert extended.status_code == 200
    assert datetime.fromisoformat(extended.json()["until"]) > datetime.fromisoformat(taken.json()["until"])
    lifted = admin.post(f"{API}/storage/protection/actions/{taken.json()['id']}/lift")
    assert lifted.status_code == 200 and lifted.json()["active"] is False
    assert stream(listener, library["Alpha"]).status_code == 200
    # expiry: an action whose time is up no longer applies
    again = admin.post(f"{API}/storage/protection/actions",
                       json={"user_id": user_id, "action": "restrict_account", "minutes": 5})  # fmt: skip
    row = db.get(StorageProtectiveAction, uuid.UUID(again.json()["id"]))
    assert row is not None
    from datetime import timedelta

    from sonara.core.timeutil import utcnow

    row.until = utcnow() - timedelta(seconds=1)
    db.commit()
    enforce.invalidate()
    assert stream(listener, library["Alpha"]).status_code == 200
    actions = admin.get(f"{API}/storage/protection/actions?include_ended=true").json()["items"]
    assert {a["action"] for a in actions} == {"restrict_account"} and not any(a["active"] for a in actions)


def test_require_reauth_ends_the_account_sign_ins(
    app: Any, admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    listener = make_user(app, admin, db, "listener", roles=("user",))
    user_id = next(u["id"] for u in admin.get(f"{API}/users").json()["items"] if u["username"] == "listener")
    r = admin.post(f"{API}/storage/protection/actions",
                   json={"user_id": user_id, "action": "require_reauth", "minutes": 5})  # fmt: skip
    assert r.status_code == 201 and r.json()["details"]["sessions_ended"] >= 1
    assert stream(listener, library["Alpha"]).status_code == 401


def test_suspended_cloud_playback_falls_back_to_the_cache_or_says_so(
    admin: ApiClient,
    library: dict[str, str],
    cloud: dict[str, Any],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    r = admin.post(f"{API}/storage/protection/actions", json={"action": "suspend_cloud", "minutes": 60})
    assert r.status_code == 201, r.text
    refused = stream(admin, library["Alpha"])
    assert refused.status_code == 503 and refused.json()["error"]["code"] == "cloud_playback_suspended"
    assert stream(admin, library["Bravo"]).status_code == 200  # music on this server still plays
    audio = audio_of(db, library["Alpha"])
    assert audio.status == "present"  # never marked missing
    cache_copy(db, audio, data)
    read_cache_table(monkeypatch, db, audio)
    assert stream(admin, library["Alpha"]).content == data
    status = admin.get(f"{API}/storage/protection").json()
    assert status["cloud_suspended"] is True and status["active"] is True


def test_the_budget_suspension_from_metering_suspends_cloud_playback(
    admin: ApiClient,
    library: dict[str, str],
    cloud: dict[str, Any],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import date

    from sonara.models import StorageBudgetState

    to_cloud(db, cloud, library["Alpha"])
    location = db.get(StorageLocation, uuid.UUID(cloud["location"]["id"]))
    assert location is not None
    # metering's budget suspended this location's provider (not the whole installation)
    state =StorageBudgetState(provider_id=location.provider_id, period_start=date(2026, 12, 1),
                               period_end=date(2027, 1, 1), suspended=True)  # fmt: skip
    db.add(state)
    db.commit()
    enforce.invalidate()
    assert costs.suspended(db, provider_id=location.provider_id) and not costs.suspended(db)
    assert stream(admin, library["Alpha"]).json()["error"]["code"] == "cloud_playback_suspended"
    assert stream(admin, library["Bravo"]).status_code == 200  # this server's own files keep playing


def test_a_suspension_of_one_location_stops_only_that_locations_copies(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    from sonara.services.storage import protection

    to_cloud(db, cloud, library["Alpha"])
    location_id = uuid.UUID(cloud["location"]["id"])
    protection.suspend_cloud_playback(db, minutes=30, reason="test", source="flow", location_id=location_id)
    protection.suspend_cloud_playback(db, minutes=30, reason="another location", source="flow",
                                      location_id=uuid.uuid4())  # fmt: skip
    db.commit()
    enforce.invalidate()
    refused = stream(admin, library["Alpha"]).json()["error"]
    assert refused["code"] == "cloud_playback_suspended" and refused["details"]["location_id"] == str(
        location_id
    )
    assert stream(admin, library["Bravo"]).status_code == 200  # this server's own files keep playing
    assert protection.resume_cloud_playback(db, location_id=location_id) == 1
    db.commit()
    enforce.invalidate()
    assert stream(admin, library["Alpha"]).status_code in (200, 206, 307)


# --- /stream-info and the API -------------------------------------------------------------------------------------------


def test_stream_info_reports_the_decision_and_refusals(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    size = file_size(db, library["Alpha"])
    allowance(
        admin, scope="installation", deliveries="all", transfer_bytes=size * 4, actions=["disable_prefetch"]
    )
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert info["prefetch_allowed"] is True and info["enforcement"] == "strict"
    assert info["remaining_bytes"] == size * 4
    key = quota.key_for(db, user=None, device_id=None, location=None, delivery="local")
    get_redis().hset(key.counters[0].key, "used", size * 4)
    refused = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info")
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "quota_exhausted"


def test_allowance_api_validates_and_needs_storage_manage(
    app: Any, admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    no_limit = admin.post(f"{API}/storage/allowances", json={"name": "x", "scope": "installation"})
    assert no_limit.status_code == 422
    no_target = admin.post(f"{API}/storage/allowances", json={"name": "x", "scope": "user", "max_streams": 1})
    assert no_target.status_code == 422
    unknown = admin.post(f"{API}/storage/allowances",
                         json={"name": "x", "scope": "user", "scope_id": str(uuid.uuid4()), "max_streams": 1})  # fmt: skip
    assert unknown.status_code == 422
    emergency = admin.post(f"{API}/storage/allowances", json={"name": "x", "scope": "installation", "max_streams": 1,
                                                              "actions": ["emergency"]})  # fmt: skip
    assert emergency.status_code == 422
    made = allowance(admin, name="Videos", scope="media_type", media_type="video", period="billing",
                     transfer_bytes=10**9)  # fmt: skip
    assert made["scope_label"] == "Music videos" and made["actions"] == ["prefer_local", "disable_prefetch"]
    patched = admin.patch(f"{API}/storage/allowances/{made['id']}", json={"enabled": False, "max_streams": 3})
    assert (
        patched.status_code == 200
        and patched.json()["enabled"] is False
        and patched.json()["max_streams"] == 3
    )
    bad = admin.patch(
        f"{API}/storage/allowances/{made['id']}", json={"transfer_bytes": None, "max_streams": None}
    )
    assert bad.status_code == 422
    remaining = admin.get(f"{API}/storage/allowances/remaining?period=all").json()
    assert (
        remaining["items"] == [] and "estimates" in remaining["estimated_note"]
    )  # disabled ones don't apply
    listener = make_user(app, admin, db, "listener", roles=("user",))
    assert listener.get(f"{API}/storage/allowances").status_code == 403
    assert (
        listener.post(f"{API}/storage/protection/actions", json={"action": "suspend_cloud"}).status_code
        == 403
    )
    assert admin.delete(f"{API}/storage/allowances/{made['id']}").status_code == 204
    assert admin.get(f"{API}/storage/allowances/{made['id']}").status_code == 404


def test_paid_fallback_is_a_location_setting(admin: ApiClient, cloud: dict[str, Any]) -> None:
    location_id = cloud["location"]["id"]
    assert admin.get(f"{API}/storage/locations/{location_id}").json()["paid_fallback"] is False
    set_location(admin, location_id, paid_fallback=True)
    assert admin.get(f"{API}/storage/locations/{location_id}").json()["paid_fallback"] is True
    modes = {m["id"]: m for m in admin.get(f"{API}/storage/protection").json()["locations"]}
    assert modes[location_id]["enforcement"] == "strict" and modes[location_id]["paid_fallback"] is True


# --- abnormal usage detection -----------------------------------------------------------------------------------------


def _detection(admin: ApiClient, **changes: Any) -> None:
    body = {"detection_enabled": True, "detection_window_minutes": 5, "detection_persistence": 2,
            "detection_score": 2, "household_devices": 4, "responses": ["notify", "disable_prefetch"],
            "response_minutes": 30, "thresholds": {"requests": 5, "distinct_tracks": 2, "transfer_mb": 10_000,
                                                   "full_downloads": 10_000, "parallel_streams": 100,
                                                   "signed_urls": 10_000, "sessions": 100, "seeks": 10_000}}  # fmt: skip
    body.update(changes)
    r = admin.put(f"{API}/settings/storage_protection", json=body)
    assert r.status_code == 200, r.text
    enforce.invalidate()


def _window(db: Session, user_id: uuid.UUID, bucket: int, *, requests: int, tracks: int, purpose: str = "stream",
            sessions: int = 1) -> None:  # fmt: skip
    cfg = protection.settings(db)
    real = protection._bucket
    protection._bucket = lambda window, at=None: bucket  # type: ignore[assignment]
    try:
        for i in range(requests):
            protection.observe(db, protection.Observation(
                user_id=user_id, track_id=uuid.UUID(int=i % tracks), session_key=f"s{i % sessions}",
                purpose=purpose, delivery="local"))  # fmt: skip
    finally:
        protection._bucket = real  # type: ignore[assignment]
    assert cfg.detection_enabled


def _detect_at(db: Session, bucket: int) -> dict[str, int]:
    real = protection._bucket
    protection._bucket = lambda window, at=None: bucket + 1  # type: ignore[assignment]
    try:
        return protection.detect(db)
    finally:
        protection._bucket = real  # type: ignore[assignment]


def test_abnormal_usage_needs_several_flagged_windows_and_its_actions_expire(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    _detection(admin)
    user = db.scalars(select(User)).one()
    _window(db, user.id, 100, requests=50, tracks=20)
    assert _detect_at(db, 100) == {"assessed": 1, "flagged": 1, "acted": 0}  # one window is never enough
    assert db.scalars(select(StorageProtectiveAction)).first() is None
    _window(db, user.id, 101, requests=50, tracks=20)
    assert _detect_at(db, 101)["acted"] == 1
    db.commit()
    taken = list(db.scalars(select(StorageProtectiveAction)))
    assert {a.action for a in taken} == {"notify", "disable_prefetch"}
    assert all(a.source == "detector" and a.details["indicators"] for a in taken)
    enforce.invalidate()
    refused = stream(admin, library["Alpha"], purpose="prefetch")
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "prefetch_disabled"
    assert db.scalar(select(Notification).where(Notification.data["kind"].astext == "storage_abnormal_usage"))
    for action in taken:
        assert admin.post(f"{API}/storage/protection/actions/{action.id}/lift").status_code == 200
    assert stream(admin, library["Alpha"], purpose="prefetch").status_code == 200


def test_a_calm_window_breaks_the_run_and_offline_downloads_never_count(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    _detection(admin)
    user = db.scalars(select(User)).one()
    _window(db, user.id, 200, requests=50, tracks=20)
    _detect_at(db, 200)
    _window(db, user.id, 201, requests=2, tracks=1)  # calm
    _detect_at(db, 201)
    _window(db, user.id, 202, requests=50, tracks=20)
    assert _detect_at(db, 202)["acted"] == 0
    for bucket in (300, 301):
        _window(db, user.id, bucket, requests=500, tracks=200, purpose="offline")
        assert _detect_at(db, bucket)["assessed"] == 0


def test_households_get_higher_thresholds(admin: ApiClient, library: dict[str, str], db: Session) -> None:
    _detection(admin)
    user = db.scalars(select(User)).one()
    for bucket in (400, 401):  # 4 devices: four times the thresholds
        _window(db, user.id, bucket, requests=12, tracks=6, sessions=4)
        assert _detect_at(db, bucket)["flagged"] == 0


def test_detection_settings_never_act_on_one_event(admin: ApiClient) -> None:
    r = admin.put(
        f"{API}/settings/storage_protection", json={"detection_persistence": 1, "detection_score": 1}
    )
    assert r.status_code == 422


def test_unregistered_events_are_skipped_and_registered_ones_emitted(
    admin: ApiClient, library: dict[str, str], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services import hooks
    from sonara.services.modules.manifest import HOOK_EVENTS

    emitted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        hooks, "emit", lambda db, name, payload, user_id=None: emitted.append((name, payload)) or 0
    )
    size = file_size(db, library["Alpha"])
    allowance(admin, scope="user", scope_id=str(db.scalars(select(User)).one().id), deliveries="all",
              transfer_bytes=size, actions=[])  # fmt: skip
    stream(admin, library["Alpha"])
    stream(admin, library["Alpha"])
    # the background builder (34d) registers the event; until then nothing is emitted
    assert [n for n, _ in emitted if n.startswith("storage.")] == []
    get_redis().flushall()
    monkeypatch.setitem(HOOK_EVENTS, "storage.user_quota_exhausted", ("system", "library:read"))
    quota.flush(db)
    allowance(admin, name="Per user", scope="installation", per_user=True, deliveries="all", transfer_bytes=size,
              actions=[])  # fmt: skip
    stream(admin, library["Bravo"])
    stream(admin, library["Bravo"])
    stream(admin, library["Bravo"])
    names = [n for n, _ in emitted]
    assert "storage.user_quota_exhausted" in names
    payload = next(p for n, p in emitted if n == "storage.user_quota_exhausted")
    assert set(payload) == {"user_id", "scope", "period", "limit_bytes", "actions"}


def test_files_on_disk_are_never_touched(admin: ApiClient, library: dict[str, str], db: Session) -> None:
    audio = audio_of(db, library["Alpha"])
    path = Path(audio.library_root.path) / audio.relative_path
    before = path.read_bytes()
    allowance(admin, scope="installation", deliveries="all", transfer_bytes=10, actions=["block_cloud"])
    stream(admin, library["Alpha"])
    stream(admin, library["Alpha"])
    assert path.read_bytes() == before and audio_of(db, library["Alpha"]).status == "present"


def test_the_client_list_of_protection_streams(admin: ApiClient, library: dict[str, str]) -> None:
    allowance(admin, scope="installation", deliveries="all", max_streams=3, actions=[])
    stream(admin, library["Alpha"], device_id=uuid.uuid4())
    listing = admin.get(f"{API}/storage/protection/streams").json()
    assert listing["active"] == 1 and listing["items"][0]["track_id"] == library["Alpha"]


class _BrokenRedis:
    """A Redis that went away: every call fails."""

    def __getattr__(self, name: str) -> Any:
        def fail(*args: Any, **kwargs: Any) -> Any:
            import redis

            raise redis.ConnectionError("Redis is down")

        return fail

    def register_script(self, source: str) -> Any:
        return self.__getattr__("evalsha")


@contextmanager
def _redis_down() -> Iterator[None]:
    """Redis unreachable for the services of the stream path (only inside the block)."""
    broken = _BrokenRedis()
    with pytest.MonkeyPatch.context() as patch:
        for module in (quota, streams, enforce, protection):
            patch.setattr(module, "get_redis", lambda: broken)
        quota._scripts.clear()
        streams._scripts.clear()
        try:
            yield
        finally:
            quota._scripts.clear()
            streams._scripts.clear()


def test_strict_limits_fail_closed_and_estimated_ones_open_when_redis_is_down(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    to_cloud(db, cloud, library["Alpha"])
    allowance(admin, name="Strict", scope="installation", deliveries="all", transfer_bytes=10**9, actions=[])
    assert stream(admin, library["Bravo"]).status_code == 200
    with _redis_down():
        refused = stream(
            admin, library["Bravo"]
        )  # a file this server sends: counted exactly, so it fails closed
    assert refused.status_code == 503 and refused.json()["error"]["code"] == "quota_unavailable"
    set_location(admin, cloud["location"]["id"], streaming_mode="direct")
    enforce.invalidate()
    with _redis_down():
        r = admin.client.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False)
    assert r.status_code == 307  # direct streaming is estimated: it fails open
