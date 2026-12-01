"""The managed cloud gateway (Phase 34, §50.21.6): the location option and its secret (validated, encrypted, never
returned, rotated), stream requests answered with a gateway redirect only after the permission checks, playback
tokens, the signed callbacks (replay, idempotency, rate limits) that record usage and top budgets up, and settling
reservations. Against moto's S3 server with stand-ins for enforcement's allowances and metering (other Phase 34
builders); nothing contacts the internet."""

from __future__ import annotations

import json
import sys
import time
import types
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    AudioFile,
    AuditLog,
    LibraryRoot,
    LibraryScan,
    Permission,
    Role,
    StorageCredential,
    StorageLocation,
    Track,
    User,
)
from sonara.services.library import scanner
from sonara.services.storage import gateway, media, usage
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.storage_helpers import create_local_location, create_s3_provider, s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1"
SECRET = "integration-gateway-secret-0123456789abcdef"
NEW_SECRET = "rotated-gateway-secret-0123456789abcdefghij"
WORKER = "https://media.example.com"


# --- fixtures and helpers -------------------------------------------------------------------------------------------


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def library(admin: ApiClient, music_dir: Path, db: Session) -> dict[str, str]:
    make_mp3(music_dir / "a.mp3", title="Alpha", artist="One", album="First", seconds=3)
    make_mp3(music_dir / "b.mp3", title="Bravo", artist="Two", album="First", explicit=True, seconds=3)
    r = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return {t.title: str(t.id) for t in db.scalars(select(Track))}


@pytest.fixture
def cloud(admin: ApiClient, moto_s3: str, db: Session) -> dict[str, Any]:
    provider = create_s3_provider(
        admin, moto_s3, flavor="r2", max_attempts=1, connect_timeout_s=1, read_timeout_s=2
    )
    made = s3_location(admin, moto_s3, prefix="lib", provider=provider)
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(
        name="Cloud", path=media.remote_root_path(location.id), storage_location_id=location.id
    )
    db.add(root)
    db.commit()
    made["root"] = root
    made["client"] = s3_client(moto_s3)
    return made


def to_cloud(db: Session, cloud: dict[str, Any], track_id: str) -> bytes:
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None and track.primary_audio_file_id is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    body = (Path(audio.library_root.path) / audio.relative_path).read_bytes()
    key = f"music/{Path(audio.relative_path).name}"
    prefix = cloud["location"]["prefix"]
    cloud["client"].put_object(Bucket=cloud["bucket"], Key=f"{prefix}{key}", Body=body)
    head = cloud["client"].head_object(Bucket=cloud["bucket"], Key=f"{prefix}{key}")
    audio.library_root_id, audio.relative_path, audio.size_bytes = cloud["root"].id, key, len(body)
    audio.object_etag, audio.mtime = head["ETag"].strip('"'), head["LastModified"].replace(microsecond=0)
    db.commit()
    return body


