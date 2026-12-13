"""Sonara Time Machine (Phase 41, BV) historical library: the narrow list of recovery points (no destinations, sizes
or paths), a point opened only when the person asks (the ``reindex`` job: never implicitly), its contents as Time
Machine items (still-existing tracks playable, gone ones as references with the catalog's names, restrictions
applied, own playlists only), a playlist made from a point, the approximation around a date from when files were
added, and the Explorer fix (playlist entries written as arrays get ``in_point``; entries the viewer may not see are
hidden)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import PlaylistEntry, Track, TrackArtist, User, VaultJob
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.test_vault_restore_explorer import catalog_point
from tests.timemachine_helpers import PASSWORD, WEST, make_track, make_user
from tests.vault_helpers import builtin_destination, run_jobs_inline

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


@pytest.fixture(autouse=True)
def other_builders(monkeypatch: pytest.MonkeyPatch) -> None:
    """Vault's transfer budgets out of the way (no limits in these tests) and no deletion records."""
    from sonara.services.vault import budgets, deletions

    monkeypatch.setattr(deletions, "hidden_subjects", lambda db: {})
    monkeypatch.setattr(budgets, "check_object", lambda db, **kw: None)
    monkeypatch.setattr(budgets, "record_transfer", lambda db, **kw: None)


def _as(client: TestClient, name: str) -> ApiClient:
    return login(TestClient(client.app, base_url="http://testserver"), name, PASSWORD)


def _titles(items: list[dict[str, Any]]) -> list[str]:
    return [(i["track"] or {}).get("title") or (i["reference"] or {}).get("title") for i in items]


@pytest.fixture
def world(client: TestClient, db: Session, vault_dir: Any) -> dict[str, Any]:
    admin = complete_setup(client)
    ana_user = make_user(db, "ana", tz=WEST, hide_explicit=True)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    a = make_track(db, "Aurora", artist="North", album="Lights")
    b = make_track(db, "Blaze", artist="North", album=a.album, explicit=True)
    album = str(a.album_id)
    artist = str(db.scalar(select(TrackArtist.artist_id).where(TrackArtist.track_id == a.id)))
    gone = str(uuid.uuid4())
    elsewhere = str(uuid.uuid4())
    mine, theirs = str(uuid.uuid4()), str(uuid.uuid4())
    records: list[dict[str, Any]] = [
        {"k": "artist", "id": artist, "name": "North"},
        {"k": "artist", "id": "old-band", "name": "Old Band"},
        {"k": "album", "id": album, "title": "Lights", "artist_id": artist},
        {"k": "track", "id": str(a.id), "title": "Aurora", "album_id": album, "artist_ids": [artist], "disc": 1,
         "number": 1, "explicit": False},
        {"k": "track", "id": str(b.id), "title": "Blaze", "album_id": album, "artist_ids": [artist], "disc": 1,
         "number": 2, "explicit": True},
        {"k": "track", "id": gone, "title": "Gone Song", "album_id": album, "artist_ids": ["old-band"], "disc": 1,
         "number": 3, "explicit": False},
        {"k": "playlist", "id": mine, "owner_id": str(ana_user.id), "name": "Ana's mix", "kind": "custom",
         "entries": [[str(a.id), "Aurora", "North"], [gone, "Gone Song", "Old Band"], [str(b.id), "Blaze", "North"],
                     [elsewhere, "Not in the point", "Someone"], [None, "A slot", "Nobody"], [str(a.id), "Aurora",
                                                                                             "North"]]},
        {"k": "playlist", "id": theirs, "owner_id": str(owner.id), "name": "Admin's", "kind": "custom",
         "entries": [[str(a.id), "Aurora", "North"]]},
    ]  # fmt: skip
    point = catalog_point(db, builtin_destination(db), records)
    return {"admin": admin, "ana": _as(client, "ana"), "point": point, "a": a, "b": b, "gone": gone,
            "elsewhere": elsewhere, "mine": mine, "theirs": theirs, "album": album, "client": client}  # fmt: skip


