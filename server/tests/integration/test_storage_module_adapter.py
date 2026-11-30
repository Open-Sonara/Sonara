"""Sonara Storage: storage adapters provided by modules (contract §12), against a fake module that serves the
protocol over real HTTP and checks signatures: flavors, settings and credentials, every adapter operation, a remote
library root on a module location, signatures, and a module that can't be used making its locations unavailable."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import mutagen
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    LibraryRoot,
    Module,
    StorageCapability,
    StorageCredential,
    StorageLocation,
)
from sonara.services.modules import client
from sonara.services.storage import media, objects, registry
from sonara.services.storage.base import (
    AccessDenied,
    Capability,
    ObjectNotFound,
    PreconditionFailed,
    ProviderUnavailable,
    QuotaExceeded,
)
from sonara.services.storage.module_adapter import ModuleStorageAdapter, ModuleUnavailable
from tests.audio import make_mp3
from tests.helpers import complete_setup
from tests.module_storage import (
    FLAVOR,
    MODULE_ID,
    PASSWORD,
    SECRET,
    FakeStorageModule,
    module_location,
    register_module,
)

pytestmark = pytest.mark.integration
API = "/api/v1/storage"


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


def _location(db: Session, location: dict[str, Any]) -> StorageLocation:
    found = db.get(StorageLocation, uuid.UUID(location["id"]))
    assert found is not None
    return found


# --- flavors, settings, credentials -----------------------------------------------------------------------------


def test_module_flavor_listed_only_while_usable(admin: Any, storage_module: FakeStorageModule) -> None:
    def module_flavors() -> list[dict[str, Any]]:
        return [f for f in admin.get(f"{API}/flavors").json()["items"] if f["kind"] == "module"]

    assert module_flavors() == []
    register_module(admin)
    (flavor,) = module_flavors()
    assert flavor["flavor"] == FLAVOR and flavor["label"] == "Example disk"
    assert flavor["module"] == {"id": MODULE_ID, "name": "Example Disk"}
    fields = {f["key"]: f for f in flavor["fields"]}
    assert (
        fields["host"]["type"] == "string"
        and fields["host"]["target"] == "options"
        and fields["host"]["required"]
    )
    assert fields["password"]["type"] == "secret" and fields["password"]["target"] == "credential"
    assert fields["depth"]["type"] == "number" and fields["depth"]["placeholder"] == "2"
    assert "usage_report" in flavor["capabilities"] and "presigned_urls" not in flavor["capabilities"]
    assert any("5 MB" in note for note in flavor["notes"])
    assert admin.post(f"/api/v1/modules/{MODULE_ID}/disable").status_code == 200
    assert module_flavors() == []


def test_storage_adapter_permission_must_be_granted(admin: Any, storage_module: FakeStorageModule) -> None:
    register_module(admin, grant=False)
    assert [f for f in admin.get(f"{API}/flavors").json()["items"] if f["kind"] == "module"] == []
    r = admin.post(f"{API}/providers", json={"name": "X", "kind": "module", "flavor": FLAVOR,
                                             "credential": {"kind": "module", "values": {"password": "p"}}})  # fmt: skip
    assert r.status_code == 422


def test_module_provider_settings_and_credentials(
    admin: Any, db: Session, storage_module: FakeStorageModule
) -> None:
    register_module(admin)
    # the secret in the options is refused (options appear in responses)
    r = admin.post(f"{API}/providers", json={"name": "Bad", "kind": "module", "flavor": FLAVOR,
                                             "options": {"config": {"host": "nas", "password": PASSWORD}}})  # fmt: skip
    assert r.status_code == 422 and PASSWORD not in r.text
    # missing required settings, unknown settings, wrong types
    r = admin.post(f"{API}/providers", json={"name": "Bad", "kind": "module", "flavor": FLAVOR,
                                             "options": {"config": {"depth": 9, "bogus": 1}}})  # fmt: skip
    fields = r.json()["error"]["details"]["fields"]
    assert r.status_code == 422 and {"options.config.bogus"} <= set(fields)
    r = admin.post(f"{API}/providers", json={"name": "Bad", "kind": "module", "flavor": FLAVOR,
                                             "options": {"config": {"depth": 9}}})  # fmt: skip
    fields = r.json()["error"]["details"]["fields"]
    assert {"options.config.host", "options.config.depth", "credential.values.password"} <= set(fields)
    # non-secret values sent in the credential move to options.config; only the secret is kept encrypted
    r = admin.post(f"{API}/providers", json={"name": "Disk", "kind": "module", "flavor": FLAVOR,
                                             "credential": {"kind": "module", "values": {"host": "nas.local",
                                                                                         "password": PASSWORD}}})  # fmt: skip
    assert r.status_code == 201, r.text
    provider = r.json()
    assert provider["options"] == {"config": {"host": "nas.local"}} and PASSWORD not in r.text
    assert provider["credential"]["kind"] == "module" and provider["credential"]["key_hint"] is None
    cred = db.get(StorageCredential, uuid.UUID(provider["credential"]["id"]))
    assert cred is not None and cred.extra_encrypted and PASSWORD.encode() not in cred.extra_encrypted
    # declared capabilities are stored for the provider
    rows = {r.capability: r.supported for r in db.scalars(select(StorageCapability).where(
        StorageCapability.provider_id == uuid.UUID(provider["id"]), StorageCapability.source == "declared"))}  # fmt: skip
    assert rows["usage_report"] and rows["server_side_copy"] and not rows["presigned_urls"]
    # changing settings: non-secret only; secrets change with a new credential, which holds secrets only
    r = admin.patch(
        f"{API}/providers/{provider['id']}", json={"options": {"config": {"host": "nas2", "password": "x"}}}
    )
    assert r.status_code == 422
    r = admin.patch(
        f"{API}/providers/{provider['id']}", json={"options": {"config": {"host": "nas2", "depth": 3}}}
    )
    assert r.status_code == 200 and r.json()["options"]["config"] == {"host": "nas2", "depth": 3}
    r = admin.post(f"{API}/providers/{provider['id']}/credentials",
                   json={"kind": "module", "values": {"host": "x", "password": "new"}})  # fmt: skip
    assert r.status_code == 422
    r = admin.post(f"{API}/providers/{provider['id']}/credentials",
                   json={"kind": "module", "values": {"password": "new-password"}, "label": "rotated"})  # fmt: skip
    assert r.status_code == 201 and r.json()["state"] == "pending"
    listing = admin.get(f"{API}/providers").text
    assert PASSWORD not in listing and "new-password" not in listing


def test_unsaved_test_of_a_module_location(admin: Any, storage_module: FakeStorageModule) -> None:
    register_module(admin)
    body: dict[str, Any] = {"provider": {"name": "T", "kind": "module", "flavor": FLAVOR, "max_attempts": 1,
                         "options": {"config": {"host": "nas"}},
                         "credential": {"kind": "module", "values": {"password": "wrong-password-1"}}},
            "location": {"prefix": "test"}}  # fmt: skip
    report = admin.post(f"{API}/test", json=body).json()
    assert not report["ok"] and report["steps"][-1]["key"] == "module"
    # the module's message repeated the password: Sonara removes it
    assert "wrong-password-1" not in json.dumps(report) and "***" in report["steps"][-1]["detail"]
    body["provider"]["credential"]["values"]["password"] = PASSWORD
    report = admin.post(f"{API}/test", json=body).json()
    assert report["ok"], report
    keys = [s["key"] for s in report["steps"]]
    assert keys[:3] == ["credentials", "module", "list"] and {
        "write",
        "head",
        "range",
        "copy",
        "delete",
    } <= set(keys)
    assert report["capabilities"]["usage_report"] and report["capabilities"]["server_side_copy"]
    assert not storage_module.objects  # the test objects are gone


# --- operations -------------------------------------------------------------------------------------------------


def test_adapter_operations_through_the_protocol(admin: Any, db: Session, storage_module: FakeStorageModule,
                                                 tmp_path: Path) -> None:  # fmt: skip
    made = module_location(admin, prefix="music")
    location = _location(db, made["location"])
    adapter = registry.adapter_for(db, location)
    assert isinstance(adapter.inner, ModuleStorageAdapter) and adapter.kind == "module"
    assert repr(adapter.inner).count(PASSWORD) == 0
    for i in range(5):
        storage_module.put(f"music/Artist/{i:02}.flac", bytes([i]) * (1000 + i))
    storage_module.put("other/outside.flac", b"x")
    # listing pages, keys relative to the location
    page = adapter.list("", limit=2)
    assert [o.key for o in page.objects] == ["Artist/00.flac", "Artist/01.flac"] and page.cursor
    keys = [o.key for o in page.objects]
    while page.cursor:
        page = adapter.list("", cursor=page.cursor, limit=2)
        keys += [o.key for o in page.objects]
    assert keys == [f"Artist/{i:02}.flac" for i in range(5)]
    # browse (a delimiter emulated over the full listing)
    level = adapter.list("", delimiter="/")
    assert level.prefixes == ["Artist/"] and level.objects == []
    # head, ranged read, whole read
    info = adapter.head("Artist/03.flac")
    assert info.size == 1003 and info.etag and info.last_modified.tzinfo is not None
    with pytest.raises(ObjectNotFound):
        adapter.head("Artist/missing.flac")
    stream = adapter.open("Artist/03.flac", start=10, end=19)
    assert stream.read_all() == bytes([3]) * 10 and stream.content_range == "bytes 10-19/1003"
    assert stream.total_size == 1003
    assert adapter.read_range("Artist/04.flac", 0, 3) == bytes([4]) * 4
    assert adapter.open("Artist/02.flac").read_all() == bytes([2]) * 1002
    # verified upload of a file (the module checks size and SHA-256; Sonara reads it back)
    source = tmp_path / "song.flac"
    source.write_bytes(b"flac-bytes" * 5000)
    result = objects.put_file(db, location, "New/song.flac", source)
    assert result.method == "sha256" and result.sha256 == hashlib.sha256(source.read_bytes()).digest()
    assert storage_module.objects["music/New/song.flac"][0] == source.read_bytes()
    # streamed upload without a known SHA-256 (spooled to learn it), and If-None-Match
    info = adapter.write_stream("New/stream.bin", iter([b"a" * 10, b"b" * 10]), size=None)
    assert info.size == 20 and info.key == "New/stream.bin"
    with pytest.raises(PreconditionFailed):
        adapter.write_stream("New/stream.bin", [b"c"], size=1, sha256=hashlib.sha256(b"c").digest(),
                             if_none_match=True)  # fmt: skip
    # server-side copy, delete, usage
    copied = adapter.copy("New/song.flac", "Copies/song.flac")
    assert copied.key == "Copies/song.flac" and ("copy", "music/New/song.flac") in storage_module.calls
    adapter.delete("Copies/song.flac")
    assert "music/Copies/song.flac" not in storage_module.objects
    used = adapter.usage()
    assert used is not None and used.object_count == len(storage_module.objects)
    # every call carried the location's settings, the secret included
    assert all(c.get("password") == PASSWORD and c.get("host") == "nas.local" for c in storage_module.configs)


def test_usage_refresh_and_copy_between_locations(admin: Any, db: Session, storage_module: FakeStorageModule,
                                                  music_dir: Path) -> None:  # fmt: skip
    made = module_location(admin, prefix="music")
    location = _location(db, made["location"])
    storage_module.put("music/a.bin", b"1234")
    r = admin.post(f"{API}/locations/{made['location']['id']}/usage/refresh")
    assert r.status_code == 200 and r.json()["used_bytes"] == 4 and r.json()["object_count"] == 1
    # a copy to a local location streams through Sonara and is verified
    folder = music_dir.parent / f"copies-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    r = admin.post(f"{API}/locations", json={"provider_id": str(_builtin(admin)), "name": "Local copies",
                                             "base_path": str(folder)})  # fmt: skip
    assert r.status_code == 201, r.text
    local = _location(db, r.json())
    result = objects.copy(db, location, "a.bin", local, "a.bin")
    assert (folder / "a.bin").read_bytes() == b"1234" and result.sha256 == hashlib.sha256(b"1234").digest()
    # and back: a local file uploaded to the module
    result = objects.copy(db, local, "a.bin", location, "b.bin")
    assert storage_module.objects["music/b.bin"][0] == b"1234"


def _builtin(admin: Any) -> str:
    return str(next(p["id"] for p in admin.get(f"{API}/providers").json()["items"] if p["builtin"]))


def test_errors_limits_and_truncated_reads(admin: Any, db: Session, storage_module: FakeStorageModule,
                                           tmp_path: Path) -> None:  # fmt: skip
    made = module_location(admin, prefix="")
    location = _location(db, made["location"])
    adapter = registry.adapter_for(db, location)
    big = tmp_path / "big.bin"
    big.write_bytes(b"0" * (5 * 1024 * 1024 + 1))
    calls = len(storage_module.calls)
    with pytest.raises(QuotaExceeded):
        adapter.write_file("big.bin", big)  # refused before anything is sent (max_object_mb 5)
    assert len(storage_module.calls) == calls
    storage_module.put("song.bin", b"z" * 4000)
    storage_module.truncate_reads = True
    with pytest.raises(ProviderUnavailable):
        adapter.open("song.bin").read_all()
    storage_module.truncate_reads = False
    storage_module.fail = (503, "unavailable")
    with pytest.raises(ProviderUnavailable):
        adapter.head("song.bin")
    storage_module.fail = (403, "access_denied")
    with pytest.raises(AccessDenied):
        adapter.head("song.bin")
    storage_module.fail = None
    # a module that doesn't know Sonara's secret refuses every call (the signature doesn't verify)
    storage_module.secret = "another-secret-entirely-0123456789"
    with pytest.raises(AccessDenied, match="signature"):
        adapter.head("song.bin")
    assert storage_module.rejected >= 1


def test_tampered_requests_are_rejected(admin: Any, db: Session, storage_module: FakeStorageModule) -> None:
    """A request whose body (or upload header) changed after signing doesn't verify."""
    module_location(admin, prefix="")
    target = client.Target(MODULE_ID, "Example Disk", "http://storage-module:8080", SECRET)
    status, answer = client.storage_json(target, "disk", "head", {"config": {"password": PASSWORD}, "key": "x"},
                                         timeout=5)  # fmt: skip
    assert (status, answer["error"]) == (404, "not_found")  # a genuine request verifies
    path = client.storage_path("disk", "head")
    body = json.dumps({"config": {"password": PASSWORD}, "key": "x"}).encode()
    headers = client._signed(target, "POST", path, body)  # sign one body, send another
    from sonara.core import outbound

    response = outbound.send("POST", target.entrypoint + path, content=body.replace(b'"x"', b'"y"'), headers=headers,
                             allow_private=True, allow_http=True, timeout=5)  # fmt: skip
    assert response.status_code == 401 and response.json()["error"] == "bad_signature"
    header = client.storage_request_header(
        {"password": PASSWORD}, "f.bin", 3, hashlib.sha256(b"abc").hexdigest()
    )
    signed = client._signed(target, "PUT", client.storage_path("disk", "objects"), header.encode())
    tampered = client.storage_request_header(
        {"password": PASSWORD}, "g.bin", 3, hashlib.sha256(b"abc").hexdigest()
    )
    response = outbound.send("PUT", target.entrypoint + client.storage_path("disk", "objects"), content=b"abc",
                             headers={**signed, client.STORAGE_REQUEST_HEADER: tampered}, allow_private=True,
                             allow_http=True, timeout=5)  # fmt: skip
    assert (
        response.status_code == 401
        and "f.bin" not in storage_module.objects
        and "g.bin" not in storage_module.objects
    )


