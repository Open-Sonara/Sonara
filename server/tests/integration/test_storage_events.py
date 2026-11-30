"""Sonara Storage, provider event notifications: ``POST /storage/locations/{id}/events?token=…`` with S3 event JSON
or an SNS envelope queues single-object scans of a remote library."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.models import LibraryRoot, StorageLocation
from sonara.services.storage import events_intake, media
from tests.helpers import ApiClient, complete_setup
from tests.storage_helpers import s3_location

pytestmark = pytest.mark.integration
API = "/api/v1/storage"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def anon(app: Any) -> Any:
    with TestClient(app, base_url="http://testserver") as c:
        yield c


@pytest.fixture
def bucket_library(admin: ApiClient, moto_s3: str, db: Session) -> dict[str, Any]:
    """A remote library on a moto bucket (prefix ``music/``) and its event address."""
    made = s3_location(admin, moto_s3, prefix="music")
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(
        name="Cloud", path=media.remote_root_path(location.id), storage_location_id=location.id
    )
    db.add(root)
    db.commit()
    url = admin.post(f"{API}/locations/{location.id}/events-token").json()["url"]
    return {**made, "root_id": str(root.id), "path": url.split("/api/v1", 1)[1].split("?")[0],
            "token": url.split("token=", 1)[1]}  # fmt: skip


def s3_event(bucket: str, *keys: str, name: str = "ObjectCreated:Put") -> dict[str, Any]:
    return {"Records": [{"eventVersion": "2.1", "eventSource": "aws:s3", "eventName": name,
                         "s3": {"bucket": {"name": bucket}, "object": {"key": key, "size": 1}}} for key in keys]}  # fmt: skip


def post(client: Any, lib: dict[str, Any], body: Any, *, token: str | None = None, raw: bytes | None = None,
         headers: dict[str, str] | None = None) -> Any:  # fmt: skip
    content = raw if raw is not None else json.dumps(body).encode()
    return client.post(f"/api/v1{lib['path']}", params={"token": token or lib["token"]}, content=content,
                       headers={"Content-Type": "application/json", **(headers or {})})  # fmt: skip


def scans(dispatched: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [kw["key"] for name, kw in dispatched if name == "library.scan_object"]


def test_s3_events_queue_single_object_scans(
    anon: Any, bucket_library: dict[str, Any], dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    bucket = bucket_library["bucket"]
    body = s3_event(bucket, "music/Artist/My+Song%21.mp3", "music/Artist/My+Song%21.mp3", "music/other.flac",
                    "elsewhere/x.mp3", "music/Folder/", "music/.sonara-test/abc")  # fmt: skip
    body["Records"].append(s3_event("another-bucket", "music/y.mp3")["Records"][0])
    body["Records"].append(s3_event(bucket, "music/gone.mp3", name="s3:ObjectRemoved:Delete")["Records"][0])
    body["Records"].append(s3_event(bucket, "music/z.mp3", name="s3:ObjectAccessed:Get")["Records"][0])
    r = post(anon, bucket_library, body)
    assert r.status_code == 200, r.text
    assert r.json() == {"queued": 3, "ignored": 6}
    assert scans(dispatched) == ["Artist/My Song!.mp3", "other.flac", "gone.mp3"]
    assert all(
        kw["root_id"] == bucket_library["root_id"] for name, kw in dispatched if name == "library.scan_object"
    )
    # MinIO's own envelope (EventName and Key next to Records) and a test event
    minio = {"EventName": "s3:ObjectCreated:Put", "Key": f"{bucket}/music/new.mp3",
             **s3_event(bucket, "music/new.mp3", name="s3:ObjectCreated:Put")}  # fmt: skip
    assert post(anon, bucket_library, minio).json() == {"queued": 1, "ignored": 0}
    assert post(anon, bucket_library, {"Service": "Amazon S3", "Event": "s3:TestEvent"}).json() == {
        "queued": 0,
        "ignored": 0,
    }


def test_wrong_tokens_and_unknown_locations_get_401(
    anon: Any, bucket_library: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    body = s3_event(bucket_library["bucket"], "music/a.mp3")
    r = post(anon, bucket_library, body, token="wrong")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthenticated"
    unknown = {**bucket_library, "path": f"/storage/locations/{uuid.uuid4()}/events"}
    assert post(anon, unknown, body).status_code == 401
    assert anon.post(f"/api/v1{bucket_library['path']}", json=body).status_code == 401  # no token
    assert scans(dispatched) == []
    # repeated failures from one address are slowed down; the right token still works from elsewhere
    monkeypatch.setattr(events_intake, "FAILURES_PER_ADDRESS", 3)
    codes = [post(anon, bucket_library, body, token="wrong").status_code for _ in range(5)]
    assert codes[-1] == 429


def test_events_are_rate_limited_per_location(
    anon: Any, bucket_library: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events_intake, "PER_LOCATION_PER_MINUTE", 2)
    body = s3_event(bucket_library["bucket"], "music/a.mp3")
    assert [post(anon, bucket_library, body).status_code for _ in range(3)] == [200, 200, 429]


def test_sns_confirmations_are_checked_and_notifications_unwrapped(
    anon: Any, bucket_library: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core import outbound

    fetched: list[str] = []

    def fetch(url: str, **kw: Any) -> tuple[str, httpx.Response]:
        fetched.append(url)
        assert kw["allow_private"] is False and kw["max_redirects"] == 0
        return url, httpx.Response(200, text="<ConfirmSubscriptionResponse/>")

    monkeypatch.setattr(outbound, "fetch", fetch)
    good = "https://sns.eu-west-1.amazonaws.com/?Action=ConfirmSubscription&TopicArn=arn&Token=abc"
    envelope = {"Type": "SubscriptionConfirmation", "MessageId": "1", "Token": "abc", "SubscribeURL": good}
    r = post(anon, bucket_library, envelope, headers={"Content-Type": "text/plain; charset=UTF-8"})
    assert r.status_code == 200 and r.json() == {"queued": 0, "ignored": 0, "confirmed": True}
    assert fetched == [good]
    for bad in ("https://sns.eu-west-1.amazonaws.com.evil.example/?x", "http://sns.eu-west-1.amazonaws.com/?x",
                "https://evil.example/?x", "https://user@sns.eu-west-1.amazonaws.com/?x",
                "https://sns.eu-west-1.amazonaws.com:8443/?x", "https://s3.eu-west-1.amazonaws.com/?x"):  # fmt: skip
        r = post(anon, bucket_library, {**envelope, "SubscribeURL": bad})
        assert r.status_code == 400, bad
    assert fetched == [good]

    message = json.dumps(s3_event(bucket_library["bucket"], "music/from-sns.mp3"))
    note = {
        "Type": "Notification",
        "MessageId": "2",
        "TopicArn": "arn:aws:sns:eu-west-1:1:topic",
        "Message": message,
    }
    assert post(anon, bucket_library, note).json() == {"queued": 1, "ignored": 0}
    assert scans(dispatched) == ["from-sns.mp3"]
    assert post(anon, bucket_library, {"Type": "UnsubscribeConfirmation"}).status_code == 200


def test_oversized_and_garbage_bodies_are_refused(
    anon: Any, bucket_library: dict[str, Any], dispatched: list[Any]
) -> None:
    big = b'{"Records": [' + b" " * (events_intake.MAX_BODY_BYTES + 10) + b"]}"
    assert post(anon, bucket_library, None, raw=big).status_code == 413
    assert post(anon, bucket_library, None, raw=b"\xff\xfe not json").status_code == 400
    assert post(anon, bucket_library, [1, 2, 3]).status_code == 400
    assert post(anon, bucket_library, {"Records": "nope"}).status_code == 400
    assert post(anon, bucket_library, {"Type": "Notification", "Message": "not json"}).status_code == 400
    assert scans(dispatched) == []


def test_a_location_without_a_library_accepts_and_ignores_events(
    admin: ApiClient, anon: Any, moto_s3: str, dispatched: list[Any]
) -> None:
    made = s3_location(admin, moto_s3, prefix="backups")
    url = admin.post(f"{API}/locations/{made['location']['id']}/events-token").json()["url"]
    lib = {"path": url.split("/api/v1", 1)[1].split("?")[0], "token": url.split("token=", 1)[1]}
    r = post(anon, lib, s3_event(made["bucket"], "backups/x.tar.gz"))
    assert r.status_code == 200 and r.json() == {"queued": 0, "ignored": 1}
    assert scans(dispatched) == []
