"""Sonara Storage API: providers, credentials, locations, connection tests, and keeping credentials secret."""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import AuditLog, StorageCapability, StorageCredential, StorageLocation
from sonara.services.storage import locations as location_service
from tests.helpers import complete_setup, login
from tests.storage_helpers import (
    ACCESS_KEY,
    SECRET_KEY,
    closed_endpoint,
    create_local_location,
    create_s3_location,
    create_s3_provider,
    make_bucket,
    s3_client,
    s3_location,
    static_credential,
)
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration
API = "/api/v1/storage"


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


def _no_secret(text: str) -> None:
    assert SECRET_KEY not in text
    assert "do-not-leak" not in text


def test_flavors_and_the_builtin_provider(admin: Any) -> None:
    flavors = {(f["kind"], f["flavor"]): f for f in admin.get(f"{API}/flavors").json()["items"]}
    assert (
        ("s3", "minio") in flavors
        and ("local", "smb") in flavors
        and flavors[("s3", "gcs")]["module"] is None
    )
    assert flavors[("s3", "aws")]["storage_classes"][0]["name"] == "STANDARD"
    providers = admin.get(f"{API}/providers").json()["items"]
    builtin = providers[0]
    assert builtin["builtin"] and builtin["name"] == "This server" and builtin["kind"] == "local"
    assert admin.delete(f"{API}/providers/{builtin['id']}").status_code == 409
    assert admin.patch(f"{API}/providers/{builtin['id']}", json={"name": "Mine"}).status_code == 409


def test_storage_routes_need_storage_manage(client: TestClient, admin: Any) -> None:
    assert admin.post("/api/v1/users", json={"username": "kim", "password": "correct-horse-battery",
                                              "display_name": "Kim", "roles": ["user"]}).status_code == 201  # fmt: skip
    kim = login(client, "kim", "correct-horse-battery")
    for method, url in (("get", "/flavors"), ("get", "/providers"), ("get", "/locations"), ("post", "/test")):
        r = getattr(kim, method)(f"{API}{url}", **({"json": {}} if method == "post" else {}))
        assert r.status_code == 403, (url, r.text)
    assert kim.get(f"{API}/media-origins").json() == {"origins": []}  # any signed-in user