# --- a remote library on a module location ----------------------------------------------------------------------


def test_remote_root_on_a_module_location(admin: Any, db: Session, storage_module: FakeStorageModule,
                                          tmp_path: Path) -> None:  # fmt: skip
    made = module_location(admin, prefix="library")
    location = _location(db, made["location"])
    song = tmp_path / "song.mp3"
    make_mp3(song, title="Through the Module", artist="Remote Band", album="Elsewhere", seconds=120)
    data = song.read_bytes()
    storage_module.put("library/Remote Band/song.mp3", data)
    location.purpose = "library"
    root = LibraryRoot(
        name="Module library", path=media.remote_root_path(location.id), storage_location_id=location.id
    )
    db.add(root)
    db.commit()
    audio = AudioFile(library_root_id=root.id, relative_path="Remote Band/song.mp3", size_bytes=len(data), mtime=utcnow(),
                      codec="mp3", container="mp3")  # fmt: skip
    db.add(audio)
    db.commit()
    db.refresh(audio)
    assert media.availability(db, audio) == "available"
    # tags through ranged reads (what a scan does), without downloading the whole file
    reads_before = sum(1 for op, _ in storage_module.calls if op == "read")
    with media.open_reader(db, audio) as fh:
        tags = mutagen.File(fh, easy=True)
        assert tags is not None and tags["title"] == ["Through the Module"]
        assert fh.raw.bytes_downloaded < len(data) / 2  # type: ignore[attr-defined]
    assert sum(1 for op, _ in storage_module.calls if op == "read") > reads_before
    # a staged local copy for analysis (and playback's transcoding), removed afterwards
    with media.local_file(db, audio, purpose="analysis") as path:
        assert path.read_bytes() == data
        staged = path
    assert not staged.exists()


