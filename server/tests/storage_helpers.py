"""Sonara Storage test helpers: a local S3 server (moto), buckets, and providers and locations made through the API.

Fixtures (registered in ``tests/conftest.py``):

* ``moto_s3`` (session): a ``ThreadedMotoServer`` on 127.0.0.1; yields its endpoint (``http://127.0.0.1:<port>``).
  Its buckets live for the whole session, so give each test its own bucket (``make_bucket`` names them uniquely).
* ``moto_server`` (function): a private server the test may ``.stop()`` to make a location unavailable.

Loopback endpoints are allowed in tests by ``SONARA_STORAGE_ALLOW_LOOPBACK=true`` (``tests/conftest.py``). Nothing
here contacts the internet.
"""

from __future__ import annotations

import contextlib
import logging
import socket
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

ACCESS_KEY = "testing-access-key"
SECRET_KEY = "testing-secret-key-do-not-leak"
REGION = "us-east-1"


@dataclass
class MotoServer:
    endpoint: str
    server: Any

    def stop(self) -> None:
        self.server.stop()


def start_moto() -> MotoServer:
    from moto.server import ThreadedMotoServer

    logging.getLogger("werkzeug").setLevel(logging.ERROR)  # one access log line per request otherwise

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    return MotoServer(endpoint=f"http://{host}:{port}", server=server)


@pytest.fixture(scope="session")
def moto_s3() -> Iterator[str]:
    """The endpoint of a moto S3 server shared by the whole session."""
    moto = start_moto()
    try:
        yield moto.endpoint
    finally:
        moto.stop()


@pytest.fixture
def moto_server() -> Iterator[MotoServer]:
    """A moto S3 server of this test's own, which it may stop."""
    moto = start_moto()
    try:
        yield moto
    finally:
        with contextlib.suppress(Exception):  # the test may have stopped it already
            moto.stop()


def s3_client(endpoint: str) -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=REGION,
        aws_access_key_id=ACCESS_KEY,
        aws_secret_access_key=SECRET_KEY,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      request_checksum_calculation="when_required", response_checksum_validation="when_required"),
    )  # fmt: skip


def make_bucket(endpoint: str, name: str | None = None) -> str:
    """Create a bucket on the moto server (a unique name by default) and return its name."""
    bucket = name or f"sonara-{uuid.uuid4().hex[:20]}"
    s3_client(endpoint).create_bucket(Bucket=bucket)
    return bucket


def closed_endpoint() -> str:
    """An http address on 127.0.0.1 where nothing listens (connections are refused at once)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}"


def static_credential(**overrides: Any) -> dict[str, Any]:
    return {"kind": "static", "access_key_id": ACCESS_KEY, "secret_access_key": SECRET_KEY, **overrides}


def create_s3_provider(
    api: Any, endpoint: str, *, name: str | None = None, flavor: str = "minio", credential: dict[str, Any] | None = None,
    expect: int = 201, **fields: Any,
) -> dict[str, Any]:  # fmt: skip
    """``POST /storage/providers`` for an S3 provider on ``endpoint`` (path addressing, test credentials)."""
    body = {"name": name or f"S3 {uuid.uuid4().hex[:8]}", "kind": "s3", "flavor": flavor, "endpoint_url": endpoint,
            "region": REGION, "addressing_style": "path", "credential": credential or static_credential(), **fields}  # fmt: skip
    r = api.post("/api/v1/storage/providers", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def create_s3_location(
    api: Any, provider_id: str, bucket: str, *, name: str | None = None, prefix: str = "", expect: int = 201,
    **fields: Any,
) -> dict[str, Any]:  # fmt: skip
    body = {"provider_id": provider_id, "name": name or f"Bucket {uuid.uuid4().hex[:8]}", "bucket": bucket,
            "prefix": prefix, **fields}  # fmt: skip
    r = api.post("/api/v1/storage/locations", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def create_local_location(
    api: Any, path: str, *, name: str | None = None, expect: int = 201, **fields: Any
) -> dict[str, Any]:
    """A general local location on "This server" at ``path`` (must be inside an allowed base)."""
    providers = api.get("/api/v1/storage/providers").json()["items"]
    builtin = next(p for p in providers if p["builtin"])
    body = {
        "provider_id": builtin["id"],
        "name": name or f"Folder {uuid.uuid4().hex[:8]}",
        "base_path": path,
        **fields,
    }
    r = api.post("/api/v1/storage/locations", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def test_and_enable(api: Any, location_id: str) -> dict[str, Any]:
    report = api.post(f"/api/v1/storage/locations/{location_id}/test").json()
    assert report["ok"], report
    r = api.post(f"/api/v1/storage/locations/{location_id}/enable")
    assert r.status_code == 200, r.text
    return dict(r.json())


test_and_enable.__test__ = False  # type: ignore[attr-defined]


def s3_location(
    api: Any, endpoint: str, *, bucket: str | None = None, prefix: str = "", enable: bool = True,
    provider: dict[str, Any] | None = None, flavor: str = "minio", **fields: Any,
) -> dict[str, Any]:  # fmt: skip
    """A bucket, an S3 provider and a location on it, tested and enabled: ``{"provider", "location", "bucket"}``."""
    bucket = bucket or make_bucket(endpoint)
    provider = provider or create_s3_provider(api, endpoint, flavor=flavor)
    location = create_s3_location(api, provider["id"], bucket, prefix=prefix, **fields)
    if enable:
        location = test_and_enable(api, location["id"])
    return {"provider": provider, "location": location, "bucket": bucket}
