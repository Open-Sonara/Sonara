"""Sonara Vault (Phase 40) Explorer: a point's catalog indexed by the ``reindex`` job and paged with bounded memory
(50,000 tracks), searched and filtered; current permissions applied to historical data (own playlists only,
restrictions, deleted users' data hidden, users and settings for managers); points compared across an incremental
chain (added, removed, modified; the files list resolved through the chain); changes between dates; the Explorer's
sections."""

from __future__ import annotations

import tracemalloc
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import User, VaultDestination, VaultPointCopy, VaultRecoveryPoint, VaultRecycleBin
from sonara.services.vault import keys, paths, repository, restore_index
from sonara.services.vault.store import open_store
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_helpers import FileSpec, builtin_destination, run_jobs_inline

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture(autouse=True)
def other_builders(monkeypatch: pytest.MonkeyPatch) -> dict[str, set[str]]:
    """The recycle builder's ``hidden_subjects`` and the policies builder's budgets, faked (their stubs)."""
    from sonara.services.vault import budgets, deletions

    hidden: dict[str, set[str]] = {}
    monkeypatch.setattr(deletions, "hidden_subjects", lambda db: hidden)
    monkeypatch.setattr(budgets, "check_object", lambda db, **kw: None)
    monkeypatch.setattr(budgets, "record_transfer", lambda db, **kw: None)
    return hidden


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def catalog_point(
    db: Session,
    destination: VaultDestination,
    catalog: list[dict[str, Any]],
    *,
    files: list[FileSpec] | None = None,
    deleted: list[str] | None = None,
    kind: str = "full",
    parent: VaultRecoveryPoint | None = None,
    created_at: Any = None,
) -> VaultRecoveryPoint:
    """A complete point with a catalog index (the engine builder writes these; format: decisions §4) and a files
    list of ``files`` (``add``) and ``deleted`` asset ids (``del``)."""
    from sonara.services.migrate.instance import instance_id

    point = VaultRecoveryPoint(kind=kind, status="creating", parent_id=parent.id if parent else None,
                               categories=["catalog"])  # fmt: skip
    db.add(point)
    db.flush()
    store = open_store(db, destination)
    encryption = keys.encryption_for(db, destination)
    if repository.read_header(store) is None:
        repository.init_repository(store, repository_id=destination.repository_id, encrypted=encryption.encrypted,
                                   instance_id=instance_id(db), key_ids=[])  # fmt: skip
    manifest: dict[str, Any] = {
        "id": point.id, "kind": kind, "policy": None, "parent": parent.id if parent else None, "base": None,
        "created_at": utcnow(), "status": "complete", "categories": ["catalog"], "coverage": {}, "boundary": {},
        "counts": {}, "key_id": encryption.key_id, "database": None, "files": None, "catalog": None, "config": None,
        "instance_id": instance_id(db), "sonara_version": "test", "note": None,
    }  # fmt: skip
    with paths.scratch("test-catalog") as work:
        entries: list[dict[str, Any]] = []
        for spec in files or []:
            source = work / f"f-{uuid.uuid4().hex}"
            source.write_bytes(spec.data)
            put = repository.put_object(db, store, destination, source, spec.type, encryption, work_dir=work)
            entries.append({"op": "add", "t": spec.type, "id": spec.asset_id, "track": spec.track_id,
                            "root": spec.root_id, "path": spec.path, "size": put.object.plaintext_size,
                            "sha256": put.object.plaintext_sha256.hex(), "obj": put.object.name,
                            "stored_size": put.object.stored_size, "state": "stored"})  # fmt: skip
        entries += [{"op": "del", "t": "audio", "id": asset} for asset in deleted or []]
        for part, records in (("files", entries), ("catalog", catalog)):
            if not records and part == "files":
                continue
            listing = work / f"{part}.jsonl.gz"
            repository.write_jsonl(records, listing)
            row = repository.put_named(db, store, destination, repository.point_file_name(point.id, part, encryption),
                                       listing, "manifest" if part == "files" else "catalog", encryption,
                                       work_dir=work)  # fmt: skip
            manifest[part] = {"object": row.name, "sha256": row.plaintext_sha256.hex(), "size": row.plaintext_size,
                              "stored_size": row.stored_size, "entries": len(records)}  # fmt: skip
    stored, digest = repository.write_point_manifest(store, manifest, encryption)
    db.add(VaultPointCopy(point_id=point.id, destination_id=destination.id, state="stored", manifest_name=stored.name,
                          manifest_sha256=digest))  # fmt: skip
    point.status, point.completed_at = "complete", utcnow()
    if created_at is not None:
        point.created_at = created_at
    db.commit()
    return point