def test_provider_with_static_credentials_never_shows_secrets(
    admin: Any, moto_s3: str, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    provider = create_s3_provider(admin, moto_s3, name="Moto")
    assert provider["credential"]["kind"] == "static" and provider["credential"]["state"] == "active"
    assert provider["credential"]["key_hint"] == "…" + ACCESS_KEY[-4:]
    assert provider["locations"] == 0 and provider["has_ca_certificate"] is False
    bucket = make_bucket(moto_s3)
    location = create_s3_location(admin, provider["id"], bucket, prefix="/music/", name="Moto music")
    assert location["prefix"] == "music/" and location["enabled"] is False
    assert location["provider"] == {"id": provider["id"], "name": "Moto", "kind": "s3", "flavor": "minio"}
    report = admin.post(f"{API}/locations/{location['id']}/test").json()
    assert report["ok"], report
    texts = [json.dumps(admin.get(f"{API}/providers").json()), json.dumps(admin.get(f"{API}/providers/{provider['id']}").json()),
             json.dumps(admin.get(f"{API}/locations").json()), json.dumps(report), admin.get("/api/v1/settings").text,
             caplog.text]  # fmt: skip
    for text in texts:
        _no_secret(text)
        assert ACCESS_KEY not in text
    audit = [
        json.dumps(row.details)
        for row in db.scalars(select(AuditLog).where(AuditLog.action.like("storage.%")))
    ]
    assert audit and all(SECRET_KEY not in d and ACCESS_KEY not in d for d in audit)
    cred = db.scalar(select(StorageCredential))
    assert cred is not None and SECRET_KEY.encode() not in (cred.secret_encrypted or b"")


@pytest.mark.parametrize(
    "body",
    [
        {
            "credential": {
                "kind": "static",
                "access_key_id": "AKIA",
                "secret_access_key": SECRET_KEY,
                "extra": SECRET_KEY,
            }
        },
        {"credential": {"kind": "bogus", "secret_access_key": SECRET_KEY}},
        {"credential": {"kind": "static", "access_key_id": SECRET_KEY, "secret_access_key": "x" * 5000}},
        {SECRET_KEY: SECRET_KEY},
        {"connect_timeout_s": SECRET_KEY},
        {"name": SECRET_KEY * 10},
    ],
)
def test_validation_errors_never_echo_the_body(admin: Any, body: dict[str, Any]) -> None:
    payload = {"name": "P", "kind": "s3", "flavor": "minio", "endpoint_url": "https://s3.example.com", **body}
    r = admin.post(f"{API}/providers", json=payload)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    _no_secret(r.text)
    r = admin.post(f"{API}/test", json={"provider": payload, "location": {"bucket": "b"}})
    assert r.status_code == 422
    _no_secret(r.text)
    r = admin.post(
        f"{API}/providers", content=b'{"credential": {"secret_access_key": "' + SECRET_KEY.encode() + b'"'
    )
    assert r.status_code == 422
    _no_secret(r.text)


def test_env_and_file_credentials(admin: Any, moto_s3: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SONARA_STORAGE_TEST_KEY", ACCESS_KEY)
    monkeypatch.setenv("SONARA_STORAGE_TEST_SECRET", SECRET_KEY)
    env = s3_location(admin, moto_s3, provider=create_s3_provider(admin, moto_s3, credential={
        "kind": "env", "access_key_env": "SONARA_STORAGE_TEST_KEY", "secret_env": "SONARA_STORAGE_TEST_SECRET"}))  # fmt: skip
    cred = env["provider"]["credential"]
    assert cred["kind"] == "env" and cred["reference"] == {"access_key_env": "SONARA_STORAGE_TEST_KEY",
                                                           "secret_env": "SONARA_STORAGE_TEST_SECRET"}  # fmt: skip
    # Sonara's own settings can't be read as credentials
    r = admin.post(f"{API}/providers", json={"name": "Nope", "kind": "s3", "flavor": "minio", "endpoint_url": moto_s3,
                                             "credential": {"kind": "env", "access_key_env": "SONARA_SECRET_KEY",
                                                            "secret_env": "SONARA_DB_PASSWORD"}})  # fmt: skip
    assert r.status_code == 422
    # a variable that disappears fails the test at the credentials step, naming the variable only
    monkeypatch.delenv("SONARA_STORAGE_TEST_SECRET")
    report = admin.post(f"{API}/locations/{env['location']['id']}/test").json()
    assert not report["ok"] and report["steps"][-1]["key"] == "credentials"
    assert "SONARA_STORAGE_TEST_SECRET" in report["steps"][-1]["detail"]

    secrets_dir = get_settings().resolved_config_dir / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    (secrets_dir / "key").write_text(ACCESS_KEY + "\n", encoding="utf-8")
    (secrets_dir / "secret").write_text(SECRET_KEY + "\n", encoding="utf-8")
    files = s3_location(admin, moto_s3, provider=create_s3_provider(admin, moto_s3, credential={
        "kind": "file", "access_key_file": str(secrets_dir / "key"), "secret_file": str(secrets_dir / "secret")}))  # fmt: skip
    assert files["location"]["enabled"] and files["provider"]["credential"]["kind"] == "file"
    _no_secret(json.dumps(files))
    outside = Path(get_settings().data_dir).parent / "elsewhere.txt"
    r = admin.post(f"{API}/providers", json={"name": "Outside", "kind": "s3", "flavor": "minio", "endpoint_url": moto_s3,
                                             "credential": {"kind": "file", "access_key_file": str(outside),
                                                            "secret_file": str(outside)}})  # fmt: skip
    assert r.status_code == 422 and "run/secrets" in r.text


@pytest.fixture
def moto_auth(moto_s3: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Make moto check signatures (an IAM user with full access) for this test only."""
    import boto3
    from moto import settings as moto_settings

    iam = boto3.client(
        "iam", endpoint_url=moto_s3, region_name="us-east-1", aws_access_key_id="a", aws_secret_access_key="b"
    )
    name = f"sonara-{uuid.uuid4().hex[:8]}"
    iam.create_user(UserName=name)
    iam.put_user_policy(UserName=name, PolicyName="all", PolicyDocument=json.dumps(
        {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}))  # fmt: skip
    key = iam.create_access_key(UserName=name)["AccessKey"]
    bucket = make_bucket(moto_s3)
    monkeypatch.setattr(moto_settings, "INITIAL_NO_AUTH_ACTION_COUNT", 0)
    return {
        "access_key_id": key["AccessKeyId"],
        "secret_access_key": key["SecretAccessKey"],
        "bucket": bucket,
    }


def test_wrong_secret_fails_the_test_and_rotation(
    admin: Any, moto_s3: str, moto_auth: dict[str, str], db: Session
) -> None:
    good = static_credential(
        access_key_id=moto_auth["access_key_id"], secret_access_key=moto_auth["secret_access_key"]
    )
    wrong = static_credential(access_key_id=moto_auth["access_key_id"], secret_access_key="wrong-secret")
    provider = create_s3_provider(admin, moto_s3, credential=wrong)
    location = create_s3_location(admin, provider["id"], moto_auth["bucket"])
    report = admin.post(f"{API}/locations/{location['id']}/test").json()
    assert not report["ok"] and report["steps"][-1]["key"] == "list"
    assert "SignatureDoesNotMatch" in report["steps"][-1]["detail"] and "wrong-secret" not in json.dumps(
        report
    )
    r = admin.post(f"{API}/locations/{location['id']}/enable")
    assert r.status_code == 409 and r.json()["error"]["code"] == "test_required"

    # rotation: add (pending), test, activate (the old one retires), delete rules
    first_id = provider["credential"]["id"]
    added = admin.post(f"{API}/providers/{provider['id']}/credentials", json={**good, "label": "Rotated"})
    assert (
        added.status_code == 201 and added.json()["state"] == "pending" and added.json()["label"] == "Rotated"
    )
    new_id = added.json()["id"]
    tested = admin.post(f"{API}/providers/{provider['id']}/credentials/{new_id}/test").json()
    assert tested["ok"], tested
    assert not admin.post(f"{API}/providers/{provider['id']}/credentials/{first_id}/test").json()["ok"]
    assert (
        admin.delete(f"{API}/providers/{provider['id']}/credentials/{first_id}").status_code == 409
    )  # active
    activated = admin.post(f"{API}/providers/{provider['id']}/credentials/{new_id}/activate").json()
    assert activated["credential"]["id"] == new_id
    states = {c["id"]: c["state"] for c in activated["credentials"]}
    assert states == {first_id: "retired", new_id: "active"}
    assert admin.post(f"{API}/providers/{provider['id']}/credentials/{first_id}/activate").status_code == 409
    assert admin.delete(f"{API}/providers/{provider['id']}/credentials/{new_id}").status_code == 409
    assert admin.delete(f"{API}/providers/{provider['id']}/credentials/{first_id}").status_code == 204
    assert admin.post(f"{API}/locations/{location['id']}/test").json()["ok"]
    assert admin.post(f"{API}/locations/{location['id']}/enable").status_code == 200
    # credentials that may not list buckets: 409 not_supported (the web then asks for the bucket's name)
    bad = admin.post(f"{API}/providers/{provider['id']}/credentials", json=wrong).json()
    admin.post(f"{API}/providers/{provider['id']}/credentials/{bad['id']}/activate")
    r = admin.get(f"{API}/providers/{provider['id']}/buckets")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_supported"
    actions = [row.action for row in db.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert {"storage.credential.add", "storage.credential.activate", "storage.credential.delete"} <= set(
        actions
    )
    for row in db.scalars(select(AuditLog).where(AuditLog.action.like("storage.%"))):
        assert moto_auth["secret_access_key"] not in json.dumps(row.details)


def test_buckets_and_provider_kinds(admin: Any, moto_s3: str, monkeypatch: pytest.MonkeyPatch) -> None:
    bucket = make_bucket(moto_s3)
    provider = create_s3_provider(admin, moto_s3)
    names = [b["name"] for b in admin.get(f"{API}/providers/{provider['id']}/buckets").json()["items"]]
    assert bucket in names
    builtin = admin.get(f"{API}/providers").json()["items"][0]
    r = admin.get(f"{API}/providers/{builtin['id']}/buckets")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_supported"
    # local SMB/NFS providers (the web makes one per flavor); no credential
    smb = admin.post(f"{API}/providers", json={"name": "SMB/CIFS share", "kind": "local", "flavor": "smb"})
    assert smb.status_code == 201, smb.text
    assert smb.json()["credential"] is None and smb.json()["endpoint_url"] is None
    # R2: the endpoint the web builds from the account id is enough; neither one is an error
    from sonara.core import outbound

    monkeypatch.setattr(outbound, "resolver", lambda host, port, **kw: [(2, 1, 6, "", ("104.18.0.1", port))])
    account = "0123456789abcdef0123456789abcdef"
    r2 = {"name": "R2", "kind": "s3", "flavor": "r2", "credential": static_credential()}
    created = admin.post(
        f"{API}/providers", json={**r2, "endpoint_url": f"https://{account}.r2.cloudflarestorage.com"}
    )
    assert created.status_code == 201, created.text
    assert created.json()["options"] == {} and created.json()["region"] is None
    derived = admin.post(f"{API}/providers", json={**r2, "name": "R2 b", "options": {"account_id": account}})
    assert derived.status_code == 201, derived.text
    r = admin.post(f"{API}/providers", json={**r2, "name": "R2 c"})
    assert r.status_code == 422 and "endpoint_url" in r.json()["error"]["details"]["fields"]
    # module providers need a module adapter (the ops builder adds the kind)
    r = admin.post(
        f"{API}/providers",
        json={
            "name": "Dav",
            "kind": "module",
            "flavor": "x.y:webdav",
            "credential": {"kind": "module", "values": {"password": SECRET_KEY}},
        },
    )
    assert r.status_code == 422
    _no_secret(r.text)


def test_endpoint_rules(admin: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def provider(endpoint: str, **extra: Any) -> Any:
        return admin.post(f"{API}/providers", json={"name": f"P {uuid.uuid4().hex[:6]}", "kind": "s3", "flavor": "minio",
                                                    "endpoint_url": endpoint, "credential": static_credential(), **extra})  # fmt: skip

    r = provider("https://10.1.2.3:9000")
    assert r.status_code == 422 and "private network" in r.text
    r = provider("https://10.1.2.3:9000", allow_private_network=True)  # the setting is still off
    assert r.status_code == 422
    assert admin.put("/api/v1/settings/storage", json={"allow_private_endpoints": True}).status_code == 200
    assert provider("http://10.1.2.3:9000", allow_private_network=True).status_code == 201  # http too, then
    assert provider("http://10.1.2.4:9000").status_code == 422  # but only for providers that allow it
    assert provider("https://169.254.169.254", allow_private_network=True).status_code == 422
    monkeypatch.setattr(get_settings(), "storage_allow_loopback", False)
    r = provider("http://127.0.0.1:9000", allow_private_network=True)
    assert r.status_code == 422 and "this server" in r.text
    assert provider("https://user:pw@s3.example.com").status_code == 422


def test_unsaved_test_stores_nothing(admin: Any, moto_s3: str, db: Session) -> None:
    bucket = make_bucket(moto_s3)
    body = {"provider": {"name": "Draft", "kind": "s3", "flavor": "minio", "endpoint_url": moto_s3, "region": "us-east-1",
                         "credential": static_credential()},
            "location": {"bucket": bucket, "prefix": "lib"}}  # fmt: skip
    report = admin.post(f"{API}/test", json=body).json()
    assert report["ok"], report
    assert report["capabilities"]["presigned_urls"] is True
    assert [p["name"] for p in admin.get(f"{API}/providers").json()["items"]] == ["This server"]
    assert db.scalar(select(StorageCapability)) is None
    assert not s3_client(moto_s3).list_objects_v2(Bucket=bucket).get("Contents")
    body["provider"]["endpoint_url"] = closed_endpoint()  # type: ignore[index]
    report = admin.post(f"{API}/test", json=body).json()
    assert not report["ok"] and report["steps"][-1]["key"] == "list"


def test_unsaved_local_test(admin: Any, music_dir: Path) -> None:
    folder = music_dir / "spare"
    folder.mkdir()
    local = {"name": "Disk", "kind": "local", "flavor": "disk"}
    report = admin.post(
        f"{API}/test", json={"provider": local, "location": {"base_path": str(folder)}}
    ).json()
    assert report["ok"] and [s["key"] for s in report["steps"]][:3] == ["folder", "credentials", "list"]
    assert not list(folder.rglob("*.*"))  # the test object was removed
    # never a test object inside a library
    lib = music_dir / "lib"
    assert (
        admin.post(
            "/api/v1/library/roots", json={"name": "Lib", "path": str(lib), "create": True}
        ).status_code
        == 201
    )
    r = admin.post(f"{API}/test", json={"provider": local, "location": {"base_path": str(lib)}})
    assert r.status_code == 422 and "overlaps the library" in r.text


def test_location_test_enable_and_detected_capabilities(admin: Any, moto_s3: str, db: Session) -> None:
    made = s3_location(admin, moto_s3, enable=False)
    location = made["location"]
    assert admin.post(f"{API}/locations/{location['id']}/enable").status_code == 409
    report = admin.post(f"{API}/locations/{location['id']}/test").json()
    assert report["ok"] and {s["key"] for s in report["steps"]} >= {"endpoint", "credentials", "list", "write", "head",
                                                                   "range", "presign", "copy", "delete"}  # fmt: skip
    rows = {
        r.capability: r
        for r in db.scalars(
            select(StorageCapability).where(StorageCapability.location_id == uuid.UUID(location["id"]))
        )
    }
    assert rows["presigned_urls"].supported and rows["presigned_urls"].source == "detected"
    assert (
        rows["checksum_sha256"].supported is False
    )  # moto doesn't validate checksums: detected, not assumed
    enabled = admin.post(f"{API}/locations/{location['id']}/enable").json()
    assert enabled["enabled"] and enabled["capabilities"]["checksum_sha256"] is False
    assert enabled["capabilities"]["presigned_urls"] is True and enabled["last_test_ok"] is True
    assert enabled["health"]["status"] == "healthy"
    health = admin.get(f"{API}/locations/{location['id']}/health").json()["items"]
    assert health and health[0]["ok"]
    # read-only: the write probes are skipped
    ro = create_s3_location(admin, made["provider"]["id"], make_bucket(moto_s3), mode="read_only")
    report = admin.post(f"{API}/locations/{ro['id']}/test").json()
    assert report["ok"]
    assert {s["key"] for s in report["steps"] if s["skipped"]} == {"write", "head", "range", "copy", "delete"}
    disabled = admin.post(f"{API}/locations/{location['id']}/disable").json()
    assert disabled["enabled"] is False


def test_location_rules_and_references(admin: Any, moto_s3: str, db: Session, music_dir: Path) -> None:
    made = s3_location(admin, moto_s3)
    provider, location = made["provider"], made["location"]
    # same bucket, overlapping prefixes
    create_s3_location(admin, provider["id"], made["bucket"], prefix="sub", expect=422)
    assert admin.delete(f"{API}/providers/{provider['id']}").status_code == 409  # still has a location
    # the location is used by a copy: can't be deleted or moved
    from sonara.models import MediaAssetLocation

    db.add(MediaAssetLocation(asset_type="audio", asset_id=uuid.uuid4(), location_id=uuid.UUID(location["id"]),
                              object_key="x.mp3", role="replica", state="present"))  # fmt: skip
    db.commit()
    r = admin.delete(f"{API}/locations/{location['id']}")
    assert r.status_code == 409 and r.json()["error"]["details"]["references"]["copies"] == 1
    assert admin.patch(f"{API}/locations/{location['id']}", json={"prefix": "elsewhere"}).status_code == 409
    changed = admin.patch(f"{API}/locations/{location['id']}", json={"tier": "cold", "priority": 5, "media_types": ["audio"],
                                                                     "pricing": {"currency": "EUR", "per_gb_month": 0.01}})  # fmt: skip
    assert changed.status_code == 200, changed.text
    assert changed.json()["tier"] == "cold" and changed.json()["pricing"] == {
        "currency": "EUR",
        "per_gb_month": 0.01,
    }
    db.query(MediaAssetLocation).delete()
    db.commit()
    assert admin.delete(f"{API}/locations/{location['id']}").status_code == 204
    assert admin.delete(f"{API}/providers/{provider['id']}").status_code == 204
    # local locations: inside an allowed base, never overlapping a library or Sonara's own folders
    folder = music_dir / "replicas"
    folder.mkdir()
    local = create_local_location(admin, str(folder))
    assert local["provider"]["kind"] == "local" and local["base_path"] == str(folder.resolve())
    create_local_location(admin, str(get_settings().resolved_cache_dir.parent), expect=422)
    create_local_location(admin, "/definitely/not/allowed", expect=422)
    lib = admin.post(
        "/api/v1/library/roots", json={"name": "Lib", "path": str(music_dir / "lib"), "create": True}
    )
    assert lib.status_code == 201
    create_local_location(admin, str(music_dir / "lib"), expect=422)


def test_library_roots_have_locations(admin: Any, music_dir: Path, db: Session) -> None:
    r = admin.post("/api/v1/library/roots", json={"name": "Music", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    root = r.json()
    storage = root["storage"]
    assert storage["kind"] == "local" and storage["flavor"] == "disk" and storage["remote"] is False
    assert storage["location_name"] == "Music" and storage["health_status"] == "healthy"
    location = admin.get(f"{API}/locations/{storage['location_id']}").json()
    assert location["purpose"] == "library" and location["mode"] == "read_only" and location["enabled"]
    assert location["library_root"] == {"id": root["id"], "name": "Music"}
    assert location["base_path"] == root["path"]
    listed = admin.get("/api/v1/library/roots").json()["items"][0]
    assert listed["storage"] == storage
    # read-only follows the root; the location can't be disabled, moved or deleted while it backs the root
    admin.patch(f"/api/v1/library/roots/{root['id']}", json={"read_only": False})
    assert admin.get(f"{API}/locations/{storage['location_id']}").json()["mode"] == "read_write"
    assert admin.post(f"{API}/locations/{storage['location_id']}/disable").status_code == 409
    assert (
        admin.patch(f"{API}/locations/{storage['location_id']}", json={"mode": "read_only"}).status_code
        == 409
    )
    r = admin.delete(f"{API}/locations/{storage['location_id']}")
    assert r.status_code == 409
    assert r.json()["error"]["details"]["references"]["library_root"] == {"id": root["id"], "name": "Music"}
    # a second root with the same name gets a location name of its own
    other = music_dir.parent / f"other-{uuid.uuid4().hex[:6]}"
    other.mkdir()
    second = admin.post("/api/v1/library/roots", json={"name": "Music", "path": str(other)}).json()
    assert second["storage"]["location_name"] == "Music (2)"
    # deleting the root drops its local location
    recent_database_point()  # Sonara Vault: removing a library root needs a recent database point
    assert admin.delete(f"/api/v1/library/roots/{root['id']}").status_code == 204
    assert db.get(StorageLocation, uuid.UUID(storage["location_id"])) is None


def test_browse_events_token_cors_and_media_origins(
    admin: Any, moto_s3: str, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = s3_location(admin, moto_s3, prefix="lib", streaming_mode="direct")
    client = s3_client(moto_s3)
    for key in (
        "lib/Artist A/one.mp3",
        "lib/Artist A/two.mp3",
        "lib/Artist B/x.flac",
        "lib/top.mp3",
        "outside.mp3",
    ):
        client.put_object(Bucket=made["bucket"], Key=key, Body=b"abc")
    loc_id = made["location"]["id"]
    page = admin.get(f"{API}/locations/{loc_id}/browse").json()
    assert page["prefixes"] == ["Artist A/", "Artist B/"] and [o["key"] for o in page["objects"]] == [
        "top.mp3"
    ]
    page = admin.get(f"{API}/locations/{loc_id}/browse", params={"prefix": "Artist A/"}).json()
    assert [o["key"] for o in page["objects"]] == ["Artist A/one.mp3", "Artist A/two.mp3"] and page[
        "objects"
    ][0]["size"] == 3
    assert admin.get(f"{API}/locations/{loc_id}/browse", params={"prefix": "../x"}).status_code == 422

    url = admin.post(f"{API}/locations/{loc_id}/events-token").json()["url"]
    token = url.split("token=", 1)[1]
    assert f"/api/v1/storage/locations/{loc_id}/events?token=" in url
    location = db.get(StorageLocation, uuid.UUID(loc_id))
    assert location is not None and location_service.verify_events_token(location, token)
    assert not location_service.verify_events_token(location, "wrong")
    assert token.encode() not in bytes(location.event_token_hash or b"")
    assert admin.get(f"{API}/locations/{loc_id}").json()["events"] == {"enabled": True, "configured": True}

    # No address known: neither given, nor an Origin header, nor SONARA_PUBLIC_URL.
    r = admin.post(f"{API}/locations/{loc_id}/cors").json()
    assert r["ok"] is False and "enter the address" in r["detail"]
    # The page's own address (its Origin header) when none is given.
    r = admin.post(f"{API}/locations/{loc_id}/cors", headers={"Origin": "http://192.168.1.5:8080"}).json()
    assert r == {"ok": True, "detail": "GET and HEAD are allowed from http://192.168.1.5:8080."}
    rules = client.get_bucket_cors(Bucket=made["bucket"])["CORSRules"]
    assert rules[0]["AllowedOrigins"] == ["http://192.168.1.5:8080"] and set(rules[0]["AllowedMethods"]) == {
        "GET",
        "HEAD",
    }
    # Addresses given in the web: normalized, deduplicated, plus SONARA_PUBLIC_URL when set; Sonara's rule is replaced.
    monkeypatch.setattr(get_settings(), "public_url", "https://music.example.com/sonara")
    body = {
        "origins": ["HTTPS://Home.Example.com:443/", "http://192.168.1.5:8080", "http://192.168.1.5:8080"]
    }
    r = admin.post(f"{API}/locations/{loc_id}/cors", json=body, headers={"Origin": "http://ignored:1"}).json()
    assert r["ok"] is True
    assert r["detail"] == (
        "GET and HEAD are allowed from https://home.example.com, http://192.168.1.5:8080, https://music.example.com."
    )
    rules = client.get_bucket_cors(Bucket=made["bucket"])["CORSRules"]
    assert len(rules) == 1
    assert rules[0]["AllowedOrigins"] == [
        "https://home.example.com",
        "http://192.168.1.5:8080",
        "https://music.example.com",
    ]
    for bad in (
        ["ftp://x.example.com"],
        ["https://x.example.com/path"],
        ["https://user@x.example.com"],
        ["x"] * 11,
    ):
        assert admin.post(f"{API}/locations/{loc_id}/cors", json={"origins": bad}).status_code == 422

    assert admin.get(f"{API}/media-origins").json() == {"origins": [moto_s3]}


def test_usage_refresh_and_quota_event(
    admin: Any, moto_s3: str, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services import hooks

    emitted: list[tuple[str, dict[str, Any]]] = []
    real_emit = hooks.emit
    monkeypatch.setattr(
        hooks, "emit", lambda db, t, p, **kw: emitted.append((t, p)) or real_emit(db, t, p, **kw)
    )
    made = s3_location(admin, moto_s3, quota_bytes=2500)
    for i in range(3):
        s3_client(moto_s3).put_object(Bucket=made["bucket"], Key=f"f{i}.mp3", Body=b"x" * 1000)
    refreshed = admin.post(f"{API}/locations/{made['location']['id']}/usage/refresh").json()
    assert (
        refreshed["used_bytes"] == 3000 and refreshed["object_count"] == 3 and refreshed["usage_checked_at"]
    )
    admin.post(f"{API}/locations/{made['location']['id']}/usage/refresh")
    quota = [p for t, p in emitted if t == "storage.quota_exceeded"]
    assert len(quota) == 1 and quota[0]["used_bytes"] == 3000 and quota[0]["quota_bytes"] == 2500
    notes = admin.get("/api/v1/notifications").json()["items"]
    assert any("is full" in n["title"] for n in notes)
