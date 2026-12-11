"""Sonara Flow system actions: library report, audio integrity, backups, integration checks, discovery feedback."""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

import sonara.services.flow.nodes.actions_system  # noqa: F401  (registers the nodes)
from sonara.models import (
    AudioFeatures,
    AudioFile,
    DiscoveryFeedback,
    Notification,
    RecommendationHide,
    Track,
    VaultJob,
)
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import (
    FLOW,
    action_graph,
    build_library,
    dry_run,
    make_user,
    one_action,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _publish_status(api: ApiClient, g: dict[str, Any], scope: str = "personal") -> int:
    wf = api.post(f"{FLOW}/workflows", json={"name": "W", "scope": scope, "graph": g})
    assert wf.status_code == 201, wf.text
    return int(api.post(f"{FLOW}/workflows/{wf.json()['id']}/publish").status_code)


def _audio(db: Session, track_id: str) -> AudioFile:
    db.expire_all()
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None and track.primary_audio_file_id is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    return audio


def test_library_report_and_integrity(admin: ApiClient, client: TestClient, db: Session, music_dir: Path,
                                      dispatched: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    (music_dir / "C").mkdir()
    (music_dir / "C" / "broken.mp3").write_bytes(b"this is not audio" * 100)
    lib = build_library(admin, db, music_dir)
    bravo, charlie = lib["tracks"]["Bravo"]["id"], lib["tracks"]["Charlie"]["id"]
    db.execute(update(AudioFile).where(AudioFile.id == _audio(db, bravo).id).values(status="missing"))
    audio = _audio(db, charlie)
    db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=1, status="failed", error="bad frame",
                         file_size=audio.size_bytes, file_mtime=audio.mtime))  # fmt: skip
    db.commit()
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]

    report = one_action(admin, dispatched, "action.system.library_report", notify="me")
    assert report["state"] == "completed", report
    out = report["output"]
    assert out["counts"]["missing_files"] == 1 and out["counts"]["unreadable_files"] == 1
    assert out["counts"]["analysis_failed"] == 1 and out["sent"] == 1
    assert {p["problem"] for p in out["problems"]} == {"missing", "unreadable", "analysis_failed"}
    assert (
        out["libraries"][0]["name"] == "Music"
        and out["storage"]
        and "missing and 1 unreadable" in out["summary"]
    )
    notes = list(db.scalars(select(Notification).where(Notification.user_id == uuid.UUID(me),
                                                       Notification.title == "Library report")))  # fmt: skip
    assert len(notes) == 1

    # the dry run computes the same report and sends nothing
    test = dry_run(admin, dispatched, "action.system.library_report", notify="me")
    assert test["simulated"] and test["output"]["counts"] == out["counts"] and test["output"]["sent"] == 0
    db.expire_all()
    assert db.scalar(select(Notification.count).where(Notification.id == notes[0].id)) == 1

    # permissions and scopes: a standard user lacks system.view; only system workflows notify administrators
    uma, _ = make_user(admin, client, "uma")
    denied = one_action(uma, dispatched, "action.system.library_report")
    assert denied["state"] == "failed" and denied["error"]["code"] == "permission_missing"
    assert _publish_status(admin, action_graph("action.system.library_report", notify="admins")) == 422

    whole = one_action(admin, dispatched, "action.system.verify_integrity")
    assert whole["state"] == "completed" and whole["output"]["ok"] is False
    assert whole["output"]["counts"] == {
        "unreadable": 1,
        "missing": 1,
        "analysis_failed": 1,
        "fingerprint_failed": 0,
    }

    alpha = lib["tracks"]["Alpha"]["id"]
    fine = one_action(admin, dispatched, "action.system.verify_integrity", mode="track", track_id=alpha)
    assert fine["output"]["ok"] is True and fine["output"]["file"]["status"] == "present", fine
    gone = _audio(db, bravo)
    (music_dir / gone.relative_path).unlink()
    missing = one_action(admin, dispatched, "action.system.verify_integrity", mode="track", track_id=bravo)
    assert {p["problem"] for p in missing["output"]["problems"]} == {"missing", "missing_on_disk"}

    # decoding uses the analysis service (FFmpeg is replaced here)
    from sonara.services.analysis import service as analysis

    monkeypatch.setattr(analysis, "analyze_track_now",
                        lambda db, track: SimpleNamespace(status="failed", error="invalid data"))  # fmt: skip
    decoded = one_action(admin, dispatched, "action.system.verify_integrity", mode="track", track_id=charlie,
                         decode=True)  # fmt: skip
    assert decoded["output"]["decoded"] is True
    assert {p["problem"] for p in decoded["output"]["problems"]} == {"analysis_failed", "decode_failed"}


