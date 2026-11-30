"""Sonara Storage end to end with the real SDK: a module built with ``sonara_sdk`` (its ``MemoryStorage`` reference
adapter, served by the SDK's own HTTP server in a thread) used as a storage location.

The SDK lives in its own repository (Open-Sonara/Sonara-SDK); this test runs when ``sonara_sdk`` is importable, e.g.
``PYTHONPATH=../../Sonara-SDK/python/src uv run pytest tests/integration/test_storage_module_sdk.py``, and is skipped
otherwise.
"""

from __future__ import annotations

import hashlib
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibraryRoot, StorageLocation
from sonara.services.modules import client as module_client
from sonara.services.storage import media, objects, registry
from sonara.services.storage.base import ObjectNotFound
from tests.helpers import complete_setup
from tests.module_storage import (
    MODULE_ADDRESS,
    MODULE_ID,
    MODULE_PORT,
    PASSWORD,
    SECRET,
    LoopbackTransport,
    create_location,
    create_provider,
    manifest,
    register_module,
)

sdk_module = pytest.importorskip("sonara_sdk.module", reason="the Sonara SDK (sonara_sdk) isn't installed")
sdk_testing = pytest.importorskip("sonara_sdk.testing")

pytestmark = pytest.mark.integration
API = "/api/v1/storage"


@pytest.fixture
def sdk(loopback: LoopbackTransport) -> Iterator[tuple[Any, Any, dict[str, Any]]]:
    module = sdk_module.Module(MODULE_ID, secret=SECRET)
    memory = sdk_testing.MemoryStorage()
    spec = manifest()["storage"]["providers"][0]
    module.storage_provider("disk", memory, name=spec["name"], description=spec["description"],
                            config_schema=spec["config_schema"], capabilities=spec["capabilities"],
                            max_object_mb=spec["max_object_mb"])  # fmt: skip
    body = {**manifest(), "storage": module.storage_manifest()}
    server = module.server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    loopback.routes[(MODULE_ADDRESS, MODULE_PORT)] = int(server.server_address[1])
    yield module, memory, body
    server.shutdown()
    server.server_close()


def test_sdk_module_as_a_storage_location(client: TestClient, db: Session, sdk: tuple[Any, Any, dict[str, Any]],
                                          tmp_path: Path) -> None:  # fmt: skip
    _module, memory, body = sdk
    admin = complete_setup(client)
    register_module(admin, body)
    provider = create_provider(admin)
    location = create_location(admin, provider["id"], prefix="lib")
    assert location["enabled"] and location["capabilities"]["server_side_copy"]
    loc = db.get(StorageLocation, uuid.UUID(location["id"]))
    assert loc is not None
    adapter = registry.adapter_for(db, loc)
    # upload (the SDK verifies size and SHA-256 before MemoryStorage sees the bytes), read back, ranges
    source = tmp_path / "song.bin"
    source.write_bytes(bytes(range(256)) * 400)
    result = objects.put_file(db, loc, "Artist/song.bin", source)
    assert result.method == "sha256" and "lib/Artist/song.bin" in memory.objects
    info = adapter.head("Artist/song.bin")
    assert info.size == source.stat().st_size and info.key == "Artist/song.bin"
    stream = adapter.open("Artist/song.bin", start=256, end=511)
    assert stream.read_all() == bytes(range(256)) and stream.content_range == f"bytes 256-511/{info.size}"
    assert adapter.open("Artist/song.bin").read_all() == source.read_bytes()
    # listing pages, server-side copy, delete, usage
    for i in range(3):
        adapter.write_stream(
            f"Artist/{i}.bin", [b"x" * i + b"!"], size=i + 1, sha256=hashlib.sha256(b"x" * i + b"!").digest()
        )
    page = adapter.list("Artist/", limit=2)
    assert len(page.objects) == 2 and page.cursor
    rest = adapter.list("Artist/", cursor=page.cursor, limit=2)
    assert len(page.objects) + len(rest.objects) == 4
    adapter.copy("Artist/song.bin", "Copies/song.bin")
    assert memory.objects["lib/Copies/song.bin"][0] == source.read_bytes()
    adapter.delete("Copies/song.bin")
    with pytest.raises(ObjectNotFound):
        adapter.head("Copies/song.bin")
    usage = adapter.usage()
    assert usage is not None and usage.object_count == len(memory.objects)
    # the SDK received the location's settings with every call
    assert ("head", "lib/Artist/song.bin") in memory.calls
    # a remote library root on it: staged reads for analysis work
    loc.purpose = "library"
    root = LibraryRoot(name="SDK library", path=media.remote_root_path(loc.id), storage_location_id=loc.id)
    db.add(root)
    db.commit()
    audio = AudioFile(library_root_id=root.id, relative_path="Artist/song.bin", size_bytes=info.size, mtime=utcnow(),
                      codec="mp3", container="mp3")  # fmt: skip
    db.add(audio)
    db.commit()
    with media.local_file(db, audio, purpose="analysis") as path:
        assert path.read_bytes() == source.read_bytes()


def test_sdk_rejects_tampered_requests(client: TestClient, sdk: tuple[Any, Any, dict[str, Any]]) -> None:
    _module, _memory, body = sdk
    admin = complete_setup(client)
    register_module(admin, body)
    target = client_target()
    path = module_client.storage_path("disk", "list")
    payload = b'{"config":{"password":"' + PASSWORD.encode() + b'"},"prefix":"","limit":10}'
    headers = module_client._signed(target, "POST", path, payload)  # sign one body, send another
    response = outbound.send("POST", target.entrypoint + path, content=payload.replace(b"10", b"99"), headers=headers,
                             allow_private=True, allow_http=True, timeout=5)  # fmt: skip
    assert response.status_code == 401 and response.json()["error"] == "bad_signature"
    status, answer = module_client.storage_json(target, "disk", "list", {"config": {"password": PASSWORD}, "prefix": ""},
                                         timeout=5)  # fmt: skip
    assert status == 200 and answer["objects"] == []


def client_target() -> module_client.Target:
    return module_client.Target(MODULE_ID, "Example Disk", f"http://storage-module:{MODULE_PORT}", SECRET)