def patch_location(api: ApiClient, location_id: str, expect: int = 200, **body: Any) -> dict[str, Any]:
    r = api.patch(f"{API}/storage/locations/{location_id}", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def use_gateway(api: ApiClient, location_id: str, **extra: Any) -> dict[str, Any]:
    return patch_location(
        api, location_id, streaming_mode="gateway", gateway={"url": WORKER, "secret": SECRET, **extra}
    )


def make_user(app: Any, admin: ApiClient, db: Session, username: str, *, permissions: tuple[str, ...] | None = None,
              **restrictions: Any) -> ApiClient:  # fmt: skip
    r = admin.post(f"{API}/users", json={"username": username, "password": f"{username}-password-1",
                                         "roles": ["restricted"]})  # fmt: skip
    assert r.status_code == 201, r.text
    if restrictions:
        assert (
            admin.patch(f"{API}/users/{r.json()['id']}", json={"restrictions": restrictions}).status_code
            == 200
        )
    if permissions is not None:
        role = Role(code=f"only-{username}", name=f"Only {username}",
                    permissions=[p for p in (db.get(Permission, c) for c in permissions) if p is not None])  # fmt: skip
        user = db.get(User, uuid.UUID(r.json()["id"]))
        assert user is not None
        user.roles = [role]
        db.commit()
    return login(TestClient(app, base_url="http://testserver"), username, f"{username}-password-1")


def token_from(response: Any) -> str:
    location = response.headers["location"]
    assert location.startswith(f"{WORKER}/m/"), location
    return str(location.removeprefix(f"{WORKER}/m/"))


def callback(client: TestClient, location_id: str, kind: str, payload: dict[str, Any], *, secret: str = SECRET,
             timestamp: int | None = None, signature: str | None = None) -> Any:  # fmt: skip
    body = json.dumps(payload).encode()
    ts = str(int(time.time()) if timestamp is None else timestamp)
    sig = signature or f"v1={gateway.callback_signature(secret, kind, location_id, ts, body)}"
    return client.post(f"{API}/storage/gateway/{location_id}/{kind}", content=body,
                       headers={"Content-Type": "application/json", "X-Sonara-Gateway-Timestamp": ts,
                                "X-Sonara-Gateway-Signature": sig})  # fmt: skip


def usage_entry(claims: dict[str, Any], **over: Any) -> dict[str, Any]:
    entry = {"token_id": claims["jti"], "user_id": claims["u"], "device_id": claims["d"], "stream_id": claims["sid"],
             "purpose": claims["p"], "media_type": claims["mt"], "unique_bytes": 1000, "gross_bytes": 1500,
             "requests": 3, "final": False, "exp": claims["exp"]}  # fmt: skip
    return {**entry, **over}


class FakeLedger:
    """Enforcement's allowances, as the gateway sees them: a byte limit, reservations, commits and refunds."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.reserved = 0
        self.committed: list[int] = []
        self.refunded: list[int] = []
        self.n = 0

    def reserve(
        self, db: Session, *, record: dict[str, Any], nbytes: int, strict: bool
    ) -> dict[str, Any] | None:
        if strict and self.reserved + nbytes > self.limit:
            return None
        self.reserved += nbytes
        self.n += 1
        return {"nbytes": nbytes, "data": {"id": self.n, "user": record["user_id"]}}

    def commit(self, db: Session, handle: dict[str, Any], used: int) -> None:
        self.reserved -= handle["nbytes"]
        self.committed.append(used)

    def refund(self, db: Session, handle: dict[str, Any]) -> None:
        self.reserved -= handle["nbytes"]
        self.refunded.append(handle["nbytes"])


@pytest.fixture
def allowances(monkeypatch: pytest.MonkeyPatch) -> FakeLedger:
    book = FakeLedger(limit=10**9)
    monkeypatch.setattr(gateway, "ledger", lambda: book)
    return book


@pytest.fixture
def metering(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Metering's ``record_transfer`` (another builder's): what the gateway records."""
    calls: list[dict[str, Any]] = []
    module = types.ModuleType("sonara.services.storage.metering")
    module.record_transfer = lambda **kw: calls.append(kw)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sonara.services.storage.metering", module)
    return calls


# --- the location option -----------------------------------------------------------------------------------------


def test_the_gateway_option_is_validated(admin: ApiClient, cloud: dict[str, Any], tmp_root: Path) -> None:
    loc = cloud["location"]["id"]
    r = admin.patch(f"{API}/storage/locations/{loc}", json={"streaming_mode": "gateway"})
    assert r.status_code == 422 and "set up the cloud gateway first" in r.text
    for bad, field in (
        ({"url": "http://media.example.com", "secret": SECRET}, "gateway.url"),
        ({"url": "https://u:p@media.example.com", "secret": SECRET}, "gateway.url"),
        ({"url": WORKER}, "gateway.secret"),  # a first setup needs the secret
        ({"url": WORKER, "secret": "has spaces inside it, which is not allowed at all"}, "gateway.secret"),
    ):
        r = admin.patch(f"{API}/storage/locations/{loc}", json={"gateway": bad})
        assert r.status_code == 422, (bad, r.text)
        assert field in r.text
    short = admin.patch(
        f"{API}/storage/locations/{loc}", json={"gateway": {"url": WORKER, "secret": "short"}}
    )
    assert short.status_code == 422
    assert SECRET not in r.text and "short" not in short.json()["error"].get("message", "")

    out = use_gateway(admin, loc, max_streams_per_user=2)
    assert out["streaming_mode"] == "gateway"
    assert out["gateway"]["url"] == WORKER
    assert out["gateway"]["max_streams_per_user"] == 2
    assert out["gateway"]["secret"]["fingerprint"] == gateway.fingerprint(SECRET)
    assert out["gateway"]["previous_secret"] is None
    assert out["gateway"]["worker"] == {"location_id": loc, "bucket": cloud["bucket"], "key_prefix": "lib/"}

    # a local location can't use it
    folder = tmp_root / "music" / f"gw-{uuid.uuid4().hex[:6]}"
    folder.mkdir(parents=True)
    local = create_local_location(admin, str(folder))
    r = admin.patch(
        f"{API}/storage/locations/{local['id']}", json={"gateway": {"url": WORKER, "secret": SECRET}}
    )
    assert r.status_code == 422 and "S3-compatible" in r.text

    # removing it needs another streaming mode first
    r = admin.patch(f"{API}/storage/locations/{loc}", json={"gateway": None})
    assert r.status_code == 422
    out = patch_location(admin, loc, streaming_mode="proxied", gateway=None)
    assert out["gateway"] is None and out["streaming_mode"] == "proxied"


def test_the_secret_is_encrypted_and_never_returned(
    admin: ApiClient, cloud: dict[str, Any], db: Session
) -> None:
    loc = cloud["location"]["id"]
    out = use_gateway(admin, loc)
    for response in (
        out,
        admin.get(f"{API}/storage/locations/{loc}").json(),
        admin.get(f"{API}/storage/locations").json(),
        admin.get(f"{API}/storage/providers/{cloud['provider']['id']}").json(),
    ):
        assert SECRET not in json.dumps(response)
    # the provider's credentials list doesn't show it, and it can't be activated as the provider's credential
    provider = admin.get(f"{API}/storage/providers/{cloud['provider']['id']}").json()
    assert all(c["kind"] != "gateway" for c in provider["credentials"])
    cred_id = out["gateway"]["secret"]["id"]
    r = admin.post(f"{API}/storage/providers/{cloud['provider']['id']}/credentials/{cred_id}/activate")
    assert r.status_code == 404
    cred = db.get(StorageCredential, uuid.UUID(cred_id))
    assert cred is not None and cred.kind == "gateway" and cred.secret_encrypted is not None
    assert SECRET.encode() not in cred.secret_encrypted
    for entry in db.scalars(select(AuditLog)):
        assert SECRET not in json.dumps(entry.details, default=str)
    assert any(e.action == "storage.location.gateway" for e in db.scalars(select(AuditLog)))


def test_a_public_bucket_cant_stream_through_the_gateway(admin: ApiClient, moto_s3: str) -> None:
    provider = create_s3_provider(admin, moto_s3, credential={"kind": "none"})
    made = s3_location(admin, moto_s3, provider=provider, enable=False)
    loc = made["location"]["id"]
    patch_location(admin, loc, gateway={"url": WORKER, "secret": SECRET})
    r = admin.patch(f"{API}/storage/locations/{loc}", json={"streaming_mode": "gateway"})
    assert r.status_code == 422 and "public" in r.text


def test_rotation_keeps_the_previous_secret_until_it_is_retired(
    admin: ApiClient, client: TestClient, cloud: dict[str, Any], metering: list[dict[str, Any]]
) -> None:
    loc = cloud["location"]["id"]
    first = use_gateway(admin, loc)
    rotated = patch_location(admin, loc, gateway={"url": WORKER, "secret": NEW_SECRET})
    assert rotated["gateway"]["secret"]["fingerprint"] == gateway.fingerprint(NEW_SECRET)
    assert rotated["gateway"]["previous_secret"]["id"] == first["gateway"]["secret"]["id"]
    payload = {"id": str(uuid.uuid4()), "entries": []}
    assert callback(client, loc, "usage", payload, secret=SECRET).status_code == 200, (
        "the previous still works"
    )
    assert (
        callback(client, loc, "usage", {**payload, "id": str(uuid.uuid4())}, secret=NEW_SECRET).status_code
        == 200
    )
    retired = patch_location(admin, loc, gateway={"url": WORKER, "retire_previous": True})
    assert retired["gateway"]["previous_secret"] is None
    assert retired["gateway"]["secret"]["fingerprint"] == gateway.fingerprint(NEW_SECRET)
    r = callback(client, loc, "usage", {"id": str(uuid.uuid4()), "entries": []}, secret=SECRET)
    assert r.status_code == 401


# --- the stream path ---------------------------------------------------------------------------------------------


def test_streams_redirect_to_the_gateway_with_a_token(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    loc = cloud["location"]["id"]
    use_gateway(admin, loc, max_streams_per_user=3)
    device = uuid.uuid4()
    url = f"{API}/tracks/{library['Alpha']}/stream"
    r = admin.get(url, params={"device_id": str(device), "purpose": "prefetch"}, headers={"Range": "bytes=100-"},
                  follow_redirects=False)  # fmt: skip
    assert r.status_code == 307, r.text
    assert r.headers["cache-control"] == "no-store"
    claims = gateway.verify(token_from(r), [SECRET])
    me = db.scalar(select(User).where(User.username == "admin"))
    assert me is not None
    assert claims["k"] == "lib/music/a.mp3"
    assert claims["loc"] == loc and claims["u"] == str(me.id) and claims["d"] == str(device)
    assert claims["p"] == "prefetch" and claims["mt"] == "audio" and claims["ct"] == "audio/mpeg"
    assert claims["sz"] == len(data) and claims["b"] == len(data) - 100, "the rest of the file from byte 100"
    assert claims["ms"] == 3 and claims["top"] is True
    assert claims["exp"] - claims["iat"] == cloud["location"]["url_expiry_s"]
    # the same user, device and file: the same stream id (repeated requests are one stream)
    again = gateway.verify(
        token_from(admin.get(url, params={"device_id": str(device)}, follow_redirects=False)), [SECRET]
    )
    assert again["sid"] == claims["sid"] and again["jti"] != claims["jti"]

    # proxy=1 and HEAD stream through Sonara as before; stream-info says "gateway"
    proxied = admin.get(url, params={"proxy": "1"})
    assert proxied.status_code == 200 and proxied.content == data
    assert admin.client.head(url, follow_redirects=False).status_code == 200
    assert admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()["delivery"] == "gateway"
    assert WORKER in admin.get(f"{API}/storage/media-origins").json()["origins"]


def test_gateway_redirects_come_only_after_the_permission_checks(
    app: Any, admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session,
    allowances: FakeLedger,
) -> None:  # fmt: skip
    for title in ("Alpha", "Bravo"):
        to_cloud(db, cloud, library[title])
    use_gateway(admin, cloud["location"]["id"])
    viewer = make_user(app, admin, db, "viewer", permissions=("library.view",))
    r = viewer.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False)
    assert r.status_code == 403 and r.json()["error"]["details"]["missing"] == ["library.stream"]
    kid = make_user(app, admin, db, "kid", hide_explicit=True)
    assert kid.get(f"{API}/tracks/{library['Bravo']}/stream", follow_redirects=False).status_code == 404
    assert allowances.n == 0, "nothing reserved, no token made"
    assert kid.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False).status_code == 307
    assert allowances.n == 1

    # the service checks again, whoever calls it
    user = db.scalar(select(User).where(User.username == "viewer"))
    location = db.get(StorageLocation, uuid.UUID(cloud["location"]["id"]))
    request = types.SimpleNamespace(query_params={}, headers={}, method="GET")
    with pytest.raises(Exception, match="permission"):
        gateway.redirect(db, location, "music/a.mp3", request, user=user, media_type="audio/mpeg", size=10)  # type: ignore[arg-type]


