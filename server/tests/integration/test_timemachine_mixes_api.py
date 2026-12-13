"""Sonara Time Machine (Phase 41) soundtrack and preset routes: generate (201 inline, 202 with the ``mix`` job, 422
per field), list, read, snapshots, regenerate, rename, make dynamic, save as a playlist, delete; another person's
soundtrack is 404; making playlists needs ``playlists.create`` (soundtracks without playlists don't); the overview's
suggested soundtracks.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AuditLog, Playlist, TimeMachineMix, User
from sonara.services.timemachine import history, overview, presets
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    Play,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


@pytest.fixture
def people(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": "UTC"}).status_code == 200
    tracks = [make_track(db, f"Song {n}", artist=f"Artist {n % 3}") for n in range(6)]
    seed_events(db, owner, [Play(datetime(2020, 1 + n, 1 + i, 12, tzinfo=UTC), t)
                            for i, t in enumerate(tracks) for n in range(6 - i)])  # fmt: skip
    rebuild_now(db, owner)
    make_user(db, "other", tz="UTC")
    make_user(db, "kid", role="restricted", tz="UTC")
    fresh = TestClient(client.app, base_url="http://testserver")
    return {"admin": admin, "owner": owner, "tracks": tracks, "other": login(fresh, "other", PASSWORD),
            "kid": login(TestClient(client.app, base_url="http://testserver"), "kid", PASSWORD)}  # fmt: skip


def test_soundtrack_routes(
    people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    made = admin.post(f"{TM}/mixes/generate", json={"strategy": "most_played", "periods": ["year:2020"],
                                                    "max_tracks": 4, "seed": 7})  # fmt: skip
    assert made.status_code == 201, made.text
    body = made.json()
    mix_id = body["mix"]["id"]
    assert body["mix"]["seed"] == "7" and body["mix"]["origin"] == "user" and body["mix"]["snapshots"] == 1
    assert [i["track"]["title"] for i in body["snapshot"]["items"]] == [
        "Song 0",
        "Song 1",
        "Song 2",
        "Song 3",
    ]
    assert body["snapshot"]["number"] == 1 and body["snapshot"]["counts"]["entries"] == 4
    bad = admin.post(f"{TM}/mixes/generate", json={"strategy": "loudest", "periods": ["year:2020"]})
    assert bad.status_code == 422 and "strategy" in bad.json()["error"]["details"]["fields"]
    # large work: the mix job
    job = admin.post(
        f"{TM}/mixes/generate",
        json={"strategy": "chronological", "periods": ["year:2020"], "include_repeats": False},
    )
    assert job.status_code == 202, job.text
    assert job.json()["job"]["kind"] == "mix"
    assert run_jobs_inline(dispatched) == ["completed"]
    # list, read, snapshots
    listed = admin.get(f"{TM}/mixes", params={"origin": "user"}).json()
    assert len(listed["items"]) == 2 and listed["items"][1]["id"] == mix_id
    assert admin.get(f"{TM}/mixes", params={"dynamic": True}).json()["items"] == []
    one = admin.get(f"{TM}/mixes/{mix_id}", params={"limit": 2, "offset": 1}).json()
    assert [i["track"]["title"] for i in one["snapshot"]["items"]] == ["Song 1", "Song 2"]
    assert one["snapshot"]["total"] == 4
    again = admin.post(f"{TM}/mixes/{mix_id}/regenerate", json={"seed": 8})
    assert again.status_code == 201 and again.json()["snapshot"]["number"] == 2
    assert [s["number"] for s in admin.get(f"{TM}/mixes/{mix_id}/snapshots").json()["items"]] == [2, 1]
    assert admin.get(f"{TM}/mixes/{mix_id}/snapshots/1").json()["seed"] == "7"
    assert admin.get(f"{TM}/mixes/{mix_id}/snapshots/9").status_code == 404
    # rename, save, make dynamic
    renamed = admin.patch(f"{TM}/mixes/{mix_id}", json={"name": "  Best of 2020  "})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Best of 2020"
    assert admin.patch(f"{TM}/mixes/{mix_id}", json={"name": None}).status_code == 422
    assert admin.patch(f"{TM}/mixes/{mix_id}", json={"refresh": "hourly"}).status_code == 422
    saved = admin.post(f"{TM}/mixes/{mix_id}/save", json={"snapshot": 1, "name": "Kept"})
    assert saved.status_code == 201, saved.text
    assert db.get(Playlist, uuid.UUID(saved.json()["playlist_id"])).name == "Kept"  # type: ignore[union-attr]
    dynamic = admin.patch(f"{TM}/mixes/{mix_id}", json={"dynamic": True, "refresh": "daily"})
    assert dynamic.status_code == 200, dynamic.text
    assert dynamic.json()["dynamic"] is True and dynamic.json()["refresh"] == "daily"
    assert dynamic.json()["playlist_id"] and dynamic.json()["playlist_id"] != saved.json()["playlist_id"]
    # another person: 404 everywhere
    for method, url in (("get", f"{TM}/mixes/{mix_id}"), ("get", f"{TM}/mixes/{mix_id}/snapshots"),
                        ("get", f"{TM}/mixes/{mix_id}/snapshots/1"), ("post", f"{TM}/mixes/{mix_id}/regenerate"),
                        ("post", f"{TM}/mixes/{mix_id}/save"), ("delete", f"{TM}/mixes/{mix_id}")):  # fmt: skip
        assert getattr(other, method)(url).status_code == 404, url
    assert other.patch(f"{TM}/mixes/{mix_id}", json={"name": "Mine"}).status_code == 404
    assert other.get(f"{TM}/mixes").json()["items"] == []
    # delete: the playlists made from it stay
    assert admin.delete(f"{TM}/mixes/{mix_id}").status_code == 204
    assert admin.get(f"{TM}/mixes/{mix_id}").status_code == 404
    assert db.get(Playlist, uuid.UUID(saved.json()["playlist_id"])) is not None
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "timemachine.mix.delete")) is not None


def test_playlists_need_playlists_create(people: dict[str, Any], db: Session) -> None:
    kid: ApiClient = people["kid"]
    made = kid.post(f"{TM}/mixes/generate", json={"strategy": "most_played", "periods": ["year:2020"]})
    assert made.status_code == 201, made.text  # a soundtrack (empty: no history) is fine
    mix_id = made.json()["mix"]["id"]
    assert kid.post(f"{TM}/mixes/{mix_id}/save").status_code == 403
    assert kid.patch(f"{TM}/mixes/{mix_id}", json={"dynamic": True}).status_code == 403
    assert kid.post(f"{TM}/on-this-day/save", json={"save_playlist": True}).status_code == 403
    assert kid.post(f"{TM}/presets/forgotten_favorites").status_code == 403
    plain = kid.post(f"{TM}/presets/forgotten_favorites", json={"playlist": False})
    assert plain.status_code == 201, plain.text
    assert plain.json()["mix"]["dynamic"] is False and plain.json()["mix"]["playlist_id"] is None


def test_preset_routes(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    listed = admin.get(f"{TM}/presets")
    assert listed.status_code == 200, listed.text
    assert [p["key"] for p in listed.json()["items"]] == [p.key for p in presets.PRESETS]
    made = admin.post(f"{TM}/presets/first_discoveries")
    assert made.status_code == 201, made.text
    assert made.json()["mix"]["preset"] == "first_discoveries" and made.json()["mix"]["dynamic"] is True
    again = admin.post(f"{TM}/presets/first_discoveries")
    assert again.status_code == 200 and again.json()["mix"]["id"] == made.json()["mix"]["id"]
    assert admin.post(f"{TM}/presets/nope").status_code == 404
    assert admin.post(f"{TM}/presets/random_era").status_code == 409  # no accepted era yet
    owner: User = people["owner"]
    assert len(list(db.scalars(select(TimeMachineMix).where(TimeMachineMix.user_id == owner.id,
                                                            TimeMachineMix.preset == "first_discoveries")))) == 1  # fmt: skip


def test_suggested_soundtracks_need_enough_history(people: dict[str, Any], db: Session) -> None:
    owner: User = people["owner"]
    sc = history.scope(db, owner, ensure=False)
    found = overview.build(db, owner, sc, only={"suggested_soundtracks"})["blocks"]
    suggestions = found[0]["data"]["items"] if found else []
    assert all(s["config"]["periods"] for s in suggestions) and len(suggestions) <= 4
    # someone with a year of daily listening a year ago gets "A year ago"
    other = db.scalar(select(User).where(User.username == "other"))
    assert other is not None
    track = make_track(db, "Daily")
    today = datetime.now(UTC).date()
    seed_events(db, other, [Play(datetime.combine(today - timedelta(days=d), datetime.min.time(), tzinfo=UTC)
                                 + timedelta(hours=12), track) for d in range(1, 800)])  # fmt: skip
    rebuild_now(db, other)
    block = overview.build(db, other, history.scope(db, other, ensure=False), only={"suggested_soundtracks"})
    labels = [s["name"] for s in block["blocks"][0]["data"]["items"]]
    assert "A year ago" in labels
    assert overview.build(db, people["owner"], sc, only={"nothing"})["blocks"] == []