def _indexed(db: Session, point: VaultRecoveryPoint, dispatched: list[Any]) -> Path:
    path, _job = restore_index.ensure(db, point)
    if path is None:
        db.commit()
        assert run_jobs_inline(dispatched) == ["completed"]
        path = restore_index.find_index(db, point)
    assert path is not None
    return path


def test_explorer_pages_a_large_catalog_with_bounded_memory(client: TestClient, db: Session, vault_dir: Path,
                                                            dispatched: list[Any]) -> None:  # fmt: skip
    admin = complete_setup(client)
    destination = builtin_destination(db)
    artist = str(uuid.uuid4())
    album = str(uuid.uuid4())
    records: list[dict[str, Any]] = [{"k": "artist", "id": artist, "name": "The Band"},
                                     {"k": "album", "id": album, "title": "Big Album", "artist_id": artist}]  # fmt: skip
    records += [{"k": "track", "id": str(uuid.uuid4()), "title": f"Song {i:05d}", "album_id": album,
                 "artists": [{"id": artist, "name": "The Band"}], "explicit": i % 10 == 0, "duration_ms": 1000 + i}
                for i in range(50_000)]  # fmt: skip
    records.append({"k": "counts", "tracks": 50_000})
    point = catalog_point(db, destination, records)

    # before the index exists the answer says so and names the job
    first = admin.get(f"{API}/vault/recovery-points/{point.id}/contents")
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "preparing" and first.json()["job_id"]
    tracemalloc.start()
    try:
        assert run_jobs_inline(dispatched) == ["completed"]
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024 * 1024, f"indexing used {peak} bytes"

    body = admin.get(f"{API}/vault/recovery-points/{point.id}/contents").json()
    assert body["state"] == "ready" and body["counts"]["tracks"] == 50_000 and body["counts"]["albums"] == 1
    seen: list[str] = []
    cursor = None
    for _ in range(3):
        page = admin.get(f"{API}/vault/recovery-points/{point.id}/contents",
                         params={"kind": "tracks", "limit": 200, **({"cursor": cursor} if cursor else {})}).json()  # fmt: skip
        assert len(page["items"]) == 200
        seen += [i["name"] for i in page["items"]]
        cursor = page["next_cursor"]
    assert seen == [f"Song {i:05d}" for i in range(600)]
    found = admin.get(f"{API}/vault/recovery-points/{point.id}/contents",
                      params={"kind": "tracks", "q": "song 4999"}).json()  # fmt: skip
    assert [i["name"] for i in found["items"]] == [f"Song {49990 + i:05d}" for i in range(10)]
    by_artist = admin.get(f"{API}/vault/recovery-points/{point.id}/contents",
                          params={"kind": "tracks", "artist_id": artist, "limit": 5}).json()  # fmt: skip
    assert len(by_artist["items"]) == 5 and by_artist["next_cursor"]
    one = by_artist["items"][0]
    detail = admin.get(f"{API}/vault/recovery-points/{point.id}/contents/tracks/{one['id']}").json()
    assert detail["name"] == "Song 00000" and detail["data"]["album_id"] == album and detail["media"] == []
    assert (
        admin.get(f"{API}/vault/recovery-points/{point.id}/contents", params={"kind": "bogus"}).status_code
        == 400
    )


