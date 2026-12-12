"""Helpers for the recycle bin tests (Phase 40, Sonara Vault).

- ``guarded`` (fixture): a stand-in for the automation builder's ``protection.guard`` / ``finish`` that records an
  operation row and every call (``[{"kind", "origin", "entities", "media", "id"} | {"finish", "id"}]``).
- ``journal`` (fixture): the deletion record journal in the test's own folder.
- ``person`` / ``as_user``: an account with one role, and a signed-in client for it.
- ``rescan``: a scan of one library (or all), run in-process.
- ``entry`` / ``trash``: the recycle bin API for one entry, and moving things to the bin.
- ``lib`` (fixture): a managed, writable library and a read-only one, scanned (:class:`Lib`).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Album, LibraryScan, Track, VaultOperation
from sonara.services.library import scanner
from sonara.services.vault import deletions, protection
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

API = "/api/v1"
BIN = f"{API}/vault/recycle-bin"


@pytest.fixture
def guarded(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def guard(db: Session, kind: str, *, actor_id: uuid.UUID | None, origin: str,
              entities: list[tuple[str, str]] | None = None, media: list[dict[str, Any]] | None = None,
              summary: str, override: dict[str, Any] | None = None) -> VaultOperation:  # fmt: skip
        operation = VaultOperation(kind=kind, status="protected", requirement="best_effort", actor_id=actor_id,
                                   origin=origin, summary=summary,
                                   affected={"entities": [list(e) for e in entities or []], "media": media or []})  # fmt: skip
        db.add(operation)
        db.flush()
        calls.append(
            {"kind": kind, "origin": origin, "entities": entities, "media": media, "id": operation.id}
        )
        return operation

    def finish(db: Session, operation_id: uuid.UUID, *, status: str, error: str | None = None) -> None:
        operation = db.get(VaultOperation, operation_id)
        assert operation is not None
        operation.status, operation.error, operation.finished_at = status, error, utcnow()
        db.flush()
        calls.append({"finish": status, "id": operation_id})

    monkeypatch.setattr(protection, "guard", guard)
    monkeypatch.setattr(protection, "finish", finish)
    return calls


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "vault-journal" / "deletions.jsonl"
    path.parent.mkdir()
    monkeypatch.setattr(deletions, "journal_path", lambda: path)
    return path


def person(admin: ApiClient, name: str, role: str) -> str:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                         "display_name": name.title(), "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def as_user(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def rescan(db: Session, root_id: uuid.UUID | None = None) -> str:
    scan, _ = scanner.request_scan(db, root_id=root_id, kind="full", trigger="manual", enqueue=False)
    db.commit()
    result = scanner.run_scan(scan.id)
    db.expire_all()
    return result


def entry(api: ApiClient, entry_id: str) -> dict[str, Any]:
    r = api.get(f"{BIN}/{entry_id}")
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


def trash(api: ApiClient, entity_type: str, ids: list[str], **body: Any) -> dict[str, Any]:
    r = api.post(f"{BIN}/trash", json={"entity_type": entity_type, "ids": ids, **body})
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


@dataclass
class Lib:
    admin: ApiClient
    managed: Path
    existing: Path
    roots: dict[str, uuid.UUID]
    tracks: dict[str, str]
    albums: dict[str, str]


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> Lib:
    """Managed (writable): "Band" — "Album": "One", "Two"; "Solo" — "Single": "Solo". Existing (read-only): "Elder"
    — "Ancient": "Old"."""
    managed, existing = music_dir / "Managed", music_dir / "Existing"
    make_mp3(
        managed / "Band" / "Album" / "01 One.mp3", title="One", artist="Band", album="Album", track="1/2"
    )
    make_mp3(
        managed / "Band" / "Album" / "02 Two.mp3", title="Two", artist="Band", album="Album", track="2/2"
    )
    make_mp3(
        managed / "Solo" / "Single" / "01 Solo.mp3", title="Solo", artist="Solo", album="Single", track="1/1"
    )
    make_mp3(existing / "Old" / "Old.mp3", title="Old", artist="Elder", album="Ancient", track="1/1")
    admin = complete_setup(client)
    roots = {}
    for name, body in (("Managed", {"managed": True}), ("Existing", {"read_only": True})):
        r = admin.post(f"{API}/library/roots", json={"name": name, "path": str(music_dir / name), **body})
        assert r.status_code == 201, r.text
        roots[name] = uuid.UUID(r.json()["id"])
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()
    tracks = {t.title: str(t.id) for t in db.scalars(select(Track))}
    assert set(tracks) == {"One", "Two", "Solo", "Old"}
    albums = {a.title: str(a.id) for a in db.scalars(select(Album))}
    return Lib(admin, managed, existing, roots, tracks, albums)
