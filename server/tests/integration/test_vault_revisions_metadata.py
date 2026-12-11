"""Phase 40 revisions (BV), metadata (spec 55.23): lyrics, tags, credits, version types and recording links are
recorded in the metadata history and can be undone; a field or a change set is restored with conflict detection
against later changes people made; operation ids group automated change sets; retention keeps what migrations and
locks still need."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    LibraryScan,
    MetadataChangeSet,
    MetadataLock,
    MigrationJob,
    MigrationJournalEntry,
    MigrationSource,
    TrackLyrics,
    User,
)
from sonara.services.library import scanner
from sonara.services.metadata import history
from sonara.services.vault import config, revisions_metadata
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_mp3(music_dir / "a" / "01.mp3", title="Concrete", artist="MC Lyric", album="Street Poems", track="1/2",
             year="1999", genre="Hip-Hop")  # fmt: skip
    make_mp3(music_dir / "a" / "02.mp3", title="Night Bus", artist="MC Lyric", album="Street Poems", track="2/2",
             year="1999", genre="Chillhop")  # fmt: skip
    admin = complete_setup(client)
    r = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def _track(api: ApiClient, title: str) -> dict[str, Any]:
    items = api.get("/api/v1/tracks", params={"limit": 100}).json()["items"]
    return next(t for t in items if t["title"] == title)


def _fields(api: ApiClient, track_id: str) -> dict[str, Any]:
    r = api.get(f"/api/v1/tracks/{track_id}/metadata")
    assert r.status_code == 200, r.text
    return dict(r.json()["fields"])


def _latest(api: ApiClient, track_id: str) -> dict[str, Any]:
    items = api.get("/api/v1/metadata/changes", params={"entity_id": track_id}).json()["items"]
    detail = api.get(f"/api/v1/metadata/changes/{items[0]['id']}").json()
    return dict(detail)


def test_lyrics_tags_credits_version_types_and_links_are_recorded_and_undone(
    lib: ApiClient, db: Session
) -> None:
    track = _track(lib, "Night Bus")
    tid = track["id"]
    # lyrics: an edit and a timing change are two change sets; undo puts each back
    r = lib.put(f"/api/v1/tracks/{tid}/lyrics", json={"lrc": "[00:01.00]First line\n[00:03.00]Second line"})
    assert r.status_code == 200, r.text
    edit = _latest(lib, tid)
    assert edit["action"] == "lyrics" and [e["field"] for e in edit["entries"]] == ["lyrics"]
    assert (
        edit["entries"][0]["old_value"] is None and "First line" in edit["entries"][0]["new_value"]["synced"]
    )
    assert edit["entries"][0]["restorable"] is True and edit["entries"][0]["id"]
    assert lib.put(f"/api/v1/tracks/{tid}/lyrics/offset", json={"offset_ms": 400}).status_code == 200
    offset = _latest(lib, tid)
    assert [(e["field"], e["old_value"], e["new_value"]) for e in offset["entries"]] == [
        ("lyrics_offset", 0, 400)
    ]
    assert lib.post(f"/api/v1/metadata/changes/{offset['id']}/undo").json()["conflicts"] == []
    db.expire_all()
    row = db.get(TrackLyrics, uuid.UUID(tid))
    assert row is not None and row.offset_ms == 0
    assert lib.post(f"/api/v1/metadata/changes/{edit['id']}/undo").json()["conflicts"] == []
    db.expire_all()
    row = db.get(TrackLyrics, uuid.UUID(tid))
    assert row is None or row.status not in ("found", "instrumental")

    # tags
    tag = lib.post("/api/v1/tags", json={"name": "Night drives"}).json()
    assert lib.put(f"/api/v1/tracks/{tid}/tags", json={"tag_ids": [tag["id"]]}).status_code == 200
    tagged = _latest(lib, tid)
    assert tagged["action"] == "tags"
    assert tagged["entries"][0]["new_value"] == {"ids": [tag["id"]], "names": ["Night drives"]}
    assert lib.post(f"/api/v1/metadata/changes/{tagged['id']}/undo").json()["conflicts"] == []
    assert lib.get(f"/api/v1/tracks/{tid}").json().get("tags", []) == []

    # credits: recorded with their lock; unlocking is recorded too
    r = lib.put(f"/api/v1/tracks/{tid}/credits", json={"credits": [{"name": "DJ Two", "role": "remixer"}]})
    assert r.status_code == 200, r.text
    credits = _latest(lib, tid)
    entry = credits["entries"][0]
    assert entry["field"] == "credits" and entry["new_locked"] is True and entry["old_locked"] is False
    assert [c["name"] for c in entry["new_value"]] == ["DJ Two"] and entry["new_value"][0]["origin"] == "user"
    assert lib.delete(f"/api/v1/tracks/{tid}/credits/lock").status_code == 200
    unlocked = _latest(lib, tid)
    assert unlocked["entries"][0]["field"] == "credits" and unlocked["entries"][0]["new_locked"] is False

    # version types
    r = lib.put(f"/api/v1/tracks/{tid}/version-types", json={"types": ["live"]})
    assert r.status_code == 200, r.text
    types = _latest(lib, tid)
    assert [(e["field"], e["new_value"]) for e in types["entries"]] == [("version_types", ["live"])]
    assert lib.post(f"/api/v1/metadata/changes/{types['id']}/undo").json()["conflicts"] == []
    assert (
        lib.post(f"/api/v1/metadata/changes/{types['id']}/restore", json={"value": "new"}).status_code == 200
    )
    restored = _latest(lib, tid)
    assert restored["action"] == "restore" and restored["restored_from_id"] == types["id"]
    assert restored["entries"][0]["new_value"] == ["live"]

    # recording links
    other = _track(lib, "Concrete")
    r = lib.post(
        f"/api/v1/tracks/{tid}/relationships", json={"kind": "derived_from", "related_track_id": other["id"]}
    )
    assert r.status_code == 201, r.text
    linked = _latest(lib, tid)
    assert linked["action"] == "relationships"
    link = next(e for e in linked["entries"] if e["field"] == "relationships")
    assert [(x["kind"], x["related_track_id"], x["status"]) for x in link["new_value"]] == [
        ("derived_from", other["id"], "confirmed")
    ]
    assert lib.post(f"/api/v1/metadata/changes/{linked['id']}/undo").json()["conflicts"] == []
    assert lib.get(f"/api/v1/tracks/{tid}/versions").json()["derived_from"] == []


def test_field_restore_refuses_on_a_later_change_unless_told(lib: ApiClient) -> None:
    tid = _track(lib, "Night Bus")["id"]
    first = lib.patch(f"/api/v1/tracks/{tid}", json={"title": "Night Bus (Edit)", "composer": "A. Writer"})
    assert first.status_code == 200, first.text
    first_set = lib.get(f"/api/v1/metadata/changes/{first.json()['change_set_id']}").json()
    title_entry = next(e for e in first_set["entries"] if e["field"] == "title")
    composer_entry = next(e for e in first_set["entries"] if e["field"] == "composer")
    later = lib.patch(f"/api/v1/tracks/{tid}", json={"title": "Night Bus (Later)"}).json()["change_set_id"]

    # field history lists both changes, newest first
    page = lib.get(
        "/api/v1/metadata/history", params={"entity_type": "track", "entity_id": tid, "field": "title"}
    )
    assert page.status_code == 200, page.text
    assert [h["change_set"]["id"] for h in page.json()["items"]] == [later, first_set["id"]]
    assert lib.get(
        "/api/v1/metadata/history", params={"entity_type": "track", "entity_id": tid, "limit": 1}
    ).json()["next_cursor"]

    refused = lib.post(f"/api/v1/metadata/history/{title_entry['id']}/restore", json={"value": "old"})
    assert refused.status_code == 409, refused.text
    details = refused.json()["error"]["details"]
    assert details["reason"] == "restore_conflict" and [c["change_set_id"] for c in details["conflicts"]] == [
        later
    ]
    assert _fields(lib, tid)["title"]["value"] == "Night Bus (Later)"

    # the whole change set with skip: the composer comes back, the title someone changed since stays
    skipped = lib.post(f"/api/v1/metadata/changes/{first_set['id']}/restore", json={"on_conflict": "skip"})
    assert skipped.status_code == 200, skipped.text
    body = skipped.json()
    assert [s["field"] for s in body["skipped"]] == ["title"]
    assert [r["entry_id"] for r in body["restored"]] == [composer_entry["id"]]
    fields = _fields(lib, tid)
    assert fields["title"]["value"] == "Night Bus (Later)" and fields["composer"]["value"] in (None, "")
    assert fields["composer"]["locked"] is True  # a restored value sticks

    # overwrite restores it; the restore is a change set that can be undone
    done = lib.post(
        f"/api/v1/metadata/history/{title_entry['id']}/restore", json={"on_conflict": "overwrite"}
    )
    assert done.status_code == 200, done.text
    assert _fields(lib, tid)["title"] == {"value": "Night Bus", "source": "user", "locked": True}
    restore_set = done.json()["change_set"]
    assert restore_set["action"] == "restore" and restore_set["restored_from_id"] == first_set["id"]
    assert lib.post(f"/api/v1/metadata/changes/{restore_set['id']}/undo").json()["conflicts"] == []
    assert _fields(lib, tid)["title"]["value"] == "Night Bus (Later)"
    # restoring to the value a field already holds changes nothing
    same = lib.post(f"/api/v1/metadata/history/{title_entry['id']}/restore", json={"value": "new",
                                                                                    "on_conflict": "overwrite"})  # fmt: skip
    assert same.status_code == 200 and same.json()["change_set"] is not None
    again = lib.post(f"/api/v1/metadata/history/{title_entry['id']}/restore", json={"value": "new",
                                                                                     "on_conflict": "overwrite"})  # fmt: skip
    assert again.json()["change_set"] is None and len(again.json()["unchanged"]) == 1

    # selected entries only; entries of another change set are refused
    sel = lib.post(f"/api/v1/metadata/changes/{first_set['id']}/restore",
                   json={"entry_ids": [str(uuid.uuid4())], "on_conflict": "overwrite"})  # fmt: skip
    assert sel.status_code == 422
    assert lib.post(f"/api/v1/metadata/history/{uuid.uuid4()}/restore", json={}).status_code == 404


def test_restore_needs_vault_restore(lib: ApiClient, client: TestClient, db: Session) -> None:
    tid = _track(lib, "Concrete")["id"]
    change = lib.patch(f"/api/v1/tracks/{tid}", json={"title": "Concrete 2"}).json()["change_set_id"]
    r = lib.post("/api/v1/users", json={"username": "plain", "password": "plain-password-1", "display_name": "Plain",
                                        "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    plain = login(TestClient(client.app, base_url="http://testserver"), "plain", "plain-password-1")
    assert plain.post(f"/api/v1/metadata/changes/{change}/restore", json={}).status_code == 403


def test_operation_ids_group_change_sets(lib: ApiClient, db: Session) -> None:
    admin = db.scalar(select(User).where(User.username == "admin"))
    op = uuid.uuid4()
    with revisions_metadata.operation(op):
        made = history.new_change_set(db, admin, action="edit", entity_type="track", summary="Automated")
    plain = history.new_change_set(db, admin, action="edit", entity_type="track", summary="By hand")
    db.commit()
    assert made.operation_id == op and plain.operation_id is None
    page = lib.get("/api/v1/metadata/changes", params={"operation_id": str(op)}).json()
    assert [c["id"] for c in page["items"]] == [str(made.id)] and page["items"][0]["operation_id"] == str(op)


def test_history_retention_keeps_what_is_still_needed(lib: ApiClient, db: Session) -> None:
    tid = uuid.UUID(_track(lib, "Concrete")["id"])
    current = lib.get("/api/v1/settings/vault").json()
    assert lib.put("/api/v1/settings/vault", json={**current, "metadata_history_days": 30}).status_code == 200
    admin = db.scalar(select(User).where(User.username == "admin"))
    assert admin is not None

    def old_set(summary: str, *, source: str = "user", lock: bool = False) -> MetadataChangeSet:
        cs = history.new_change_set(
            db, admin, action="edit", entity_type="track", summary=summary, source=source
        )
        history.record(db, cs, "track", tid, "comment", None, summary, old_locked=False if lock else None,
                       new_locked=True if lock else None)  # fmt: skip
        return cs

    plain, migrated, journaled, locking = (old_set("plain"), old_set("migrated", source="migration"),
                                           old_set("journaled"), old_set("locking", lock=True))  # fmt: skip
    db.add(MetadataLock(entity_type="track", entity_id=tid, field="comment"))
    source = MigrationSource(owner_id=admin.id, adapter="navidrome", name="Old server")
    db.add(source)
    db.flush()
    job = MigrationJob(source_id=source.id, owner_id=admin.id, kind="import", state="completed")
    db.add(job)
    db.flush()
    db.add(MigrationJournalEntry(job_id=job.id, op="updated", target_table="tracks", target_id=str(tid),
                                 change_set_id=journaled.id))  # fmt: skip
    ids = [plain.id, migrated.id, journaled.id, locking.id]
    db.execute(update(MetadataChangeSet).where(MetadataChangeSet.id.in_(ids))
               .values(created_at=utcnow() - timedelta(days=90)))  # fmt: skip
    recent = old_set("recent")
    db.commit()
    config.invalidate()
    result = revisions_metadata.trim_history(db)
    db.commit()
    assert result["deleted"] == 1
    left = set(db.scalars(select(MetadataChangeSet.id).where(MetadataChangeSet.id.in_([*ids, recent.id]))))
    assert left == {migrated.id, journaled.id, locking.id, recent.id}