def test_explorer_applies_current_permissions(client: TestClient, app: Any, db: Session, vault_dir: Path,
                                              dispatched: list[Any], other_builders: dict[str, set[str]]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    _person(admin, "other", "user")
    _person(admin, "careful", "user")
    listener, careful = _as(app, "listener"), _as(app, "careful")
    me, other = _user(db, "listener"), _user(db, "other")
    gone = str(uuid.uuid4())  # a deleted account
    db.execute(update(User).where(User.username == "careful").values(restrictions={"hide_explicit": True}))
    db.commit()
    destination = builtin_destination(db)
    clean, rude, unknown = (str(uuid.uuid4()) for _ in range(3))
    point = catalog_point(db, destination, [
        {"k": "playlist", "id": str(uuid.uuid4()), "name": "Mine", "owner_id": str(me.id), "entries": []},
        {"k": "playlist", "id": str(uuid.uuid4()), "name": "Theirs", "owner_id": str(other.id)},
        {"k": "playlist", "id": str(uuid.uuid4()), "name": "Gone user's", "owner_id": gone},
        {"k": "user", "id": gone, "username": "former"},
        {"k": "user", "id": str(me.id), "username": "listener"},
        {"k": "track", "id": clean, "title": "Clean", "explicit": False},
        {"k": "track", "id": rude, "title": "Rude", "explicit": True},
        {"k": "track", "id": unknown, "title": "Unknown"},
        {"k": "settings", "id": "general", "group": "general"},
    ])  # fmt: skip
    _indexed(db, point, dispatched)
    other_builders["user"] = {gone}
    url = f"{API}/vault/recovery-points/{point.id}/contents"

    mine = listener.get(url, params={"kind": "playlists"}).json()
    assert [i["name"] for i in mine["items"]] == ["Mine"]
    assert (
        "users" not in mine["counts"] and "settings" not in mine["counts"] and "media" not in mine["counts"]
    )
    assert listener.get(url, params={"kind": "users"}).status_code == 403
    theirs = admin.get(url, params={"kind": "playlists"}).json()
    assert sorted(i["name"] for i in theirs["items"]) == [
        "Mine",
        "Theirs",
    ]  # the deleted user's is never shown
    assert [i["name"] for i in admin.get(url, params={"kind": "users"}).json()["items"]] == ["listener"]
    others = next(i for i in theirs["items"] if i["name"] == "Theirs")
    assert listener.get(f"{url}/playlists/{others['id']}").status_code == 404
    assert admin.get(f"{url}/playlists/{others['id']}").status_code == 200
    # current restrictions: explicit tracks and tracks the catalog can't prove clean are hidden
    assert [i["name"] for i in careful.get(url, params={"kind": "tracks"}).json()["items"]] == ["Clean"]
    assert len(listener.get(url, params={"kind": "tracks"}).json()["items"]) == 3
    other_builders["track"] = {rude}
    assert sorted(i["name"] for i in admin.get(url, params={"kind": "tracks"}).json()["items"]) == [
        "Clean",
        "Unknown",
    ]
    # sections
    assert listener.get(url, params={"section": "configuration"}).status_code == 403
    bin_entry = VaultRecycleBin(entity_type="playlist", entity_id=str(uuid.uuid4()), label="Old list",
                                owner_id=me.id, created_at=utcnow() + timedelta(seconds=1))  # fmt: skip
    db.add_all([bin_entry, VaultRecycleBin(entity_type="playlist", entity_id=str(uuid.uuid4()), label="Not mine",
                                           owner_id=other.id, created_at=utcnow() + timedelta(seconds=1))])  # fmt: skip
    db.commit()
    deleted = listener.get(url, params={"section": "deleted"}).json()
    assert [e["label"] for e in deleted["recycle_bin"]] == ["Old list"] and "deletion_records" not in deleted
    assert len(admin.get(url, params={"section": "deleted"}).json()["recycle_bin"]) == 2
    assert admin.get(url, params={"section": "operations"}).json()["items"] == []
    assert admin.get(url, params={"section": "configuration"}).json()["available"] is False


def test_compare_across_an_incremental_chain_and_changes_between_dates(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any]
) -> None:
    admin = complete_setup(client)
    destination = builtin_destination(db)
    t1, t2, t3, t4 = (str(uuid.uuid4()) for _ in range(4))
    a1, a2, a4 = (str(uuid.uuid4()) for _ in range(3))
    now = utcnow()
    full = catalog_point(db, destination, [
        {"k": "track", "id": t1, "title": "One"}, {"k": "track", "id": t2, "title": "Two"},
        {"k": "track", "id": t3, "title": "Three"},
    ], files=[FileSpec("a/one.flac", b"one", asset_id=a1, track_id=t1),
              FileSpec("a/two.flac", b"two", asset_id=a2, track_id=t2)],
        created_at=now - timedelta(days=2))  # fmt: skip
    incremental = catalog_point(db, destination, [
        {"k": "track", "id": t1, "title": "One"}, {"k": "track", "id": t2, "title": "Two (remastered)"},
        {"k": "track", "id": t4, "title": "Four"},
    ], files=[FileSpec("a/four.flac", b"four", asset_id=a4, track_id=t4)], deleted=[a1], kind="incremental",
        parent=full, created_at=now - timedelta(days=1))  # fmt: skip

    r = admin.post(f"{API}/vault/recovery-points/compare", json={"from_point_id": str(incremental.id),
                                                                "to_point_id": str(full.id)})  # fmt: skip
    assert r.status_code == 200 and r.json()["state"] == "preparing", r.text
    run_jobs_inline(dispatched)
    body = admin.post(f"{API}/vault/recovery-points/compare", json={"from_point_id": str(full.id),
                                                                   "to_point_id": str(incremental.id)}).json()  # fmt: skip
    assert body["from"]["id"] == str(full.id) and body["to"]["id"] == str(incremental.id)
    assert body["counts"]["tracks"] == {"added": 1, "removed": 1, "modified": 1}
    for change, name in (("added", "Four"), ("removed", "Three"), ("modified", "Two (remastered)")):
        page = admin.post(f"{API}/vault/recovery-points/compare", json={
            "from_point_id": str(full.id), "to_point_id": str(incremental.id), "kind": "tracks",
            "change": change}).json()  # fmt: skip
        assert [i["name"] for i in page["items"]] == [name]
    # the incremental point's media resolve through its chain: two and four (one was deleted)
    media = admin.get(
        f"{API}/vault/recovery-points/{incremental.id}/contents", params={"kind": "media"}
    ).json()
    assert sorted(m["file_name"] for m in media["items"]) == ["four.flac", "two.flac"]
    assert all("obj" not in m and "object" not in m for m in media["items"])

    changes = admin.get(f"{API}/vault/changes", params={"from": (now - timedelta(days=3)).isoformat(),
                                                         "to": now.isoformat()}).json()  # fmt: skip
    assert changes["from"]["id"] == str(full.id) and changes["to"]["id"] == str(incremental.id)
    assert changes["counts"]["tracks"]["added"] == 1 and changes["offset_s"]["from"] > 0
    assert admin.get(f"{API}/vault/changes", params={"from": now.isoformat(),
                                                      "to": (now - timedelta(days=1)).isoformat()}).status_code == 400  # fmt: skip


