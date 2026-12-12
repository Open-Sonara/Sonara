"""Sonara Vault restore tests (Phase 40, decisions §11, spec 55.18): a point restored into a temporary database and
checked, the database always dropped (also when a check fails), "not available" without CREATEDB, a media sample
restored and decoded with FFmpeg (skipped without), leftovers swept, and the routes."""

from __future__ import annotations

import io
import math
import struct
import uuid
import wave
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.config import get_settings
from sonara.models import VaultAlert, VaultPolicy, VaultRecoveryPoint, VaultRestoreTest, VaultVerification
from sonara.services.vault import paths, recovery_checks, restore_tests
from tests.helpers import complete_setup
from tests.vault_helpers import FileSpec, builtin_destination, make_point, run_jobs_inline

pytestmark = pytest.mark.integration
API = "/api/v1"


def _databases() -> set[str]:
    engine = create_engine(get_settings().resolved_database_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            return set(conn.execute(text("SELECT datname FROM pg_database WHERE datname LIKE 'sonara_vault_test_%'"))
                       .scalars())  # fmt: skip
    finally:
        engine.dispose()


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("no database may be created")


def _can_create() -> bool:
    return restore_tests.can_create_databases()[0]


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services.vault import events

    seen: list[tuple[str, dict[str, Any]]] = []
    original = events.emit

    def emit(db: Session, name: str, payload: dict[str, Any]) -> None:
        seen.append((name, payload))
        original(db, name, payload)

    monkeypatch.setattr(events, "emit", emit)
    return seen


def _policy(db: Session, destination_id: uuid.UUID) -> VaultPolicy:
    policy = VaultPolicy(name=f"Policy {uuid.uuid4().hex[:6]}", categories=["database", "audio"],
                         destination_ids=[destination_id], restore_test={"every_days": 30})  # fmt: skip
    db.add(policy)
    db.commit()
    return policy


def _wav(seconds: float = 1.0) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(22050)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(i / 10))) for i in range(int(22050 * seconds))
        )
        out.writeframes(frames)
    return buffer.getvalue()


def test_a_metadata_restore_test_runs_end_to_end_and_drops_its_database(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any], captured: list[Any]
) -> None:
    if not _can_create():
        pytest.skip("the test database role can't create databases")
    admin = complete_setup(client)
    destination = builtin_destination(db)
    policy = _policy(db, destination.id)
    point = make_point(db, destination, policy_id=policy.id)
    r = admin.post(f"{API}/vault/restore-tests", json={"point_id": str(point.id), "scope": "metadata"})
    assert r.status_code == 202, r.text
    test_id = r.json()["test"]["id"]
    assert r.json()["test"]["status"] == "queued"
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    test = db.get(VaultRestoreTest, uuid.UUID(test_id))
    assert test is not None and test.status == "passed", (test.checks, test.report)
    assert test.database_name and test.database_name.startswith("sonara_vault_test_")
    assert test.database_name not in _databases()  # dropped (other test runs may share the server)
    for check in ("row_counts", "schema_at_head", "foreign_keys", "users_and_roles", "playlist_references",
                  "relationships", "configuration"):  # fmt: skip
        assert test.checks[check]["status"] == "passed", (check, test.checks[check])
    assert test.checks["media"]["status"] == "skipped"
    assert test.duration_s is not None and test.duration_s > 0
    assert test.report["throughput_bps"] > 0 and test.report["database"]["rows"] > 0
    stored = db.get(VaultRecoveryPoint, point.id)
    assert stored is not None and stored.verification == "sample_restore_passed" and stored.restore_tested_at
    completed = [p for n, p in captured if n == "vault.restore_test_completed"]
    assert len(completed) == 1 and str(completed[0]["test_id"]) == test_id
    assert not restore_tests.overdue(db, policy.id)
    assert not list(paths.area("drills").iterdir())

    page = admin.get(f"{API}/vault/restore-tests", params={"policy_id": str(policy.id)}).json()
    assert [t["id"] for t in page["items"]] == [test_id]
    one = admin.get(f"{API}/vault/restore-tests/{test_id}").json()
    assert one["status"] == "passed" and "sonara-local-test" not in str(one)  # never the database password
    assert admin.get(f"{API}/vault/restore-tests/{uuid.uuid4()}").status_code == 404


def test_a_failing_check_fails_the_test_and_still_drops_the_database(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any], captured: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    if not _can_create():
        pytest.skip("the test database role can't create databases")
    complete_setup(client)
    destination = builtin_destination(db)
    policy = _policy(db, destination.id)
    point = make_point(db, destination, policy_id=policy.id)
    seen: list[str] = []
    real = recovery_checks.database_checks

    def broken(conn: Any, *, amcheck_allowed: bool | None = None) -> dict[str, Any]:
        seen.append(str(conn.execute(text("SELECT current_database()")).scalar()))
        results = real(conn, amcheck_allowed=amcheck_allowed)
        results["foreign_keys"] = {"status": "failed", "message": "2 foreign keys aren't validated."}
        return results

    monkeypatch.setattr(recovery_checks, "database_checks", broken)
    restore_tests.start(db, point_id=point.id, scope="metadata", origin="manual", actor_id=None)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    test = db.scalar(select(VaultRestoreTest).where(VaultRestoreTest.point_id == point.id))
    assert test is not None and test.status == "failed"
    assert test.report["error"] == "Checks that didn't pass: foreign_keys."
    assert (
        seen and seen[0].startswith("sonara_vault_test_") and seen[0] != get_settings().resolved_database_url
    )
    assert seen[0] not in _databases()
    alert = db.scalar(select(VaultAlert).where(VaultAlert.kind == "restore_test_failed",
                                               VaultAlert.resolved_at.is_(None)))  # fmt: skip
    assert alert is not None and alert.subject_id == str(policy.id)
    assert [n for n, _ in captured].count("vault.restore_test_failed") == 1
    row = db.scalar(select(VaultVerification).where(VaultVerification.point_id == point.id))
    assert row is not None and row.level == "sample_restore" and row.status == "failed"