def test_no_token_when_the_allowance_doesnt_cover_it(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, allowances: FakeLedger
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    use_gateway(admin, cloud["location"]["id"])
    allowances.limit = len(data) + 10
    url = f"{API}/tracks/{library['Alpha']}/stream"
    assert admin.get(url, follow_redirects=False).status_code == 307
    assert allowances.reserved == len(data)
    r = admin.get(url, follow_redirects=False)
    assert r.status_code == 403 and r.json()["error"]["code"] == "quota_exhausted"
    assert "location" not in r.headers


# --- callbacks ---------------------------------------------------------------------------------------------------


def issued(admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session) -> dict[str, Any]:
    """Alpha on the gateway location; a token issued for it: its claims and the token."""
    to_cloud(db, cloud, library["Alpha"])
    use_gateway(admin, cloud["location"]["id"])
    r = admin.get(f"{API}/tracks/{library['Alpha']}/stream", params={"device_id": str(uuid.uuid4())},
                  follow_redirects=False)  # fmt: skip
    token = token_from(r)
    return {"token": token, "claims": gateway.verify(token, [SECRET])}


def test_usage_is_recorded_once_per_callback_id(
    admin: ApiClient, client: TestClient, library: dict[str, str], cloud: dict[str, Any], db: Session,
    metering: list[dict[str, Any]], allowances: FakeLedger,
) -> None:  # fmt: skip
    claims = issued(admin, library, cloud, db)["claims"]
    loc = cloud["location"]["id"]
    payload = {"id": str(uuid.uuid4()), "location_id": loc, "entries": [usage_entry(claims), {"junk": True}]}
    r = callback(client, loc, "usage", payload)
    assert r.status_code == 200, r.text
    assert r.json() == {"accepted": 1, "ignored": 1}
    assert metering == [{"location_id": uuid.UUID(loc), "user_id": uuid.UUID(claims["u"]),
                         "device_id": uuid.UUID(claims["d"]), "media_type": "audio", "traffic_class": "interactive",
                         "delivery": "gateway", "exact_bytes": 1500, "requests": 3}]  # fmt: skip
    # metering's records carry gateway traffic into the location's totals; the adapter counters stay untouched
    totals = usage.pending(loc)
    assert totals.get("downloaded_bytes", 0) == 0 and totals.get("requests_class_b", 0) == 0
    again = callback(client, loc, "usage", payload)  # a retry, or a replay
    assert again.status_code == 200 and again.json() == {"accepted": 1, "ignored": 1, "duplicate": True}
    assert len(metering) == 1 and usage.pending(loc).get("downloaded_bytes", 0) == 0

    # the final entry settles the token's reservation: what was used is committed, the rest refunded
    final = {"id": str(uuid.uuid4()), "entries": [usage_entry(claims, unique_bytes=500, gross_bytes=500,
                                                              requests=1, final=True)]}  # fmt: skip
    assert callback(client, loc, "usage", final).status_code == 200
    assert allowances.committed == [1500] and allowances.reserved == 0


def test_callbacks_must_be_signed_fresh_and_for_their_location(
    admin: ApiClient, client: TestClient, cloud: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    loc = cloud["location"]["id"]
    use_gateway(admin, loc)
    payload = {"id": str(uuid.uuid4()), "entries": []}
    assert callback(client, loc, "usage", payload).status_code == 200
    stale = callback(
        client, loc, "usage", {**payload, "id": str(uuid.uuid4())}, timestamp=int(time.time()) - 400
    )
    assert stale.status_code == 401
    assert (
        callback(client, loc, "usage", payload, secret="wrong-secret-wrong-secret-wrong-secret").status_code
        == 401
    )
    assert callback(client, loc, "usage", payload, signature="v1=" + "0" * 64).status_code == 401
    other = str(uuid.uuid4())
    assert callback(client, other, "usage", payload).status_code == 401, (
        "an unknown location answers the same"
    )
    # signed for "usage" doesn't pass as "reserve"
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    sig = gateway.callback_signature(SECRET, "usage", loc, ts, body)
    r = client.post(f"{API}/storage/gateway/{loc}/reserve", content=body,
                    headers={"X-Sonara-Gateway-Timestamp": ts, "X-Sonara-Gateway-Signature": f"v1={sig}"})  # fmt: skip
    assert r.status_code == 401
    # repeated failures from one address are slowed down
    monkeypatch.setattr(gateway, "FAILURES_PER_ADDRESS", 6)
    codes = [callback(client, loc, "usage", payload, secret="x" * 40).status_code for _ in range(4)]
    assert codes[-1] == 429
    # and bodies are limited
    big = client.post(f"{API}/storage/gateway/{loc}/usage", content=b"x" * (gateway.MAX_BODY_BYTES + 1))
    assert big.status_code == 413


def test_budget_top_ups(
    app: Any, admin: ApiClient, client: TestClient, library: dict[str, str], cloud: dict[str, Any], db: Session,
    allowances: FakeLedger,
) -> None:  # fmt: skip
    got = issued(admin, library, cloud, db)
    claims, token, loc = got["claims"], got["token"], cloud["location"]["id"]
    size = claims["sz"]

    def top_up(nbytes: int, *, open_ended: bool = False, tok: str = token) -> dict[str, Any]:
        r = callback(client, loc, "reserve", {"id": str(uuid.uuid4()), "token": tok, "nbytes": nbytes,
                                              "open_ended": open_ended})  # fmt: skip
        assert r.status_code == 200, r.text
        return dict(r.json())

    # the token's budget already covers the whole (small) file: nothing more is granted
    assert top_up(1000) == {"granted": 0, "budget": size, "code": "file_size"}
    # a token for a big file of unknown size: open-ended reads get one grant at a time
    location = db.get(StorageLocation, uuid.UUID(loc))
    user = db.scalar(select(User).where(User.username == "admin"))
    assert location is not None and user is not None
    big = gateway.token_for(db, user=user, device_id=None, location=location, key="music/big.flac", expires_s=300,
                            budget_bytes=gateway.GRANT_BYTES, size=None, content_type="audio/flac")  # fmt: skip
    db.commit()
    assert top_up(10**9, open_ended=True, tok=big)["granted"] == gateway.GRANT_BYTES
    assert top_up(1234, tok=big)["granted"] == 1234
    # Sonara says no when the allowance is used up
    allowances.limit = allowances.reserved
    assert top_up(10, tok=big)["code"] == "quota_exhausted"
    allowances.limit = 10**9
    # a disabled user, a token not allowing top-ups, a forged token
    no_top = gateway.token_for(db, user=user, device_id=None, location=location, key="music/x.flac", expires_s=300,
                               budget_bytes=10, size=100, top_up=False)  # fmt: skip
    db.commit()
    assert top_up(10, tok=no_top)["code"] == "top_up_not_allowed"
    assert top_up(10, tok=big[:-4] + "AAAA")["code"] == "invalid_token"
    user.is_active = False
    db.commit()
    assert top_up(10, tok=big)["code"] == "not_allowed"


def test_tokens_never_reported_are_settled_by_the_sweep(
    admin: ApiClient, client: TestClient, library: dict[str, str], cloud: dict[str, Any], db: Session,
    metering: list[dict[str, Any]], allowances: FakeLedger,
) -> None:  # fmt: skip
    claims = issued(admin, library, cloud, db)["claims"]
    loc = cloud["location"]["id"]
    assert callback(client, loc, "usage", {"id": str(uuid.uuid4()),
                                           "entries": [usage_entry(claims, unique_bytes=100)]}).status_code == 200  # fmt: skip
    assert gateway.sweep(db, now=claims["exp"] + 60) == 0, "not before the grace period"
    assert gateway.sweep(db, now=claims["exp"] + gateway.SETTLE_GRACE_S + 1) == 1
    assert allowances.committed == [100] and allowances.reserved == 0
    # a report that arrives after that is still charged
    late = {"id": str(uuid.uuid4()), "entries": [usage_entry(claims, unique_bytes=50, final=True)]}
    assert callback(client, loc, "usage", late).status_code == 200
    assert allowances.committed == [100, 50]


def test_deleting_a_location_drops_its_gateway_secrets(admin: ApiClient, moto_s3: str, db: Session) -> None:
    made = s3_location(admin, moto_s3)
    loc = made["location"]["id"]
    out = use_gateway(admin, loc)
    patch_location(admin, loc, streaming_mode="proxied")
    assert admin.post(f"{API}/storage/locations/{loc}/disable").status_code == 200
    assert admin.delete(f"{API}/storage/locations/{loc}").status_code == 204
    assert db.get(StorageCredential, uuid.UUID(out["gateway"]["secret"]["id"])) is None


def test_local_only_servers_never_touch_the_gateway(
    admin: ApiClient, library: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the gateway was consulted")

    monkeypatch.setattr(gateway, "redirect", boom)
    r = admin.get(f"{API}/tracks/{library['Alpha']}/stream")
    assert r.status_code == 200
    assert "delivery" not in admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()


def test_the_gateway_check_gives_a_playable_test_link(admin: ApiClient, cloud: dict[str, Any]) -> None:
    loc = cloud["location"]["id"]
    assert admin.post(f"{API}/storage/locations/{loc}/gateway-check").status_code == 422, "set it up first"
    patch_location(admin, loc, gateway={"url": WORKER, "secret": SECRET})  # still streaming through Sonara
    assert WORKER in admin.get(f"{API}/storage/media-origins").json()["origins"], "allowed before switching"
    r = admin.post(f"{API}/storage/locations/{loc}/gateway-check")
    assert r.status_code == 200, r.text
    claims = gateway.verify(token_from(type("R", (), {"headers": {"location": r.json()["url"]}})()), [SECRET])
    assert claims["k"] == f"lib/{media.DIRECT_CHECK_KEY}" and claims["ct"] == "audio/wav"
    head = cloud["client"].head_object(Bucket=cloud["bucket"], Key=claims["k"])
    assert head["ContentLength"] == claims["sz"] == claims["b"] and claims["top"] is False