# --- availability -----------------------------------------------------------------------------------------------


def _audio_on(db: Session, location: StorageLocation, key: str, data: bytes) -> AudioFile:
    location.purpose = "library"
    root = LibraryRoot(name=f"Root {uuid.uuid4().hex[:4]}", path=media.remote_root_path(location.id),
                       storage_location_id=location.id)  # fmt: skip
    db.add(root)
    db.commit()
    audio = AudioFile(library_root_id=root.id, relative_path=key, size_bytes=len(data), mtime=utcnow(), codec="flac",
                      container="flac")  # fmt: skip
    db.add(audio)
    db.commit()
    db.refresh(audio)
    return audio


def test_paused_module_makes_its_location_unavailable(
    admin: Any, db: Session, storage_module: FakeStorageModule
) -> None:
    from sonara.models import Notification
    from sonara.services.storage import health

    made = module_location(admin, prefix="")
    location = _location(db, made["location"])
    storage_module.put("a.flac", b"audio")
    audio = _audio_on(db, location, "a.flac", b"audio")
    client._pause(MODULE_ID)  # what five failed calls in a row do
    calls = len(storage_module.calls)
    assert health.probe_location(db, location) is False
    db.commit()
    db.refresh(location)
    assert location.health_status == "unavailable" and "paused" in (location.health_error or "")
    assert len(storage_module.calls) == calls  # nothing was sent to the paused module
    assert admin.get(f"{API}/locations/{location.id}").json()["health"]["status"] == "unavailable"
    db.refresh(audio)
    assert audio.status == "present" and media.availability(db, audio) == "unavailable"  # never missing
    with pytest.raises(media.MediaUnavailable) as raised, media.local_file(db, audio, purpose="analysis"):
        pass
    assert raised.value.reason == "unavailable"
    notes = list(db.scalars(select(Notification).where(Notification.title.contains("unavailable"))))
    assert notes and all(n.data.get("location_id") == str(location.id) for n in notes)


