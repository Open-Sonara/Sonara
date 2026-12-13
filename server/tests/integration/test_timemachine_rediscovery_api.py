"""Sonara Time Machine (Phase 41) rediscovery routes: forgotten favorites (list, surfacing, dismiss, restore,
exclude, recompute), milestones, first known listens, missing recordings (ignore, wishlist), artists and journeys,
timeline markers; one's own data only (another person's keys answer 404), API keys read-only and never surfacing,
and the switches (409 while Time Machine is off).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Composition, RecordingRelationship, TimeMachineForgotten, TrackArtist, User
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    Play,
    make_track,
    make_user,
    run_jobs_inline,
    seed_events,
    set_settings,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


def at(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=UTC)


@pytest.fixture
def people(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    old = make_track(db, "Old Favorite", artist="Alpha", album="Then")
    gone = make_track(db, "Gone", artist="Alpha")
    now_song = make_track(db, "Now", artist="Beta")
    recent = utcnow() - timedelta(days=3)
    seed_events(db, owner, [Play(at(2017, 1 + i % 12, 1 + i % 28) + timedelta(minutes=i), old) for i in range(80)]
                + [Play(at(2018, 2, 1), gone)] + [Play(recent + timedelta(minutes=i), now_song) for i in range(25)])  # fmt: skip
    gone.available = False
    db.commit()
    make_user(db, "other")
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other, "old": old, "gone": gone, "client": client}


def test_forgotten_favorites_routes(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    old = people["old"]
    key = f"t:{old.id}"
    page = admin.get(f"{TM}/forgotten-favorites")
    assert page.status_code == 200, page.text
    body = page.json()
    assert [i["key"] for i in body["items"]] == [key] and body["total"] == 1 and not body["pending"]
    item = body["items"][0]
    assert item["track"]["id"] == str(old.id) and item["evidence"]["plays"] == 80
    assert item["forgotten"]["state"] == "candidate" and body["computed_at"]
    # shown: surfaced from now on
    assert admin.get(f"{TM}/forgotten-favorites").json()["items"][0]["forgotten"]["state"] == "surfaced"
    assert admin.get(f"{TM}/forgotten-favorites", params={"period": "year:2017"}).json()["total"] == 1
    assert admin.get(f"{TM}/forgotten-favorites", params={"period": "year:2020"}).json()["total"] == 0
    assert admin.get(f"{TM}/forgotten-favorites", params={"uncertain": True}).json()["total"] == 0
    assert admin.get(f"{TM}/forgotten-favorites", params={"state": "nonsense"}).status_code == 422
    # another person can't touch it
    assert other.post(f"{TM}/forgotten-favorites/{key}/dismiss").status_code == 404
    assert admin.post(f"{TM}/forgotten-favorites/not-a-key/dismiss").status_code == 404
    dismissed = admin.post(f"{TM}/forgotten-favorites/{key}/dismiss")
    assert dismissed.status_code == 200 and dismissed.json()["state"] == "dismissed"
    assert admin.get(f"{TM}/forgotten-favorites").json()["total"] == 0
    assert admin.get(f"{TM}/forgotten-favorites", params={"state": "dismissed"}).json()["total"] == 1
    assert admin.post(f"{TM}/forgotten-favorites/{key}/restore").json()["state"] == "surfaced"
    job = admin.post(f"{TM}/forgotten-favorites/recompute")
    assert job.status_code == 202 and job.json()["job"]["kind"] == "forgotten"
    excluded = admin.post(f"{TM}/forgotten-favorites/{key}/exclude")
    assert excluded.status_code == 200 and excluded.json()["excluded"] is True
    assert admin.get(f"{TM}/forgotten-favorites").json()["total"] == 0


def test_api_keys_read_without_surfacing_and_never_write(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    client: TestClient = people["client"]
    token = admin.post(f"{API}/me/api-keys", json={"name": "tm", "scopes": ["statistics:read"]}).json()[
        "token"
    ]
    fresh = TestClient(client.app, base_url="http://testserver")
    headers = {"Authorization": f"Bearer {token}"}
    listed = fresh.get(f"{TM}/forgotten-favorites", headers=headers)
    assert listed.status_code == 200 and listed.json()["total"] == 1
    row = db.scalar(select(TimeMachineForgotten).where(TimeMachineForgotten.user_id == people["owner"].id))
    assert row is not None and row.state == "candidate"  # a key's read isn't a person looking
    key = f"t:{people['old'].id}"
    assert fresh.post(f"{TM}/forgotten-favorites/{key}/dismiss", headers=headers).status_code == 403
    assert fresh.post(f"{TM}/missing-recordings/{key}/ignore", headers=headers).status_code == 403
    gone = fresh.get(f"{TM}/missing-recordings", headers=headers).json()["items"][0]
    assert {a["action"] for a in gone["actions"]} <= {"search", "storage", "resolve_identity"}


def test_milestones_first_listens_and_timeline_markers(people: dict[str, Any]) -> None:
    admin: ApiClient = people["admin"]
    listed = admin.get(f"{TM}/milestones")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    kinds = [m["kind"] for m in body["items"]]
    assert kinds[0] == "first_event" and "plays_100" in kinds and "top_day" in kinds
    first = body["items"][0]
    assert first["first_known"] and first["title"] == "First known listen" and first["item"]["key"]
    assert admin.get(f"{TM}/milestones", params={"kind": "plays_100"}).json()["total"] == 1
    assert admin.get(f"{TM}/milestones", params={"kind": "plays_7"}).status_code == 422
    assert (
        admin.get(f"{TM}/milestones", params={"period": "year:2017"}).json()["items"][0]["day"]
        == "2017-01-01"
    )
    firsts = admin.get(f"{TM}/first-listens", params={"period": "year:2018", "kind": "tracks"}).json()
    assert [i["key"] for i in firsts["items"]] == [f"t:{people['gone'].id}"] and firsts["first_known"]
    assert (
        admin.get(f"{TM}/first-listens", params={"period": "year:2017", "kind": "artists"}).json()["items"][
            0
        ]["name"]
        == "Alpha"
    )
    assert admin.get(f"{TM}/first-listens").status_code == 422  # a period is required
    timeline = admin.get(
        f"{TM}/timeline", params={"zoom": "year", "start": "2017-01-01", "markers": "milestones"}
    )
    markers = timeline.json()["markers"]
    assert markers and {m["kind"] for m in markers} == {"milestone"}
    assert any(m["label"] == "First known listen" for m in markers)


def test_missing_recordings_routes(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    key = f"t:{people['gone'].id}"
    listed = admin.get(f"{TM}/missing-recordings")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert [i["key"] for i in body["items"]] == [key] and body["reasons"] == {"file_missing": 1}
    assert body["items"][0]["reference"]["reason_label"] == "The file is missing"
    assert admin.get(f"{TM}/missing-recordings", params={"reason": "deleted"}).json()["total"] == 0
    assert admin.get(f"{TM}/missing-recordings", params={"period": "year:2017"}).json()["total"] == 0
    assert admin.get(f"{TM}/missing-recordings", params={"reason": "nope"}).status_code == 422
    assert other.post(f"{TM}/missing-recordings/{key}/wishlist").status_code == 404  # never played it
    wished = admin.post(f"{TM}/missing-recordings/{key}/wishlist")
    assert wished.status_code == 201 and wished.json()["wishlist"]["origin"] == "timemachine"
    assert wished.json()["wishlist"]["status"] in ("interested", "added")
    assert admin.post(f"{TM}/missing-recordings/{key}/ignore").json()["ignored"] is True
    assert admin.get(f"{TM}/missing-recordings").json()["total"] == 0
    # written through the exclusions API: listed there with its label, and its plays still count
    [ignored] = admin.get(f"{TM}/exclusions", params={"reason": "missing_ignored"}).json()["items"]
    assert (ignored["kind"], ignored["key"], ignored["label"]) == ("recording", key, "Gone — Alpha")
    assert admin.get(f"{TM}/exclusions", params={"reason": "excluded"}).json()["items"] == []


def test_approving_an_alternative_from_the_missing_list(people: dict[str, Any], db: Session) -> None:
    """The ``approve_alternative`` action posts its body to the substitutions route as it is, and the version it
    names is one the substitutions accept."""
    admin: ApiClient = people["admin"]
    owner = people["owner"]
    cover = make_track(db, "Song (Live)", artist="Gamma")
    original = make_track(db, "Song", artist="Gamma")
    work = Composition(title="Song", title_normalized="song")
    db.add(work)
    db.flush()
    for track in (cover, original):
        db.add(RecordingRelationship(track_id=track.id, kind="recording_of", composition_id=work.id,
                                     status="confirmed"))  # fmt: skip
    seed_events(db, owner, [Play(at(2019, 5, 1), cover)])
    cover.available = False
    db.commit()
    key = f"t:{cover.id}"
    [item] = [i for i in admin.get(f"{TM}/missing-recordings").json()["items"] if i["key"] == key]
    assert item["missing"]["reason"] == "version_missing"
    [action] = [a for a in item["actions"] if a["action"] == "approve_alternative"]
    assert action["method"] == "POST" and action["body"] == {
        "recording_key": key,
        "track_id": str(original.id),
    }
    made = admin.post(API + action["path"], json=action["body"])
    assert made.status_code == 201, made.text
    assert made.json()["track_id"] == str(original.id) and made.json()["approved_at"].endswith("Z")
    listed = admin.get(f"{TM}/substitutions").json()["items"]
    assert [(s["recording_key"], s["track"]["id"]) for s in listed] == [(key, str(original.id))]


def test_a_collection_requirement_from_the_missing_list(people: dict[str, Any], db: Session) -> None:
    """The ``collection_requirement`` action's body goes to the collections route as it is, with a collection of
    your choice: the recording becomes a requirement, named by its track."""
    admin: ApiClient = people["admin"]
    gone = people["gone"]
    [item] = [i for i in admin.get(f"{TM}/missing-recordings").json()["items"] if i["key"] == f"t:{gone.id}"]
    assert item["missing"]["reason"] == "file_missing"
    [action] = [a for a in item["actions"] if a["action"] == "collection_requirement"]
    assert action["needs"] == ["collection_id"] and action["body"] == {"items": [{"track_id": str(gone.id)}]}
    shelf = admin.post(f"{API}/collections", json={"kind": "recording_set", "name": "Shelf"})
    assert shelf.status_code == 201, shelf.text
    made = admin.post(
        API + action["path"].replace("{collection_id}", shelf.json()["id"]), json=action["body"]
    )
    assert made.status_code == 201, made.text
    assert made.json()["added"] == 1


def test_artists_and_journeys(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    listed = admin.get(f"{TM}/artists").json()
    assert [a["name"] for a in listed["items"]] == ["Alpha", "Beta"]
    alpha = listed["items"][0]["id"]
    journey = admin.get(f"{TM}/artists/{alpha}/journey")
    assert journey.status_code == 200, journey.text
    data = journey.json()
    assert data["artist"]["name"] == "Alpha" and data["plays"] == 81
    assert data["first_known_listen"]["day"] == "2017-01-01" and data["peak_quarter"]["label"].startswith(
        "2017"
    )
    assert data["releases_after_last_listen"] == [] and data["labels"]["discovery_chronology"]
    assert admin.get(f"{TM}/artists/{people['owner'].id}/journey").status_code == 404
    # the artist page's cheap check: played or not, 404 like the journey
    has = admin.get(f"{TM}/artists/{alpha}/has-history")
    assert has.status_code == 200, has.text
    assert has.json() == {"artist_id": alpha, "has_history": True}
    assert people["other"].get(f"{TM}/artists/{alpha}/has-history").json()["has_history"] is False
    assert admin.get(f"{TM}/artists/{people['owner'].id}/has-history").status_code == 404
    beta = db.scalar(select(TrackArtist.artist_id).where(TrackArtist.track_id == people["gone"].id))
    assert beta is not None
    assert admin.get(f"{TM}/artists", params={"period": "year:2018"}).json()["items"][0]["name"] == "Alpha"


def test_rediscovery_routes_answer_409_while_time_machine_is_off(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    set_settings(db, enabled=False)
    for path in ("forgotten-favorites", "milestones", "missing-recordings", "artists"):
        assert admin.get(f"{TM}/{path}").status_code == 409, path


def test_large_histories_use_the_jobs(
    people: dict[str, Any], monkeypatch: pytest.MonkeyPatch, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    from sonara.services.timemachine import rediscovery

    admin: ApiClient = people["admin"]
    monkeypatch.setattr(rediscovery, "INLINE_MAX_EVENTS", 10)
    for path in ("forgotten-favorites", "milestones", "missing-recordings"):
        body = admin.get(f"{TM}/{path}").json()
        assert body["pending"] is True and body["job_id"] and body["total"] == 0, path
    statuses = run_jobs_inline(dispatched)
    assert statuses.count("completed") >= 3
    assert admin.get(f"{TM}/forgotten-favorites").json()["total"] == 1
    assert admin.get(f"{TM}/milestones").json()["pending"] is False
    assert admin.get(f"{TM}/missing-recordings").json()["total"] == 1
    jobs = {j["kind"]: j for j in admin.get(f"{TM}/jobs").json()["items"]}
    assert jobs["forgotten"]["result"]["candidates"] == 1 and jobs["missing"]["result"]["missing"] == 1