def test_points_open_only_when_asked_and_show_the_library_then(world: dict[str, Any], db: Session,
                                                               dispatched: list[Any]) -> None:  # fmt: skip
    ana: ApiClient = world["ana"]
    point = world["point"]
    listed = ana.get(f"{TM}/library/points")
    assert listed.status_code == 200, listed.text
    [found] = listed.json()["items"]
    assert found["id"] == str(point.id) and found["explorable"] is True and found["opened"] is False
    assert set(found) == {
        "id",
        "created_at",
        "kind",
        "has_catalog",
        "explorable",
        "opened",
        "preparing",
        "job_id",
    }
    # reading contents never builds the index
    waiting = ana.get(f"{TM}/library/points/{point.id}/contents", params={"kind": "tracks"}).json()
    assert waiting["state"] == "not_opened"
    assert db.scalar(select(VaultJob.id).where(VaultJob.kind == "reindex")) is None
    assert ana.post(f"{TM}/library/points/{point.id}/playlist", json={"source": "tracks",
                                                                       "ids": [str(world["a"].id)]}).status_code == 409  # fmt: skip
    opened = ana.post(f"{TM}/library/points/{point.id}/open")
    assert opened.status_code == 202 and opened.json()["state"] == "preparing" and opened.json()["job_id"]
    again = ana.get(f"{TM}/library/points/{point.id}/contents").json()
    assert again["state"] == "preparing" and again["job_id"] == opened.json()["job_id"]
    assert run_jobs_inline(dispatched) == ["completed"]
    assert ana.post(f"{TM}/library/points/{point.id}/open").json()["state"] == "ready"
    assert ana.get(f"{TM}/library/points").json()["items"][0]["opened"] is True

    counts = ana.get(f"{TM}/library/points/{point.id}/contents").json()
    assert (
        counts["state"] == "ready" and counts["counts"]["tracks"] == 2
    )  # Blaze is explicit: hidden from Ana
    assert "media" not in counts["counts"] and "users" not in counts["counts"]
    tracks = ana.get(f"{TM}/library/points/{point.id}/contents", params={"kind": "tracks"}).json()
    assert _titles(tracks["items"]) == ["Aurora", "Gone Song"]
    aurora, gone = tracks["items"]
    assert aurora["kind"] == "owned_then" and aurora["track"]["id"] == str(world["a"].id)
    assert aurora["evidence"]["kinds"] == ["owned"] and aurora["evidence"]["point_id"] == str(point.id)
    assert gone["track"] is None and gone["reference"]["reason"] == "deleted"
    assert gone["reference"]["artist"] == "Old Band" and gone["reference"]["album"] == "Lights"

    lists = ana.get(f"{TM}/library/points/{point.id}/contents", params={"kind": "playlists"}).json()
    assert [(p["id"], p["exists_now"]) for p in lists["items"]] == [
        (world["mine"], False)
    ]  # own playlists only
    detail = ana.get(f"{TM}/library/points/{point.id}/contents/playlists/{world['mine']}").json()
    # Blaze is hidden (counted); the others in order with the duplicate kept
    assert _titles(detail["items"]) == ["Aurora", "Gone Song", "Not in the point", "A slot", "Aurora"]
    assert detail["hidden"] == 1 and detail["total"] == 6
    assert "audio_sha256" not in detail["data"] and "entries" not in detail["data"]
    assert ana.get(f"{TM}/library/points/{point.id}/contents/playlists/{world['theirs']}").status_code == 404

    made = ana.post(
        f"{TM}/library/points/{point.id}/playlist", json={"source": "playlist", "entity_id": world["mine"]}
    )
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["name"].startswith("Ana's mix (") and body["entries"] == 5 and body["slots"] == 3
    assert body["hidden"] == 1
    rows = list(db.execute(select(PlaylistEntry.track_id, PlaylistEntry.title_snapshot)
                           .where(PlaylistEntry.playlist_id == uuid.UUID(body["playlist_id"]))
                           .order_by(PlaylistEntry.position)))  # fmt: skip
    assert [r.track_id for r in rows] == [world["a"].id, None, None, None, world["a"].id]
    assert [r.title_snapshot for r in rows][1:4] == ["Gone Song", "Not in the point", "A slot"]
    chosen = ana.post(f"{TM}/library/points/{point.id}/playlist", json={
        "source": "tracks", "ids": [world["gone"], str(world["b"].id), str(world["a"].id)], "name": "Picked"}).json()  # fmt: skip
    assert (
        chosen["name"] == "Picked"
        and chosen["entries"] == 2
        and chosen["slots"] == 1
        and chosen["hidden"] == 1
    )
    album = ana.post(f"{TM}/library/points/{point.id}/playlist", json={"source": "album",
                                                                       "entity_id": world["album"]}).json()  # fmt: skip
    assert (
        album["name"].startswith("Lights (") and album["entries"] == 2
    )  # Aurora, Gone Song (in track order)