def test_without_createdb_the_test_is_not_available(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    point = make_point(db, destination)
    monkeypatch.setattr(restore_tests, "can_create_databases",
                        lambda: (False, False, "Sonara's database role can't create databases (CREATEDB)."))  # fmt: skip
    monkeypatch.setattr(restore_tests, "_create_database", _never)
    restore_tests.start(db, point_id=point.id, scope="metadata", origin="manual", actor_id=None)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    test = db.scalar(select(VaultRestoreTest).where(VaultRestoreTest.point_id == point.id))
    assert test is not None and test.status == "not_available"
    assert "CREATEDB" in test.report["error"] and test.database_name is None


def test_a_sample_media_test_restores_and_decodes_files(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any]
) -> None:
    from sonara.services.quality.decoding import ffmpeg_binary

    if not _can_create():
        pytest.skip("the test database role can't create databases")
    complete_setup(client)
    destination = builtin_destination(db)
    point = make_point(db, destination, files=[FileSpec("Artist/Album/01 Tone.wav", _wav()),
                                               FileSpec("Artist/Album/02 Tone.wav", _wav(0.5))])  # fmt: skip
    restore_tests.start(db, point_id=point.id, scope="sample_media", origin="manual", actor_id=None)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    test = db.scalar(select(VaultRestoreTest).where(VaultRestoreTest.point_id == point.id))
    assert test is not None and test.status == "passed", (test.checks, test.report)
    assert test.media_sampled == 2 and test.media_ok == 2
    media = test.checks["media"]
    if ffmpeg_binary() is None:
        assert media["decode"] == "not_available" and "FFmpeg isn't installed" in media["message"]
    else:
        assert media["decode"] == "checked" and media["decoded"] == 2 and media["decode_failed"] == 0
    assert not list(paths.area("drills").iterdir())

    # a damaged sample file fails the media check (and never reaches the drill folder unverified)
    from sonara.models import VaultObject

    obj = db.scalar(
        select(VaultObject).where(VaultObject.kind == "audio").order_by(VaultObject.name).limit(1)
    )
    assert obj is not None
    target = paths.repo_dir().joinpath(*obj.name.split("/"))
    data = target.read_bytes()
    target.write_bytes(data[:60] + bytes([data[60] ^ 0xFF]) + data[61:])
    restore_tests.start(db, point_id=point.id, scope="sample_media", origin="manual", actor_id=None)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    latest = db.scalars(select(VaultRestoreTest).where(VaultRestoreTest.point_id == point.id)
                        .order_by(VaultRestoreTest.created_at.desc())).first()  # fmt: skip
    assert latest is not None and latest.status == "failed" and latest.checks["media"]["mismatched"] == 1


def test_leftover_databases_and_drills_are_swept(client: TestClient, db: Session, vault_dir: Path) -> None:
    from datetime import timedelta

    from sonara.core.timeutil import utcnow

    if not _can_create():
        pytest.skip("the test database role can't create databases")
    complete_setup(client)
    destination = builtin_destination(db)
    point = make_point(db, destination, database=False, files=[FileSpec("a.flac", b"a" * 100)])
    name = f"{restore_tests.DB_PREFIX}{uuid.uuid4().hex[:8]}"
    restore_tests._create_database(name)
    stuck = VaultRestoreTest(point_id=point.id, scope="metadata", status="running", database_name=name,
                             created_at=utcnow() - timedelta(hours=7))  # fmt: skip
    db.add(stuck)
    db.commit()
    stray = paths.drill_dir(uuid.uuid4())
    (stray / "file-0").write_bytes(b"x")
    try:
        result = restore_tests.sweep_leftovers(db)
        db.commit()
        assert name not in _databases() and not stray.exists(), result
        db.expire_all()
        assert db.get(VaultRestoreTest, stuck.id).status == "failed"  # type: ignore[union-attr]
    finally:
        restore_tests._drop_database(name)


def test_restore_test_routes_validate_and_need_vault_manage(client: TestClient, app: Any, db: Session,
                                                            vault_dir: Path) -> None:  # fmt: skip
    from tests.helpers import login

    admin = complete_setup(client)
    destination = builtin_destination(db)
    media_only = make_point(db, destination, database=False, files=[FileSpec("a.flac", b"a" * 100)])
    r = admin.post(f"{API}/vault/restore-tests", json={"point_id": str(media_only.id), "scope": "metadata"})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "no_database", r.text
    assert admin.post(f"{API}/vault/restore-tests", json={"point_id": str(uuid.uuid4())}).status_code == 404
    assert admin.post(f"{API}/vault/restore-tests", json={"point_id": str(media_only.id),
                                                         "scope": "everything"}).status_code == 422  # fmt: skip
    admin.post(f"{API}/users", json={"username": "listener", "password": "listener-password-1",
                                     "display_name": "L", "roles": ["user"]})  # fmt: skip
    with TestClient(app, base_url="http://testserver") as raw:
        listener = login(raw, "listener", "listener-password-1")
        assert listener.get(f"{API}/vault/restore-tests").status_code == 403
        assert (
            listener.post(f"{API}/vault/restore-tests", json={"point_id": str(media_only.id)}).status_code
            == 403
        )