def test_backup_integration_and_feedback(admin: ApiClient, client: TestClient, db: Session, music_dir: Path,
                                         dispatched: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    # backups: system workflows only, one at a time, the work starts after commit (Sonara Vault jobs since Phase 40)
    from sonara.services.vault import jobs as vault_jobs

    assert _publish_status(admin, action_graph("action.system.backup")) == 422
    test = dry_run(admin, dispatched, "action.system.backup", scope="system")
    assert test["simulated"] and test["output"]["would"] == "Run Essential Protection now"
    assert db.scalar(select(VaultJob.id)) is None
    first = one_action(admin, dispatched, "action.system.backup", scope="system")
    assert first["state"] == "completed" and first["output"]["already_running"] is False, first
    job = db.get(VaultJob, uuid.UUID(first["output"]["backup_id"]))
    assert job is not None and job.kind == "backup" and job.status == "queued" and job.origin == "flow"
    assert "database" in job.params["categories"]
    assert (vault_jobs.TASK, {"job_id": str(job.id)}) in dispatched
    again = one_action(admin, dispatched, "action.system.backup", scope="system", retention="keep")
    assert again["output"] == {"backup_id": str(job.id), "status": "queued", "already_running": True}

    # integration checks
    unknown = one_action(admin, dispatched, "action.system.refresh_integration", provider="nope")
    assert unknown["state"] == "failed" and unknown["error"]["code"] == "integration_unknown_provider"
    from sonara.services import providers

    monkeypatch.setattr(
        providers, "check", lambda db, pid: {"ok": False, "error": "down", "health": {"requests": 3}}
    )
    soft = one_action(admin, dispatched, "action.system.refresh_integration", provider="deezer")
    assert (
        soft["state"] == "completed" and soft["output"]["ok"] is False and soft["output"]["name"] == "Deezer"
    )
    hard = one_action(admin, dispatched, "action.system.refresh_integration", provider="deezer",
                      fail_if_unhealthy=True)  # fmt: skip
    assert hard["state"] == "failed" and hard["error"]["code"] == "integration_unavailable"
    uma, uma_id = make_user(admin, client, "uma")
    denied = one_action(uma, dispatched, "action.system.refresh_integration", provider="deezer")
    assert denied["state"] == "failed" and denied["error"]["code"] == "permission_missing"

    # discovery feedback acts for the owner, or for the chosen person in a system workflow
    lib = build_library(admin, db, music_dir)
    alpha = lib["tracks"]["Alpha"]["id"]
    hide = one_action(uma, dispatched, "action.system.discovery_feedback", track_id=alpha)
    assert hide["state"] == "completed" and hide["output"] == {
        "subject": "track",
        "key": alpha,
        "feedback": "hide",
    }
    assert db.get(RecommendationHide, (uuid.UUID(uma_id), "track", uuid.UUID(alpha))) is not None
    test = dry_run(uma, dispatched, "action.system.discovery_feedback", subject="artist", track_id=alpha)
    assert test["output"]["would"] == "Show less like the artist “Band A” in Discover"
    assert db.scalar(select(DiscoveryFeedback.id)) is None
    assert (
        _publish_status(admin, action_graph("action.system.discovery_feedback", track_id=alpha), "system")
        == 422
    )
    for_uma = one_action(admin, dispatched, "action.system.discovery_feedback", scope="system", subject="artist",
                         feedback="less", track_id=alpha, as_user=uma_id)  # fmt: skip
    assert for_uma["state"] == "completed", for_uma
    row = db.scalar(select(DiscoveryFeedback))
    assert (
        row is not None
        and row.user_id == uuid.UUID(uma_id)
        and row.subject == "artist"
        and row.action == "less"
    )
    assert _publish_status(uma, action_graph("action.system.discovery_feedback", as_user=uma_id)) == 422
