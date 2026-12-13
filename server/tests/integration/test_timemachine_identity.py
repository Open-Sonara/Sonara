"""Sonara Time Machine (Phase 41) identity and substitution: what plays for a recording of a historical list in each
mode (exact, equivalent, related_approved), approvals limited to a recording's versions (any library recording for
ones that were never in the library), approved versions used only when the recording can't play, restrictions never
replaced, a nightcore recording never collapsed to its original whatever the version preferences say, and the
substitution routes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    Composition,
    RecordingRelationship,
    RecordingVersionAssignment,
    TimeMachineMixSnapshot,
    Track,
    User,
    UserVersionPreferences,
)
from sonara.services.timemachine import identity, mixes
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    Play,
    make_external,
    make_track,
    make_user,
    rebuild_now,
    seed_events,
    set_prefs,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


def versions(db: Session) -> dict[str, Track]:
    """ "Mirage" (the original), its live version (another recording of the composition), a nightcore edit made from
    the original, and an unrelated song."""
    original = make_track(db, "Mirage", artist="Desert Lights")
    live = make_track(db, "Mirage (Live)", artist="Desert Lights")
    nightcore = make_track(db, "Mirage (Nightcore)", artist="Desert Lights")
    other = make_track(db, "Unrelated", artist="Somebody")
    song = Composition(title="Mirage", title_normalized="mirage", original_track_id=original.id)
    db.add(song)
    db.flush()
    for t in (original, live):
        db.add(
            RecordingRelationship(
                track_id=t.id, kind="recording_of", composition_id=song.id, status="confirmed"
            )
        )
    db.add(RecordingRelationship(track_id=nightcore.id, kind="derived_from", related_track_id=original.id,
                                 status="confirmed"))  # fmt: skip
    db.add(RecordingVersionAssignment(track_id=nightcore.id, version_slug="nightcore", status="confirmed"))
    db.commit()
    return {"original": original, "live": live, "nightcore": nightcore, "other": other}


def gone(db: Session, track: Track) -> None:
    db.execute(update(Track).where(Track.id == track.id).values(available=False))
    db.commit()


def test_modes_reasons_and_approved_versions_only_when_the_recording_cannot_play(db: Session) -> None:
    user = make_user(db, "ana")
    t = versions(db)
    key = f"t:{t['original'].id}"
    exact = identity.resolve(db, user, [key], mode="exact")[key]
    assert exact is not None and (exact.mode, exact.track_id, exact.reason) == ("exact", t["original"].id,
                                                                                identity.REASONS["exact"])  # fmt: skip
    same = identity.resolve(db, user, [key])[key]  # the default mode: equivalent
    assert same is not None and (same.mode, same.track_id) == ("equivalent", t["original"].id)
    # the versions a person may approve: the live recording (composition), the nightcore edit (made from it)
    assert identity.related_track_ids(db, t["original"]) == {t["live"].id: "version",
                                                             t["nightcore"].id: "derivative"}  # fmt: skip
    assert {c["track"]["id"] for c in identity.candidates(db, user, key)} == {str(t["live"].id),
                                                                              str(t["nightcore"].id)}  # fmt: skip
    with pytest.raises(ValidationFailed):
        identity.approve(db, user, key, t["other"].id)  # not a version
    with pytest.raises(ValidationFailed):
        identity.approve(db, user, key, t["original"].id)  # the recording itself
    with pytest.raises(NotFound):
        identity.approve(db, user, key, uuid.uuid4())
    with pytest.raises(ValidationFailed):
        identity.approve(db, user, "not-a-key", t["live"].id)
    row = identity.approve(db, user, key, t["live"].id)
    db.commit()
    assert row.track_id == t["live"].id
    # approved, but the recording plays: it stays itself
    assert identity.resolve(db, user, [key], mode="related_approved")[key].track_id == t["original"].id  # type: ignore[union-attr]
    gone(db, t["original"])
    assert identity.resolve(db, user, [key], mode="exact")[key] is None
    assert identity.resolve(db, user, [key], mode="equivalent")[key] is None
    sub = identity.resolve(db, user, [key], mode="related_approved")[key]
    assert sub is not None and (sub.mode, sub.track_id) == ("related_approved", t["live"].id)
    assert sub.reason == f"{identity.REASONS['related_approved']}: Mirage (Live)"
    # approving again replaces the approval; withdrawing it ends it
    identity.approve(db, user, key, t["nightcore"].id)
    db.commit()
    assert identity.resolve(db, user, [key], mode="related_approved")[key].track_id == t["nightcore"].id  # type: ignore[union-attr]
    identity.remove(db, user, key)
    db.commit()
    assert identity.resolve(db, user, [key], mode="related_approved")[key] is None
    with pytest.raises(NotFound):
        identity.remove(db, user, key)
    with pytest.raises(ValidationFailed):
        identity.resolve(db, user, [key], mode="collapse")


def test_recordings_never_in_the_library_may_use_any_library_recording(db: Session) -> None:
    user = make_user(db, "ben")
    t = versions(db)
    ext = make_external(db, "Mirage", ["Desert Lights"])
    key = f"x:{ext.id}"
    assert identity.candidates(db, user, key) == []
    identity.approve(db, user, key, t["other"].id)
    db.commit()
    assert identity.resolve(db, user, [key], mode="equivalent")[key] is None
    sub = identity.resolve(db, user, [key], mode="related_approved")[key]
    assert sub is not None and sub.track_id == t["other"].id
    # a deleted track may be replaced by any library recording too
    lost = make_track(db, "Lost")
    lost.deleted_at = utcnow()
    db.commit()
    identity.approve(db, user, f"t:{lost.id}", t["other"].id)
    assert identity.resolve(db, user, [f"t:{lost.id}"], mode="related_approved")[f"t:{lost.id}"] is not None
    # an approved substitute that can't play doesn't play either
    gone(db, t["other"])
    assert identity.resolve(db, user, [key], mode="related_approved")[key] is None


def test_restrictions_are_never_replaced_and_hidden_substitutes_are_refused(db: Session) -> None:
    user = make_user(db, "cal", hide_explicit=True)
    rude = make_track(db, "Rude", explicit=True)
    clean = make_track(db, "Clean")
    song = Composition(title="Rude", title_normalized="rude")
    db.add(song)
    db.flush()
    for track in (rude, clean):
        db.add(RecordingRelationship(track_id=track.id, kind="recording_of", composition_id=song.id,
                                     status="confirmed"))  # fmt: skip
    db.commit()
    # the person can't see the explicit recording: it is never replaced, even by an approved version
    admin = make_user(db, "boss")
    assert identity.resolve(db, admin, [f"t:{rude.id}"])[f"t:{rude.id}"] is not None
    identity.approve(db, user, f"t:{rude.id}", clean.id)
    db.commit()
    assert identity.resolve(db, user, [f"t:{rude.id}"], mode="related_approved")[f"t:{rude.id}"] is None
    # nor can a hidden recording be approved as a substitute
    with pytest.raises(NotFound):
        identity.approve(db, user, f"t:{clean.id}", rude.id)
    assert identity.approved(db, user)[0]["track"]["id"] == str(clean.id)


def test_a_nightcore_play_stays_nightcore_whatever_the_version_preferences(db: Session) -> None:
    user = make_user(db, "dee", tz="UTC")
    t = versions(db)
    db.add(UserVersionPreferences(user_id=user.id, mode="prefer_original", excluded_types=["nightcore"]))
    db.commit()
    seed_events(db, user, [Play(datetime(2020, 5, d, 12, tzinfo=UTC), t["nightcore"]) for d in range(1, 6)])
    rebuild_now(db, user)
    key = f"t:{t['nightcore'].id}"
    for mode in ("exact", "equivalent", "related_approved"):
        found = identity.resolve(db, user, [key], mode=mode)[key]
        assert found is not None and found.track_id == t["nightcore"].id
    snap = mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"]}, inline=True)
    assert isinstance(snap, TimeMachineMixSnapshot)
    detail = mixes.snapshot_detail(db, user, snap)
    assert [i["track"]["id"] for i in detail["items"]] == [str(t["nightcore"].id)]
    assert detail["items"][0]["substitution"]["mode"] == "equivalent"


@pytest.fixture
def people(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    make_user(db, "other")
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other}


def test_substitution_routes(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    t = versions(db)
    key = f"t:{t['original'].id}"
    seed_events(db, owner, [Play(datetime(2020, 5, 1, 12, tzinfo=UTC), t["original"])])
    rebuild_now(db, owner)
    found = admin.get(f"{TM}/substitutions/candidates", params={"recording_key": key})
    assert found.status_code == 200, found.text
    assert {c["relation"] for c in found.json()["items"]} == {"version", "derivative"}
    made = admin.post(f"{TM}/substitutions", json={"recording_key": key, "track_id": str(t["live"].id)})
    assert made.status_code == 201, made.text
    assert made.json()["in_effect"] is False  # the recording still plays, and the mode is equivalent
    set_prefs(db, owner, substitution={"mode": "related_approved", "unavailable": "reference"})
    gone(db, t["original"])
    again = admin.post(f"{TM}/substitutions", json={"recording_key": key, "track_id": str(t["live"].id)})
    assert again.status_code == 201 and again.json()["in_effect"] is True
    listed = admin.get(f"{TM}/substitutions").json()
    assert listed["mode"] == "related_approved" and len(listed["items"]) == 1
    assert listed["items"][0]["original"] == {"title": "Mirage", "artist": "Desert Lights"}
    assert listed["items"][0]["track"]["id"] == str(t["live"].id)
    assert admin.post(f"{TM}/substitutions", json={"recording_key": key,
                                                   "track_id": str(t["other"].id)}).status_code == 422  # fmt: skip
    # another person sees none of it and can't withdraw it
    assert people["other"].get(f"{TM}/substitutions").json()["items"] == []
    assert people["other"].delete(f"{TM}/substitutions", params={"recording_key": key}).status_code == 404
    assert admin.delete(f"{TM}/substitutions", params={"recording_key": key}).status_code == 204
    assert admin.delete(f"{TM}/substitutions", params={"recording_key": key}).status_code == 404
    actions = list(
        db.scalars(select(AuditLog.action).where(AuditLog.action.like("timemachine.substitution.%")))
    )
    assert sorted(actions) == ["timemachine.substitution.approve", "timemachine.substitution.approve",
                               "timemachine.substitution.remove"]  # fmt: skip