def test_disabled_or_revoked_module_marks_locations_unavailable_at_once(
    admin: Any, db: Session, storage_module: FakeStorageModule
) -> None:
    made = module_location(admin, prefix="")
    location_id = made["location"]["id"]
    assert admin.post(f"/api/v1/modules/{MODULE_ID}/disable").status_code == 200
    location = admin.get(f"{API}/locations/{location_id}").json()
    assert location["health"]["status"] == "unavailable" and "switched off" in location["health"]["error"]
    adapter = registry.adapter_for(db, _location(db, made["location"]))
    with pytest.raises(ProviderUnavailable):
        adapter.head("x")
    # back on: the location is probed again (by the next storage.health run)
    assert admin.post(f"/api/v1/modules/{MODULE_ID}/enable").status_code == 200
    db.expire_all()
    loc = _location(db, made["location"])
    assert loc.next_probe_at is not None


def test_module_with_providers_cant_be_removed(
    admin: Any, db: Session, storage_module: FakeStorageModule
) -> None:
    module_location(admin, prefix="")
    r = admin.delete(f"/api/v1/modules/{MODULE_ID}")
    assert r.status_code == 409 and r.json()["error"]["details"]["storage_providers"]
    assert db.get(Module, MODULE_ID) is not None


def test_unusable_adapter_fails_fast(admin: Any, db: Session, storage_module: FakeStorageModule) -> None:
    made = module_location(admin, prefix="")
    location = _location(db, made["location"])
    module = db.get(Module, MODULE_ID)
    assert module is not None
    module.status = "disabled"
    db.commit()
    adapter = registry.raw_adapter(db, location)
    assert isinstance(adapter, ModuleStorageAdapter) and adapter.unavailable
    with pytest.raises(ModuleUnavailable):
        adapter.list("")
    assert adapter.supports(Capability.WRITE)