def test_access_and_explorer_playlist_entries(
    world: dict[str, Any], db: Session, dispatched: list[Any]
) -> None:
    point = world["point"]
    admin: ApiClient = world["admin"]
    make_user(db, "kid", role="restricted", tz=WEST)
    kid = _as(world["client"], "kid")
    assert kid.get(f"{TM}/library/points").status_code == 403
    assert kid.post(f"{TM}/library/points/{point.id}/open").status_code == 403
    assert world["ana"].get(f"{TM}/library/points/{uuid.uuid4()}/contents").status_code == 404
    older = catalog_point(db, builtin_destination(db), [{"k": "artist", "id": "x", "name": "X"}],
                          created_at=datetime(2024, 1, 1, tzinfo=UTC))  # fmt: skip
    page = world["ana"].get(f"{TM}/library/points", params={"limit": 1}).json()
    assert [p["id"] for p in page["items"]] == [str(point.id)] and page["next_cursor"]
    rest = world["ana"].get(f"{TM}/library/points", params={"limit": 1, "cursor": page["next_cursor"]}).json()
    assert [p["id"] for p in rest["items"]] == [str(older.id)]
    assert admin.post(f"{TM}/library/points/{point.id}/open").status_code == 202
    assert run_jobs_inline(dispatched) == ["completed"]

    # the Explorer's playlist detail: entries written as [track id, title, artist] arrays now get in_point
    r = world["ana"].get(f"{API}/vault/recovery-points/{point.id}/contents/playlists/{world['mine']}")
    assert r.status_code == 200, r.text
    entries = r.json()["data"]["entries"]
    assert [e.get("in_point") for e in entries] == [True, True, False, False, False, True]
    assert entries[2]["hidden"] is True and entries[2]["title"] is None  # Blaze: explicit, hidden from Ana
    assert entries[3]["title"] == "Not in the point" and "hidden" not in entries[3]
    full = admin.get(f"{API}/vault/recovery-points/{point.id}/contents/playlists/{world['mine']}").json()
    assert [e["in_point"] for e in full["data"]["entries"]] == [True, True, True, False, False, True]


def test_library_around_a_date_is_an_approximation(world: dict[str, Any], db: Session) -> None:
    a, b = world["a"], world["b"]
    old = make_track(db, "Old One", artist="Past")
    db.execute(update(Track).where(Track.id == a.id).values(added_at=datetime(2020, 1, 10, tzinfo=UTC)))
    db.execute(update(Track).where(Track.id == b.id).values(added_at=datetime(2021, 5, 1, tzinfo=UTC)))
    db.execute(update(Track).where(Track.id == old.id).values(added_at=datetime(2019, 3, 1, tzinfo=UTC),
                                                             deleted_at=datetime(2020, 6, 1, tzinfo=UTC)))  # fmt: skip
    db.commit()
    admin: ApiClient = world["admin"]
    r = admin.get(f"{TM}/library/around", params={"date": "2020-02-01"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["approximate"] is True and "added" in body["label"]
    assert body["counts"]["tracks"] == 2 and body["counts"]["added_in_previous_30_days"] == 1
    assert body["counts"]["added_since"] == 1  # Blaze came later
    assert _titles(body["items"]) == ["Aurora", "Old One"]  # newest added first
    assert body["items"][0]["evidence"]["kinds"] == ["owned"] and body["items"][0]["evidence"]["approximate"]
    assert body["items"][1]["reference"]["reason"] == "deleted"  # in the recycle bin now
    assert body["nearest_point"]["id"] == str(world["point"].id)
    # someone without vault.use gets the approximation only; restrictions apply
    make_user(db, "kid", role="restricted", tz=WEST, hide_explicit=True)
    db.execute(update(Track).where(Track.id == a.id).values(explicit=True))
    db.commit()
    kid = _as(world["client"], "kid")
    seen = kid.get(f"{TM}/library/around", params={"date": "2020-02-01"}).json()
    assert seen["counts"]["tracks"] == 1 and seen["nearest_point"] is None
    assert _titles(seen["items"]) == ["Old One"]
    page = admin.get(f"{TM}/library/around", params={"date": "2020-02-01", "limit": 1}).json()
    assert page["next_cursor"] and len(page["items"]) == 1
    rest = admin.get(
        f"{TM}/library/around", params={"date": "2020-02-01", "cursor": page["next_cursor"]}
    ).json()
    assert _titles(rest["items"]) == ["Old One"] and rest["next_cursor"] is None