def test_cached_indexes_of_gone_points_are_removed(client: TestClient, db: Session, vault_dir: Path,
                                                   dispatched: list[Any]) -> None:  # fmt: skip
    complete_setup(client)
    destination = builtin_destination(db)
    point = catalog_point(db, destination, [{"k": "track", "id": str(uuid.uuid4()), "title": "x"}])
    path = _indexed(db, point, dispatched)
    assert path.is_file()
    point.status = "deleted"
    db.commit()
    assert restore_index._clean_indexes(db) == {"removed": 1}
    assert not path.exists()
    db.execute(update(VaultPointCopy).values(state="deleted"))
    db.commit()


def test_migration_run_links_its_before_and_after_points(client: TestClient, app: Any, db: Session, vault_dir: Path,
                                                         dispatched: list[Any]) -> None:  # fmt: skip
    """§55.32: the comparison linked from a migration run is the point its ``migration.import`` operation made and the
    newest point after the run (states say what's missing); nothing for people without ``vault.use``."""
    from types import SimpleNamespace

    from sonara.models import VaultOperation
    from sonara.services.vault import restore_explorer

    admin = complete_setup(client)
    _person(admin, "rita", "restricted")
    start = utcnow() - timedelta(hours=2)
    earlier = VaultRecoveryPoint(kind="full", status="complete", categories=["database"],
                                 created_at=start - timedelta(days=1))  # fmt: skip
    operation = VaultOperation(
        kind="migration.import", status="completed", requirement="best_effort", origin="migration"
    )
    db.add_all([earlier, operation])
    db.flush()
    protected = VaultRecoveryPoint(kind="full", status="complete", categories=["database"], operation_id=operation.id,
                                   created_at=start + timedelta(seconds=5))  # fmt: skip
    db.add(protected)
    db.commit()
    job = SimpleNamespace(
        kind="import", created_at=start - timedelta(minutes=5), started_at=start, finished_at=None
    )
    owner = _user(db, "admin")

    running = restore_explorer.migration_comparison(db, owner, job)
    assert running is not None
    assert (running["state"], running["from_point_id"], running["from_migration_point"]) == ("running", protected.id,
                                                                                          True)  # fmt: skip
    job.finished_at = start + timedelta(hours=1)
    assert restore_explorer.migration_comparison(db, owner, job)["state"] == "needs_point"
    after = VaultRecoveryPoint(kind="incremental", status="complete", categories=["database"], parent_id=protected.id,
                               created_at=start + timedelta(hours=1, minutes=10))  # fmt: skip
    db.add(after)
    db.commit()
    ready = restore_explorer.migration_comparison(db, owner, job)
    assert ready is not None
    assert (ready["state"], ready["from_point_id"], ready["to_point_id"]) == ("ready", protected.id, after.id)

    # Without the operation's point, the newest point before the run started stands in (and says so).
    protected.operation_id = None
    db.commit()
    fallback = restore_explorer.migration_comparison(db, owner, job)
    assert fallback is not None
    assert (fallback["from_point_id"], fallback["from_migration_point"]) == (earlier.id, False)
    assert restore_explorer.migration_comparison(db, _user(db, "rita"), job) is None
    job.kind = "rollback"
    assert restore_explorer.migration_comparison(db, owner, job) is None
