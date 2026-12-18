"""Sonara Time Machine (Phase 41), personal area: privacy and sharing. The ``time_machine`` export section (before
the listening history), deleting all Time Machine data (a job that runs even while Time Machine is off, recorded so a
Vault restore deletes it again), what deleting listening history takes from Time Machine (directly and when Vault
re-applies it), the account's image folder, and in-instance shares: the preview is exactly what's stored, every
redaction switch, people and roles as recipients, revoking, the ``allow_sharing`` switch and the recipient's own
library restrictions. Sessions belong to another area: their lookup is faked here.
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    ListeningEvent,
    TimeMachineChapter,
    TimeMachineComparison,
    TimeMachineEra,
    TimeMachineEraAnalysis,
    TimeMachineExclusion,
    TimeMachineForgotten,
    TimeMachineImage,
    TimeMachineJob,
    TimeMachineLedger,
    TimeMachineMemory,
    TimeMachineMilestone,
    TimeMachineMissing,
    TimeMachineMix,
    TimeMachineMixSnapshot,
    TimeMachineMonth,
    TimeMachineRef,
    TimeMachineRun,
    TimeMachineShare,
    TimeMachineState,
    TimeMachineSubstitution,
    User,
    VaultDeletionRecord,
)
from sonara.services.timemachine import images, preferences, sessions, shares
from sonara.services.vault import deletions
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.recycle_helpers import guarded, journal
from tests.timemachine_helpers import (
    PASSWORD,
    WEST,
    Play,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
    set_settings,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal")]
__all__ = ["guarded", "journal"]

API = "/api/v1"
TM = f"{API}/timemachine"


def west(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=ZoneInfo(WEST))


def fake_session(
    db: Session, sc: Any, session_id: uuid.UUID, *, gap_min: int | None = None
) -> dict[str, Any]:
    event = db.get(ListeningEvent, session_id)
    if event is None or event.user_id != sc.user_id:
        raise NotFound("Session not found.")
    start = event.started_at
    return {"id": session_id, "day": start.astimezone(ZoneInfo(sc.tz)).date(), "start": start,
            "end": start + timedelta(minutes=40), "approximate": False, "plays": 3, "listened_ms": 540_000,
            "unknown_durations": 0, "sources": ["Spotify"], "reconstructed": True}  # fmt: skip


def png(color: str = "red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def people(client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(sessions, "get", fake_session)
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": WEST}).status_code == 200
    found: dict[str, Any] = {"admin": admin, "owner": owner, "client": client}
    for name, hide in (("friend", False), ("kid", True)):
        found[f"{name}_user"] = make_user(db, name, tz=WEST, hide_explicit=hide)
        found[name] = login(TestClient(client.app, base_url="http://testserver"), name, PASSWORD)
    return found


def personal_data(admin: ApiClient, db: Session, owner: User) -> dict[str, Any]:
    """A memory, a chapter, an image, an exclusion, a share and what other areas keep (made directly)."""
    track = make_track(db, "Song A", artist="Alpha", album="First")
    seed_events(db, owner, [Play(west(2025, 1, d), track) for d in (3, 4, 5)])
    image = admin.post(f"{TM}/images", files={"file": ("a.png", png(), "image/png")}).json()
    chapter = admin.post(
        f"{TM}/chapters", json={"title": "Lisbon", "start": "2020", "image_id": image["id"]}
    ).json()
    memory = admin.post(f"{TM}/memories", json={"title": "First", "note": "Private", "refs": [
        {"kind": "track", "id": str(track.id)}, {"kind": "chapter", "id": chapter["id"]}]}).json()  # fmt: skip
    exclusion = admin.post(f"{TM}/exclusions", json={"kind": "range", "start": "2018", "end": "2018"}).json()
    friend_id = str(db.scalar(select(User.id).where(User.username == "friend")))
    share = admin.post(f"{TM}/shares", json={"subject_kind": "memory", "subject_id": memory["id"],
                                             "recipients": [{"user_id": friend_id}]})  # fmt: skip
    assert share.status_code == 201, share.text
    era = TimeMachineEra(user_id=owner.id, start_day=date(2016, 1, 1), end_day=date(2016, 6, 30), title="Mine",
                         origin="user", status="accepted")  # fmt: skip
    mix = TimeMachineMix(user_id=owner.id, name="Soundtrack", strategy="most_played")
    db.add_all([era, mix])
    db.flush()
    db.add_all([
        TimeMachineMixSnapshot(mix_id=mix.id, user_id=owner.id, number=1),
        TimeMachineMilestone(user_id=owner.id, kind="first_event", subject_kind="track", subject_key="t:x",
                             occurred_at=west(2025, 1, 3)),
        TimeMachineForgotten(user_id=owner.id, recording_key=f"t:{track.id}", state="dismissed", dismissed_at=utcnow(),
                             evidence={"plays": 3}),
        TimeMachineComparison(user_id=owner.id, cache_key="k", result={}, expires_at=utcnow() + timedelta(days=1)),
        TimeMachineEraAnalysis(user_id=owner.id, algorithm_version=1),
        TimeMachineSubstitution(user_id=owner.id, recording_key="s:abc", track_id=track.id),
        TimeMachineLedger(user_id=owner.id, kind="on_this_day", subject_key="x", period_key="2025-01-03"),
        TimeMachineRun(user_id=owner.id, kind="missing", computed_at=utcnow(), data_version=0),
        TimeMachineMissing(user_id=owner.id, recording_key="s:abc", title="Gone", artist="Alpha", plays=2,
                           reason="not_imported", first_seen_at=utcnow(), computed_at=utcnow()),
    ])  # fmt: skip
    db.commit()
    rebuild_now(db, owner)
    return {"track": track, "image": image, "chapter": chapter, "memory": memory, "exclusion": exclusion,
            "era": era.id, "mix": mix.id}  # fmt: skip


def counts(db: Session, user_id: uuid.UUID) -> dict[str, int]:
    found = {}
    for model in (TimeMachineMemory, TimeMachineChapter, TimeMachineRef, TimeMachineImage, TimeMachineExclusion,
                  TimeMachineShare, TimeMachineEra, TimeMachineEraAnalysis, TimeMachineMix, TimeMachineMixSnapshot,
                  TimeMachineMilestone, TimeMachineForgotten, TimeMachineComparison, TimeMachineSubstitution,
                  TimeMachineLedger, TimeMachineMonth, TimeMachineState, TimeMachineRun, TimeMachineMissing):  # fmt: skip
        found[model.__tablename__] = int(db.scalar(select(func.count()).select_from(model)
                                                   .where(model.user_id == user_id)) or 0)  # fmt: skip
    return found


# --- export ---------------------------------------------------------------------------------------------------------


def test_the_export_has_a_time_machine_section_before_the_history(
    people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    made = personal_data(admin, db, people["owner"])
    raw = admin.get(f"{API}/me/export")
    assert raw.status_code == 200
    text = raw.text
    assert text.index('"time_machine"') < text.index('"listening_history"')
    section = json.loads(text)["time_machine"]
    [memory] = section["memories"]
    assert (memory["title"], memory["note"]) == ("First", "Private")
    assert [r["kind"] for r in memory["refs"]] == ["track", "chapter"]
    assert memory["refs"][0]["saved"]["title"] == "Song A"
    [chapter] = section["life_chapters"]
    assert (chapter["start"], chapter["end"], chapter["image_id"]) == ("2020", None, made["image"]["id"])
    assert [e["title"] for e in section["listening_eras"]] == ["Mine"]
    assert section["exclusions"][0]["label"] == "2018" and section["exclusions"][0]["start"] == "2018-01-01"
    assert section["images"][0]["id"] == made["image"]["id"] and "rel_path" not in section["images"][0]
    [share] = section["shares"]
    assert share["subject_kind"] == "memory" and "snapshot" not in share
    assert [m["name"] for m in section["soundtracks"]] == ["Soundtrack"]
    assert section["approved_substitutions"][0]["track"] == "Song A"
    assert section["dismissed_forgotten_favorites"][0]["recording_key"].startswith("t:")
    assert section["preferences"]["enabled"] is True
    # another person's export has nothing of it
    friend: ApiClient = people["friend"]
    theirs = json.loads(friend.get(f"{API}/me/export").text)["time_machine"]
    assert theirs["memories"] == [] and theirs["shares"] == [] and theirs["images"] == []


# --- deleting all Time Machine data ---------------------------------------------------------------------------------


def test_deleting_time_machine_data_runs_while_it_is_off_and_stays_deleted_after_a_restore(
    people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    friend_user: User = people["friend_user"]
    made = personal_data(admin, db, owner)
    friend: ApiClient = people["friend"]
    friend.post(f"{TM}/memories", json={"title": "Theirs"})
    image_row = db.get(TimeMachineImage, uuid.UUID(made["image"]["id"]))
    assert image_row is not None
    folder = images.file_path(image_row).parent
    assert folder.is_dir()
    before = counts(db, owner.id)
    assert all(before.values()), before
    assert admin.put(f"{TM}/preferences", json={"enabled": False}).status_code == 200
    assert admin.get(f"{TM}/memories").status_code == 409  # off for the person
    dispatched.clear()
    r = admin.delete(f"{TM}/data")
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    assert job["kind"] == "delete_data" and job["status"] == "queued"
    assert admin.delete(f"{TM}/data").json()["job"]["id"] == job["id"]  # one at a time
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    left = counts(db, owner.id)
    # what Sonara counts for everyone stays: Statistics, Rewind and Insights read it, and it's no Time Machine data
    assert left.pop("timemachine_months") == before["timemachine_months"]
    assert left.pop("timemachine_state") == 1
    assert not any(left.values()), left
    assert not folder.exists()
    assert db.get(TimeMachineJob, uuid.UUID(job["id"])).result["deleted"]["memories"] == 1  # type: ignore[union-attr]
    # the history, the preferences and everyone else's data stay
    assert (
        db.scalar(select(func.count()).select_from(ListeningEvent).where(ListeningEvent.user_id == owner.id))
        == 3
    )
    assert preferences.enabled_for(db, owner) is False  # preferences stay
    assert counts(db, friend_user.id)["timemachine_memories"] == 1
    record = db.scalar(select(VaultDeletionRecord).where(VaultDeletionRecord.kind == "timemachine_data"))
    assert record is not None and record.subject["user_id"] == str(owner.id)
    assert db.scalar(select(AuditLog.action).where(AuditLog.action == "timemachine.data.delete")) is not None
    assert friend.get(f"{TM}/shared-with-me").json()["items"] == []

    # a restore brings an older copy back: re-applying the record deletes what existed before the deletion again
    deleted_at = datetime.fromisoformat(record.subject["before"])
    point = deleted_at - timedelta(hours=1)
    old = TimeMachineMemory(
        user_id=owner.id, title="Restored", tags=[], created_at=deleted_at - timedelta(days=3)
    )
    new = TimeMachineMemory(
        user_id=owner.id, title="Written later", tags=[], created_at=deleted_at + timedelta(hours=1)
    )
    old_mix = TimeMachineMix(user_id=owner.id, name="Restored", strategy="most_played",
                             created_at=deleted_at - timedelta(days=3))  # fmt: skip
    db.add_all([old, new, old_mix])
    db.commit()
    result = deletions.reapply(db, since=point)
    db.commit()
    assert result["applied"] == {"timemachine_data": 1}, result
    titles = set(db.scalars(select(TimeMachineMemory.title).where(TimeMachineMemory.user_id == owner.id)))
    assert titles == {"Written later"}
    assert (
        db.scalar(select(func.count()).select_from(TimeMachineMix).where(TimeMachineMix.user_id == owner.id))
        == 0
    )
    assert deletions.reapply(db, since=point)["applied"] == {}  # applying twice changes nothing
    explained = admin.get(f"{API}/vault/privacy").json()  # the privacy page says what backups still hold
    assert explained["timemachine_deletion"].startswith(
        "Your Time Machine data is deleted from Sonara right away"
    )
    assert [d["kind"] for d in explained["deletions"]] == ["timemachine_data"]


# --- deleting listening history -------------------------------------------------------------------------------------


def derived(db: Session, owner: User, track_id: uuid.UUID) -> dict[str, uuid.UUID]:
    proposed = TimeMachineEra(user_id=owner.id, start_day=date(2025, 1, 1), end_day=date(2025, 1, 31), title="Proposed",
                              signals={"plays": 9})  # fmt: skip
    kept = TimeMachineEra(user_id=owner.id, start_day=date(2025, 2, 1), end_day=date(2025, 2, 28), title="Accepted",
                          status="accepted", signals={"plays": 4})  # fmt: skip
    edited = TimeMachineEra(user_id=owner.id, start_day=date(2025, 3, 1), end_day=date(2025, 3, 31), title="Edited",
                            user_edited=True)  # fmt: skip
    db.add_all([
        proposed, kept, edited,
        TimeMachineMilestone(user_id=owner.id, kind="first_event", subject_kind="track", subject_key="t:a",
                             occurred_at=west(2025, 1, 3)),
        TimeMachineMilestone(user_id=owner.id, kind="plays_100", subject_kind="track", subject_key="t:a",
                             occurred_at=west(2025, 6, 1)),
        TimeMachineForgotten(user_id=owner.id, recording_key="t:a", score=0.8, evidence={"plays": 9}),
        TimeMachineForgotten(user_id=owner.id, recording_key=f"t:{track_id}", state="dismissed",
                             dismissed_at=utcnow(), score=0.7, evidence={"plays": 3}, uncertain=True),
        TimeMachineComparison(user_id=owner.id, cache_key="k", result={"a": 1}, expires_at=utcnow() + timedelta(days=1)),
        TimeMachineEraAnalysis(user_id=owner.id, algorithm_version=1, result={"eras": 1}),
        TimeMachineRun(user_id=owner.id, kind="missing", computed_at=utcnow(), data_version=0),
        TimeMachineMissing(user_id=owner.id, recording_key="s:abc", title="Gone", artist="Alpha", plays=2,
                           reason="not_imported", first_seen_at=utcnow(), computed_at=utcnow()),
    ])  # fmt: skip
    db.commit()
    return {"proposed": proposed.id, "kept": kept.id, "edited": edited.id}


def test_deleting_listening_history_takes_what_time_machine_derived_from_it(
    people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    track = make_track(db, "Song A")
    [first, *_] = seed_events(db, owner, [Play(west(2025, 1, d), track) for d in (3, 4)] + [Play(west(2025, 6, 2),
                                                                                                  track)])  # fmt: skip
    eras = derived(db, owner, track.id)
    memory = admin.post(
        f"{TM}/memories", json={"title": "That evening", "refs": [{"kind": "session", "id": str(first)}]}
    )
    assert memory.status_code == 201, memory.text

    # from 1 May on: the later milestone goes; the rest of what's derived goes whatever the date
    assert admin.delete(f"{API}/me/history", params={"since": "2025-05-01T00:00:00Z"}).status_code == 204
    db.expire_all()
    assert list(db.scalars(select(TimeMachineMilestone.kind).where(TimeMachineMilestone.user_id == owner.id))) == [
        "first_event"]  # fmt: skip
    assert (
        db.get(TimeMachineEra, eras["proposed"]) is None
        and db.get(TimeMachineEra, eras["edited"]) is not None
    )
    assert db.get(TimeMachineEra, eras["kept"]).signals == {"plays": 4}  # type: ignore[union-attr]
    assert db.scalar(select(func.count()).select_from(TimeMachineComparison)) == 0
    assert db.scalar(select(func.count()).select_from(TimeMachineEraAnalysis)) == 0
    forgotten = list(db.scalars(select(TimeMachineForgotten).where(TimeMachineForgotten.user_id == owner.id)))
    assert [(f.state, f.evidence, f.score, f.uncertain) for f in forgotten] == [("dismissed", {}, 0, False)]
    # the missing-recordings list and the computation markers go: the next read computes them again
    assert db.scalar(select(func.count()).select_from(TimeMachineMissing)) == 0
    assert (
        db.scalar(select(func.count()).select_from(TimeMachineRun).where(TimeMachineRun.user_id == owner.id))
        == 0
    )

    # everything: the session the memory refers to is gone; the memory and its reference stay, read from the snapshot
    assert admin.delete(f"{API}/me/history").status_code == 204
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(TimeMachineMilestone)) == 0
    assert db.get(TimeMachineEra, eras["kept"]).signals == {}  # type: ignore[union-attr]
    # what stays reads fine without its measurements: the dismissed favorite, the kept era, the export
    dismissed = admin.get(f"{TM}/forgotten-favorites", params={"state": "dismissed"})
    assert dismissed.status_code == 200, dismissed.text
    assert [i["key"] for i in dismissed.json()["items"]] in ([], [f"t:{track.id}"])
    listed = admin.get(f"{TM}/eras")
    assert listed.status_code == 200, listed.text
    assert {e["title"] for e in listed.json()["items"]} >= {"Accepted", "Edited"}
    kept = admin.get(f"{TM}/eras/{eras['kept']}")
    assert kept.status_code == 200, kept.text
    assert admin.get(f"{API}/me/export").status_code == 200
    [ref] = admin.get(f"{TM}/memories/{memory.json()['id']}").json()["refs"]
    assert (ref["status"], ref["status_label"], ref["from_snapshot"]) == (
        "gone",
        "No longer in your history",
        True,
    )
    assert ref["label"] == "Listening session on 3 January 2025" and ref["data"]["plays"] == 3


def test_vault_reapplying_a_history_deletion_takes_the_derived_data_again(
    people: dict[str, Any], db: Session
) -> None:
    owner: User = people["owner"]
    track = make_track(db, "Song A")
    seed_events(db, owner, [Play(west(2025, 1, 3), track)])
    point = utcnow() - timedelta(minutes=1)
    deletions.history_deleted(db, owner, since=None, actor_id=owner.id)
    db.commit()
    # the restore: the events and what was derived from them are back
    db.execute(update(ListeningEvent).values(created_at=point - timedelta(days=1)))
    eras = derived(db, owner, track.id)
    result = deletions.reapply(db, since=point)
    db.commit()
    assert result["applied"] == {"listening_history": 1}, result
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(TimeMachineMilestone)) == 0
    assert db.get(TimeMachineEra, eras["proposed"]) is None
    assert db.get(TimeMachineEra, eras["kept"]).signals == {}  # type: ignore[union-attr]
    assert [f.state for f in db.scalars(select(TimeMachineForgotten))] == ["dismissed"]


def test_deleting_an_account_removes_its_image_folder(
    people: dict[str, Any], db: Session, guarded: list[dict[str, Any]]
) -> None:
    admin: ApiClient = people["admin"]
    friend: ApiClient = people["friend"]
    friend_user: User = people["friend_user"]
    image = friend.post(f"{TM}/images", files={"file": ("a.png", png(), "image/png")}).json()
    row = db.get(TimeMachineImage, uuid.UUID(image["id"]))
    assert row is not None
    folder = images.file_path(row).parent
    assert folder.is_dir() and folder.name == str(friend_user.id)
    gone = admin.delete(f"{API}/users/{friend_user.id}")
    assert gone.status_code == 204, gone.text
    assert not folder.exists()


# --- shares ---------------------------------------------------------------------------------------------------------


def shared_memory(admin: ApiClient, db: Session, owner: User) -> dict[str, Any]:
    clean = make_track(db, "Clean", artist="Alpha", album="Mixed", duration_ms=201_000)
    rude = make_track(db, "Rude", artist="Rough", album="Loud", explicit=True)
    [event] = seed_events(db, owner, [Play(west(2025, 1, 3, 20), clean)])
    chapter = admin.post(f"{TM}/chapters", json={"title": "University", "start": "2015-09"}).json()
    memory = admin.post(f"{TM}/memories", json={
        "title": "Concert", "note": "Private note", "date": "2017-06-12", "tags": ["live"], "refs": [
            {"kind": "track", "id": str(clean.id)}, {"kind": "track", "id": str(rude.id)},
            {"kind": "chapter", "id": chapter["id"]}, {"kind": "session", "id": str(event)},
            {"kind": "range", "start": "2017-06-10", "end": "2017-06-14"}]}).json()  # fmt: skip
    return {"memory": memory, "clean": clean, "rude": rude, "chapter": chapter}


def preview(api: ApiClient, memory_id: str, **redactions: bool) -> dict[str, Any]:
    r = api.post(f"{TM}/shares/preview", json={"subject_kind": "memory", "subject_id": memory_id,
                                               "redactions": redactions})  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


ALL_OFF = dict.fromkeys(shares.REDACTIONS, False)


def test_share_previews_redact_by_default_and_honour_every_switch(
    people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    made = shared_memory(admin, db, people["owner"])
    memory_id = made["memory"]["id"]
    private = preview(admin, memory_id)
    assert private["redactions"] == dict.fromkeys(shares.REDACTIONS, True) and private["title"] == "Concert"
    snap = private["snapshot"]
    assert "note" not in snap and "tags" not in snap and snap["written_by"] == "owner"
    assert snap["date"] == {"precision": "month", "text": "2017-06", "label": "June 2017"}
    track, rude, chapter, session, span = snap["refs"]
    assert (
        track["title"] == "Clean"
        and track["track_id"] == str(made["clean"].id)
        and "duration_ms" not in track
    )
    assert rude["title"] == "Rude"  # the owner may see it; recipients' restrictions apply when they open it
    assert chapter["label"] == shares.CHAPTER_LABEL and chapter["start_day"] == "2015-09"
    assert (session["day"], session["label"], "start" in session) == ("2025-01", "Listening session", False)
    assert "listened_ms" not in session and "sources" not in session
    assert (span["start"], span["end"], span["label"]) == ("2017-06", "2017-06", "June 2017 to June 2017")
    assert private["bytes"] == len(json.dumps(snap, ensure_ascii=False).encode())

    everything = preview(admin, memory_id, **ALL_OFF)["snapshot"]
    assert everything["note"] == "Private note" and everything["tags"] == ["live"]
    assert everything["date"]["text"] == "2017-06-12" and everything["date"]["label"] == "12 June 2017"
    assert everything["refs"][0]["duration_ms"] == 201_000 and everything["refs"][2]["label"] == "University"
    assert everything["refs"][3]["listened_ms"] == 540_000 and everything["refs"][3]["sources"] == ["Spotify"]
    assert everything["refs"][3]["label"] == "Listening session on 3 January 2025"
    assert everything["refs"][4]["start"] == "2017-06-10"

    def only(name: str) -> dict[str, Any]:
        return preview(admin, memory_id, **{**ALL_OFF, name: True})["snapshot"]

    assert only("exact_timestamps")["date"]["text"] == "2017-06" and only("exact_timestamps")["note"]
    assert "note" not in only("notes") and "tags" not in only("notes")
    assert only("chapter_names")["refs"][2]["label"] == shares.CHAPTER_LABEL
    assert "sources" not in only("source_names")["refs"][3]
    timed = only("durations")["refs"]
    assert "duration_ms" not in timed[0] and "listened_ms" not in timed[3]
    assert "device" not in json.dumps(only("device_labels"))
    for snapshot in (private["snapshot"], everything):
        text = json.dumps(snapshot)
        assert "/stream" not in text and "rel_path" not in text
    assert admin.post(f"{TM}/shares/preview", json={"subject_kind": "memory", "subject_id": memory_id,
                                                    "redactions": {"places": False}}).status_code == 422  # fmt: skip
    unbuilt = admin.post(f"{TM}/shares/preview", json={"subject_kind": "rewind"})
    assert unbuilt.status_code in (404, 422)


def test_shares_are_frozen_for_people_and_roles_and_follow_the_recipients_access(
    people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    friend: ApiClient = people["friend"]
    kid: ApiClient = people["kid"]
    owner: User = people["owner"]
    friend_user: User = people["friend_user"]
    made = shared_memory(admin, db, owner)
    memory_id = made["memory"]["id"]
    shown = preview(admin, memory_id, notes=False)
    r = admin.post(f"{TM}/shares", json={"subject_kind": "memory", "subject_id": memory_id,
                                         "redactions": {"notes": False}, "title": " ",
                                         "recipients": [{"user_id": str(friend_user.id)}, {"role": "user"}]})  # fmt: skip
    assert r.status_code == 201, r.text
    direct, by_role = r.json()["items"]
    assert direct["recipient"] == {
        "kind": "user",
        "user_id": str(friend_user.id),
        "role": None,
        "name": "Friend",
    }
    assert by_role["recipient"]["kind"] == "role" and by_role["recipient"]["role"] == "user"
    stored = admin.get(f"{TM}/shares/{direct['id']}").json()
    assert (
        stored["snapshot"] == shown["snapshot"] and stored["title"] == "Concert"
    )  # exactly what the preview showed
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "timemachine.share.create"))
    assert audit is not None and "Concert" not in json.dumps(audit.details)

    # frozen: later changes to the memory don't reach the share
    assert admin.patch(f"{TM}/memories/{memory_id}", json={"note": "Changed"}).status_code == 200
    assert friend.get(f"{TM}/shared-with-me/{direct['id']}").json()["snapshot"]["note"] == "Private note"

    # recipients: the friend directly and through the role, the kid through the role
    assert len(friend.get(f"{TM}/shared-with-me").json()["items"]) == 2
    [kid_item] = kid.get(f"{TM}/shared-with-me").json()["items"]
    assert kid_item["owner"]["name"] == "Admin" or kid_item["owner"]["name"]
    seen_by_kid = kid.get(f"{TM}/shared-with-me/{by_role['id']}").json()
    assert (
        seen_by_kid["hidden"] == 1
        and "Rude" not in json.dumps(seen_by_kid)
        and "Loud" not in json.dumps(seen_by_kid)
    )
    hidden = seen_by_kid["snapshot"]["refs"][1]
    assert hidden == {
        "kind": "track",
        "available": True,
        "hidden": True,
        "label": "A recording you can't access",
    }
    assert kid.get(f"{TM}/shared-with-me/{direct['id']}").status_code == 404  # not theirs
    assert friend.get(f"{TM}/shared-with-me/{by_role['id']}").json()["hidden"] == 0
    # recipients can't reach the owner's routes, and nobody else's memory can be shared
    assert friend.get(f"{TM}/shares/{direct['id']}").status_code == 404
    assert friend.delete(f"{TM}/shares/{direct['id']}").status_code == 404
    assert friend.post(f"{TM}/shares/preview", json={"subject_kind": "memory", "subject_id": memory_id}
                       ).status_code == 404  # fmt: skip
    for bad in ({"user_id": str(owner.id)}, {"user_id": str(uuid.uuid4())}, {"role": "demo"}, {"role": "nobody"},
                {"user_id": str(friend_user.id), "role": "user"}, {}):  # fmt: skip
        resp = admin.post(f"{TM}/shares", json={"subject_kind": "memory", "subject_id": memory_id,
                                                "recipients": [bad]})  # fmt: skip
        assert resp.status_code == 422, bad

    # sharing again with the same person replaces the earlier share
    again = admin.post(f"{TM}/shares", json={"subject_kind": "memory", "subject_id": memory_id,
                                             "recipients": [{"user_id": str(friend_user.id)}]}).json()["items"][0]  # fmt: skip
    assert admin.get(f"{TM}/shares/{direct['id']}").json()["active"] is False
    assert friend.get(f"{TM}/shared-with-me/{direct['id']}").status_code == 404
    assert [s["id"] for s in admin.get(f"{TM}/shares", params={"active": True}).json()["items"]] == [
        again["id"], by_role["id"]]  # fmt: skip

    # revoking ends access at once and drops the stored snapshot
    assert admin.delete(f"{TM}/shares/{by_role['id']}").status_code == 204
    assert kid.get(f"{TM}/shared-with-me/{by_role['id']}").status_code == 404
    assert admin.get(f"{TM}/shares/{by_role['id']}").json()["snapshot"] is None
    assert db.get(TimeMachineShare, uuid.UUID(by_role["id"])).snapshot == {}  # type: ignore[union-attr]

    # sharing turned off: nobody shares or opens a share; owners still list and revoke theirs
    set_settings(db, allow_sharing=False)
    off = admin.post(f"{TM}/shares/preview", json={"subject_kind": "memory", "subject_id": memory_id})
    assert off.status_code == 403 and off.json()["error"]["details"]["reason"] == "sharing_off"
    assert friend.get(f"{TM}/shared-with-me").json()["items"] == []
    assert friend.get(f"{TM}/shared-with-me/{again['id']}").status_code == 404
    listed = admin.get(f"{TM}/shares").json()
    assert len(listed["items"]) == 3 and listed["allow_sharing"] is False
    set_settings(db, allow_sharing=True)
    assert admin.get(f"{TM}/shares").json()["allow_sharing"] is True

    # deleting the memory ends its shares; turning Time Machine off doesn't stop owners revoking
    assert admin.delete(f"{TM}/memories/{memory_id}").status_code == 204
    assert friend.get(f"{TM}/shared-with-me").json()["items"] == []
    assert admin.put(f"{TM}/preferences", json={"enabled": False}).status_code == 200
    assert admin.get(f"{TM}/shares").status_code == 200
    assert admin.delete(f"{TM}/shares/{again['id']}").status_code == 204


def test_migration_0093_round_trip(people: dict[str, Any], db: Session, migrated_db: str) -> None:
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import text

    from sonara.db.migrations import alembic_config, upgrade_to_head
    from sonara.db.session import get_engine

    owner: User = people["owner"]
    deletions.timemachine_data_deleted(db, owner, actor_id=owner.id)
    db.add(TimeMachineExclusion(user_id=owner.id, kind="range", range_start=date(2018, 1, 1),
                                range_end=date(2018, 12, 31), reason="excluded", label="2018"))  # fmt: skip
    db.commit()
    db.close()
    previous = ScriptDirectory.from_config(alembic_config()).get_revision("0091").down_revision
    try:
        with get_engine().begin() as conn:
            cfg = alembic_config()
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, str(previous))
        with get_engine().connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM vault_deletion_records WHERE kind = 'timemachine_data'")
                                ).scalar() == 0  # fmt: skip
            assert conn.execute(text("SELECT count(*) FROM timemachine_exclusions")).scalar() == 1
            assert conn.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_name = "
                                     "'timemachine_exclusions' AND column_name = 'label'")).scalar() == 0  # fmt: skip
    finally:
        upgrade_to_head()
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT label FROM timemachine_exclusions")).scalar() is None
